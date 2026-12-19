import asyncio, time, uuid
from fastapi.testclient import TestClient
from vigia.server import main, control

c = TestClient(main.app)

def span(agent, ok=True, t=None, kind="step", **kw):
    t = t or time.time()
    return {"span_id": uuid.uuid4().hex[:8], "trace_id": "T", "name": "n", "kind": kind, "agent": agent,
            "start_ts": t, "status": "ok" if ok else "error", **kw}

def test_ingest_cost_and_economy():
    r = c.post("/ingest/span", json=span("a", kind="llm", model="gpt-4o", tokens_in=1000, tokens_out=1000, tokens_saved=300))
    assert abs(r.json()["cost_usd"] - 0.0125) < 1e-9
    assert c.get("/economy").json()["tokens_saved_by_memory"] >= 300

def test_budget_check_max_pct():
    c.put("/budget", json={"scope": "agent:budg", "max_usd": 0.015})
    c.post("/ingest/span", json=span("budg", kind="llm", model="gpt-4o", tokens_in=1000, tokens_out=1000))
    r = c.get("/budget/check", params={"agent": "budg"}).json()
    assert r["degrade"] and 0.8 < r["max_pct"] < 0.9

def test_quarantine_probe_recover_cycle():
    now = time.time()
    for i in range(5): c.post("/ingest/span", json=span("flaky", ok=False, t=now - 10 + i))
    asyncio.run(control.evaluate(now))
    st = c.get("/control/state").json()["agents"]["flaky"]
    assert st["status"] == "quarantined" and st["strikes"] == 1
    asyncio.run(control.evaluate(now + 61))                     # cooldown cumplido
    assert c.get("/control/state").json()["agents"]["flaky"]["status"] == "probing"
    c.post("/ingest/span", json=span("flaky", ok=True, t=now + 62))
    asyncio.run(control.evaluate(now + 63))
    assert c.get("/control/state").json()["agents"]["flaky"]["status"] == "healthy"

def test_override_and_client():
    from vigia import ControlClient, Guard, CircuitOpen
    import pytest
    c.post("/control/override", json={"agent": "manual-x", "status": "quarantined", "ttl_s": 60})
    assert c.get("/control/state").json()["agents"]["manual-x"]["manual"] is True

def test_evals_compare():
    from vigia.server import evals_api
    for run, mult in (("b", 1), ("c", 3)):
        for i in range(3):
            tid = f"{run}{i}"
            c.post("/ingest/span", json=span("x", kind="eval", trace_id=tid, attrs={"run_id": run, "scenario": f"s{i}", "category": "k", "passed": 1}))
            c.post("/ingest/span", json=span("x", kind="llm", trace_id=tid, model="gpt-4o", tokens_in=1000 * mult, tokens_out=200 * mult))
    r = c.get("/evals/compare", params={"a": "b", "b": "c"}).json()
    assert r["regression"] and any("costo" in f for f in r["flags"])
