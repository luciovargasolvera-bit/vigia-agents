import asyncio, threading, time
import httpx, pytest
import fake_telegram as tg
from vigia import *
from vigia.server import main

@pytest.fixture(scope="module")
def url():
    port = tg.free_port(); tg.serve(main.app, port); return f"http://127.0.0.1:{port}"

POL = lambda **p: PolicyEngine([{"name": "terminal-aprobacion", "when": {"agent": "terminal*"},
                                  "do": [{"action": "require_approval", **p}]}])

def human(decision, user=222):
    """Simula a la persona: espera una tarjeta nueva en Telegram y hace clic."""
    n = len(tg.cards())
    def run():
        for _ in range(100):
            if len(tg.cards()) > n: tg.click(tg.buttons(tg.cards()[n])[decision], user); return
            time.sleep(0.05)
    threading.Thread(target=run, daemon=True).start()

def mk(url, **p):
    lessons = []
    return Guard(namespace="t", policy=POL(timeout_s=10, **p), approver=RemoteApprover(url), lesson_sinks=[lessons.append],
                 sleep=lambda s: None), lessons

def test_approve_runs_action_and_edits_message(url):
    g, _ = mk(url); ran = []
    human("approve")
    assert g.call(lambda m: ran.append(1) or "hecho", agent="terminal-1", action="rm", mission_id="m1") == "hecho" and ran
    card = tg.cards()[-1]["text"]
    assert "Agente: terminal-1" in card and "Acción: rm" in card and "Detalle" not in card     # args NO se envían por defecto
    assert any("APROBADO" in e["text"] for e in tg.state["edits"])

def test_deny_blocks_and_records_lesson(url):
    g, lessons = mk(url); ran = []
    human("deny")
    with pytest.raises(ApprovalDenied): g.call(lambda m: ran.append(1), agent="terminal-1", action="rm -rf", mission_id="m2")
    assert not ran and lessons[-1].resultado == "Rechazado por humano"
    assert any("RECHAZADO" in e["text"] for e in tg.state["edits"])

def test_timeout_is_denial(url):
    g = Guard(policy=POL(timeout_s=1), approver=RemoteApprover(url)); t0 = time.time()
    with pytest.raises(ApprovalTimeout): g.call(lambda m: 1, agent="terminal-1", action="x")
    assert time.time() - t0 < 4 and any("EXPIRÓ" in e["text"] for e in tg.state["edits"])

def test_unauthorized_user_ignored_then_authorized_approves(url):
    g, _ = mk(url); n = len(tg.cards()); ans = len(tg.state["answers"])
    def mal_usuario():
        while len(tg.cards()) <= n: time.sleep(0.05)
        tg.click(tg.buttons(tg.cards()[n])["approve"], 999)          # NO autorizado
        time.sleep(1.5); tg.click(tg.buttons(tg.cards()[n])["approve"], 222)
    threading.Thread(target=mal_usuario, daemon=True).start()
    t0 = time.time(); assert g.call(lambda m: "ok", agent="terminal-1", action="x") == "ok"
    assert time.time() - t0 > 1.4                                     # el clic de 999 no aprobó
    assert any(a["text"] == "No autorizado" for a in tg.state["answers"][ans:])

def test_forged_nonce_ignored(url):
    g, _ = mk(url); n = len(tg.cards())
    def forja():
        while len(tg.cards()) <= n: time.sleep(0.05)
        b = tg.buttons(tg.cards()[n])["approve"]; parts = b.split(":"); parts[3] = "deadbeef"
        tg.click(":".join(parts), 222); time.sleep(1.5); tg.click(b, 222)
    threading.Thread(target=forja, daemon=True).start()
    t0 = time.time(); g.call(lambda m: 1, agent="terminal-1", action="x")
    assert time.time() - t0 > 1.4 and any(a["text"] == "Solicitud inválida" for a in tg.state["answers"])

