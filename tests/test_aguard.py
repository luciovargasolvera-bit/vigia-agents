import asyncio, time
import pytest
from vigia import *

def run(coro): return asyncio.run(coro)
async def nosleep(_): pass
def usage(i=100, o=50): return {"usage": {"prompt_tokens": i, "completion_tokens": o}}

def mk(**kw):
    lessons = []
    return Guard(namespace="t", asleep=nosleep, lesson_sinks=[lessons.append], **kw), lessons

def test_async_fn_retry_and_lesson():
    g, lessons = mk(); n = {"c": 0}
    async def fn(m):
        n["c"] += 1
        if n["c"] < 2: raise TimeoutError("lento")
        return "ok"
    assert run(g.acall(fn, agent="browser", action="open")) == "ok" and n["c"] == 2
    assert lessons[0].resultado.startswith("Éxito")

def test_sync_fn_runs_in_thread_without_blocking_loop():
    g, _ = mk()
    async def main():
        ticks = []
        async def ticker():
            for _ in range(5): ticks.append(1); await asyncio.sleep(0.01)
        t = asyncio.create_task(ticker())
        r = await g.acall(lambda m: (time.sleep(0.08), "listo")[1])   # bloqueante
        await t
        return r, len(ticks)
    r, n = run(main())
    assert r == "listo" and n == 5          # el ticker avanzó mientras la función bloqueaba

def test_lambda_returning_coroutine():
    g, _ = mk()
    async def inner(m): return "x"
    assert run(g.acall(lambda m: inner(m))) == "x"

def test_fallback_chain():
    g, _ = mk(); used = []
    async def fn(m):
        used.append(m)
        if m == "gpt-4o": raise ConnectionError("caído")
        return usage()
    run(g.acall(fn, models=["gpt-4o", "gpt-4o-mini"], agent="p", action="plan"))
    assert used == ["gpt-4o", "gpt-4o", "gpt-4o-mini"]

def test_budget_degrade_then_abort():
    g, _ = mk(budgets=[Budget("global", max_usd=0.01)]); used = []
    async def fn(m): used.append(m); return usage(1000, 600)
    chain = ["gpt-4o", "gpt-4o-mini"]
    run(g.acall(fn, models=chain, agent="a", action="x")); run(g.acall(fn, models=chain, agent="a", action="y"))
    assert used == ["gpt-4o", "gpt-4o-mini"]
    g.ledger.charge(["global"], 1.0, 0)
    with pytest.raises(BudgetExceeded): run(g.acall(fn, models=chain, agent="a", action="z"))

def test_async_validate_repair_and_hooks():
    seen, lessons = [], []
    async def notif(l, m, c): seen.append(l)
    async def sink(l): lessons.append(l)
    g = Guard(asleep=nosleep, notifiers=[notif], lesson_sinks=[sink], budgets=[Budget("global", max_usd=1.0)])
    g.ledger.charge(["global"], 0.85, 0)
    async def validate(r): return ("ok" in r, "falta ok")
    async def repair(r, why): return {**r, "ok": True}
    async def fn(m): return {"x": 1}
    r = run(g.acall(fn, models=["gpt-4o", "gpt-4o-mini"], validate=validate, repair=repair, agent="a", action="b"))
    assert r == {"x": 1, "ok": True} and seen == ["warn"] and lessons    # notificó al 85% y se degradó -> lección

def test_abort_still_delivers_notification():
    seen = []
    g = Guard(asleep=nosleep, budgets=[Budget("global", max_usd=1.0)], notifiers=[lambda l, m, c: seen.append(l)])
    g.ledger.charge(["global"], 2.0, 0)
    with pytest.raises(BudgetExceeded): run(g.acall(lambda m: 1, agent="a", action="b"))
    assert seen == ["crit"]

def test_real_timeout_cancels_coroutine():
    g, _ = mk(retry=Retry(max_attempts=1)); state = {"finished": False}
    async def lento(m): await asyncio.sleep(1); state["finished"] = True
    t0 = time.time()
    with pytest.raises(Exhausted): run(g.acall(lento, timeout=0.05))
    assert time.time() - t0 < 0.5 and not state["finished"]

def test_cancellation_releases_half_open_probe():
    g, _ = mk(retry=Retry(max_attempts=1), breaker_threshold=1, breaker_cooldown=0.01)
    async def boom(m): raise TimeoutError()
    with pytest.raises(Exhausted): run(g.acall(boom, agent="a", action="b"))
    time.sleep(0.03)
    async def main():
        async def lento(m): await asyncio.sleep(5)
        t = asyncio.create_task(g.acall(lento, agent="a", action="b")); await asyncio.sleep(0.05)
        t.cancel()
        with pytest.raises(asyncio.CancelledError): await t
        return await g.acall(lambda m: "ok", agent="a", action="b")      # la sonda no quedó colgada
    assert run(main()) == "ok"

def test_concurrent_calls_isolated_traces():
    sink = configure(sink=MemorySink())
    g, _ = mk()
    async def fn(m): await asyncio.sleep(0.01); return usage()
    async def main():
        await asyncio.gather(*[g.acall(fn, models=["gpt-4o"], agent=f"ag{i}", action="x", mission_id=f"m{i}") for i in range(20)])
    run(main())
    steps = [s for s in sink.spans if s["kind"] == "step"]; llms = [s for s in sink.spans if s["kind"] == "llm"]
    assert len(steps) == 20 and len(llms) == 20
    byid = {s["span_id"]: s for s in steps}
    for l in llms:                                    # cada llm cuelga de SU paso, con su agente/misión
        p = byid[l["parent_id"]]; assert l["agent"] == p["agent"] and l["mission_id"] == p["mission_id"]
    assert len({s["trace_id"] for s in steps}) == 20

def test_loop_and_async_control_stub():
    class Ctl:
        async def aagent_status(self, a): return "quarantined" if a == "malo" else "healthy"
        async def abudget_pct(self, *a): return 0.0
    g, _ = mk(control=Ctl())
    with pytest.raises(CircuitOpen): run(g.acall(lambda m: 1, agent="malo", action="x"))
    async def ok(m): return 1
    for _ in range(2): run(g.acall(ok, agent="bien", action="x", args=1, mission_id="m"))
    with pytest.raises(LoopDetected): run(g.acall(ok, agent="bien", action="x", args=1, mission_id="m"))

def test_sync_control_fallback_to_thread():
    class Ctl:                                         # solo métodos síncronos
        def agent_status(self, a): return "quarantined"
        def budget_pct(self, *a): return 0.0
    g, _ = mk(control=Ctl())
    with pytest.raises(CircuitOpen): run(g.acall(lambda m: 1, agent="x", action="y"))