def test_double_click_is_idempotent(url):
    g, _ = mk(url); n = len(tg.cards()); human("approve")
    g.call(lambda m: 1, agent="terminal-1", action="x")
    tg.click(tg.buttons(tg.cards()[n])["deny"], 222); time.sleep(1.5)  # tarde: ya estaba aprobada
    assert any(str(a["text"]).startswith("Ya estaba") for a in tg.state["answers"])
    r = httpx.get(f"{url}/approvals?status=approved").json(); assert r and r[0]["decided_by"] == "@ana"

def test_remember_mission_asks_once(url):
    g, _ = mk(url, remember="mission"); n = len(tg.cards()); human("approve")
    g.call(lambda m: 1, agent="terminal-1", action="x", mission_id="mm"); g.call(lambda m: 2, agent="terminal-1", action="x", mission_id="mm")
    assert len(tg.cards()) == n + 1

def test_include_args_opt_in(url):
    g, _ = mk(url, include_args=True); n = len(tg.cards()); human("approve")
    g.call(lambda m: 1, agent="terminal-1", action="x", args={"cmd": "ls /tmp"})
    assert "ls /tmp" in tg.cards()[n]["text"]

def test_async_approve_and_deny(url):
    async def main():
        g, _ = mk(url); human("approve")
        assert await g.acall(lambda m: asyncio.sleep(0, "ok"), agent="terminal-1", action="a") == "ok"
        human("deny")
        with pytest.raises(ApprovalDenied): await g.acall(lambda m: 1, agent="terminal-1", action="b")
    asyncio.run(main())

def test_fail_closed_when_server_down():
    g = Guard(policy=POL(timeout_s=2), approver=RemoteApprover("http://127.0.0.1:9")); ran = []
    with pytest.raises(ApprovalDenied): g.call(lambda m: ran.append(1), agent="terminal-1", action="x")
    assert not ran

def test_no_approver_raises_required():
    with pytest.raises(ApprovalRequired): Guard(policy=POL()).call(lambda m: 1, agent="terminal-1", action="x")

def test_other_agents_unaffected(url):
    n = len(tg.cards()); assert mk(url)[0].call(lambda m: "ok", agent="mail", action="x") == "ok" and len(tg.cards()) == n

def test_callback_approver():
    g = Guard(policy=POL(), approver=CallbackApprover(lambda ctx: ctx["agent"] == "terminal-ok"))
    assert g.call(lambda m: 1, agent="terminal-ok", action="x") == 1
    with pytest.raises(ApprovalDenied): g.call(lambda m: 1, agent="terminal-no", action="x")

def test_api_token_protects_writes(url, monkeypatch):
    monkeypatch.setenv("VIGIA_API_TOKEN", "s3cret")
    body = {"agent": "terminal-1", "action": "x", "ttl_s": 5}
    assert httpx.post(f"{url}/approvals", json=body).status_code == 401
    r = httpx.post(f"{url}/approvals", json=body, headers={"Authorization": "Bearer s3cret"}); assert r.status_code == 200
    aid = r.json()["id"]
    assert httpx.post(f"{url}/approvals/{aid}/decide", json={"decision": "approve"}).status_code == 401
    assert httpx.get(f"{url}/approvals/{aid}").status_code == 200                 # lecturas abiertas
    d = httpx.post(f"{url}/approvals/{aid}/decide", json={"decision": "approve", "by": "api"}, headers={"Authorization": "Bearer s3cret"}).json()
    assert d["decided"] and d["status"] == "approved"
    monkeypatch.setenv("VIGIA_TOKEN", "s3cret")
    human("approve"); assert Guard(policy=POL(), approver=RemoteApprover(url)).call(lambda m: 1, agent="terminal-1", action="x") == 1

def test_webhook_mode_requires_secret(url, monkeypatch):
    monkeypatch.setenv("VIGIA_TELEGRAM_WEBHOOK_SECRET", "abc")
    assert httpx.post(f"{url}/telegram/webhook/zzz", json={}).status_code == 403
    assert httpx.post(f"{url}/telegram/webhook/abc", json={}).status_code == 200
