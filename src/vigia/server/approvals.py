"""Aprobaciones humanas (human-in-the-loop) con Telegram.
Flujo: Guard -> POST /approvals -> mensaje con botones ✅/⛔ -> clic autorizado -> decisión -> Guard continúa.
Seguridad: solo usuarios autorizados, nonce por solicitud, expira (falla cerrado), decisión atómica e idempotente,
y por defecto NO se envían los argumentos de la acción a Telegram."""
import asyncio, hmac, logging, os, re, secrets, time
from typing import Optional
import httpx
from fastapi import APIRouter, HTTPException, Header, Request
from pydantic import BaseModel
from . import db, alerts

log = logging.getLogger("vigia.approvals")
router = APIRouter(tags=["approvals"])

def _api(): return os.getenv("VIGIA_TELEGRAM_API", "https://api.telegram.org")
def _token(): return os.getenv("TELEGRAM_BOT_TOKEN")
def _chat(): return os.getenv("TELEGRAM_CHAT_ID")

def allowed_users() -> set:
    """VIGIA_TELEGRAM_ALLOWED_USERS=id1,id2. Si falta y TELEGRAM_CHAT_ID es un chat privado (>0), solo ese usuario.
    En grupos hay que listar los usuarios explícitamente: si no, nadie puede aprobar."""
    s = {int(x) for x in os.getenv("VIGIA_TELEGRAM_ALLOWED_USERS", "").replace(" ", "").split(",") if re.fullmatch(r"-?\d+", x)}
    c = _chat()
    if not s and c and re.fullmatch(r"\d+", c): s = {int(c)}
    return s

async def _tg(method: str, _timeout: float = 10, **payload):
    async with httpx.AsyncClient(timeout=_timeout) as c:
        r = (await c.post(f"{_api()}/bot{_token()}/{method}", json={k: v for k, v in payload.items() if v is not None})).json()
    if not r.get("ok"): raise RuntimeError(f"telegram {method}: {r.get('description')}")
    return r["result"]

def _clean(s, n) -> str:
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", " ", str(s or ""))[:n]

def _public(r: dict) -> dict:
    return {k: v for k, v in r.items() if k not in ("nonce", "tg_chat", "tg_msg")}

def _get(aid):
    r = db.q("SELECT * FROM approvals WHERE id=?", (aid,))
    return r[0] if r else None

def _text(r, footer=""):
    mins = max(1, round((r["expires_at"] - r["ts"]) / 60))
    lines = ["🔐 Aprobación requerida", f"Agente: {r['agent']}", f"Acción: {r['action']}", f"Namespace: {r['namespace'] or '-'}",
             f"Misión: {r['mission_id'] or '-'}", f"Regla: {r['rule'] or '-'}"]
    if r["summary"]: lines.append(f"Detalle: {r['summary']}")
    lines += [f"Expira en {mins} min", f"ID: {r['id']}"]
    return "\n".join(lines) + (f"\n\n{footer}" if footer else "")

async def _edit(r, footer):
    if not (_token() and r.get("tg_chat") and r.get("tg_msg")): return
    try: await _tg("editMessageText", chat_id=r["tg_chat"], message_id=r["tg_msg"], text=_text(r, footer))
    except Exception as e: log.warning("no se pudo editar el mensaje: %s", e)

async def _notify(r) -> bool:
    if _token() and _chat():
        kb = {"inline_keyboard": [[{"text": "✅ Aprobar", "callback_data": f"a:{r['id']}:y:{r['nonce']}"},
                                    {"text": "⛔ Rechazar", "callback_data": f"a:{r['id']}:n:{r['nonce']}"}]]}
        try:
            m = await _tg("sendMessage", chat_id=_chat(), text=_text(r), reply_markup=kb)
            db.x("UPDATE approvals SET tg_chat=?, tg_msg=? WHERE id=?", (str(m["chat"]["id"]), m["message_id"], r["id"]))
            return True
        except Exception as e: log.warning("telegram falló, uso canales de alerta: %s", e)
    await alerts._send(_text(r) + f"\n\nDecidir: POST /approvals/{r['id']}/decide {{\"decision\":\"approve|deny\"}} (requiere token)")
    return False

async def expire_due(now: Optional[float] = None):
    now = now or time.time()
    for r in db.q("SELECT * FROM approvals WHERE status='pending' AND expires_at<=?", (now,)):
        if db.xr("UPDATE approvals SET status='expired', decided_at=? WHERE id=? AND status='pending'", (now, r["id"])):
            await _edit(r, "⌛ EXPIRÓ sin respuesta (se trató como rechazo)")

async def decide(aid: str, decision: str, by: str) -> Optional[dict]:
    """Atómico: solo transiciona desde 'pending'. Devuelve la fila si ESTA llamada decidió, None si ya estaba decidida."""
    status = "approved" if decision == "approve" else "denied"
    now = time.time()
    if not db.xr("UPDATE approvals SET status=?, decided_by=?, decided_at=? WHERE id=? AND status='pending' AND expires_at>?",
                 (status, by, now, aid, now)): return None
    r = _get(aid)
    await _edit(r, f"{'✅ APROBADO' if status == 'approved' else '⛔ RECHAZADO'} por {by} a las {time.strftime('%H:%M:%S', time.localtime(now))}")
    return r

async def handle_update(u: dict):
    cq = u.get("callback_query")
    if not cq: return
    async def answer(text, alert=False):
        try: await _tg("answerCallbackQuery", callback_query_id=cq["id"], text=text, show_alert=alert)
        except Exception: pass
    uid = (cq.get("from") or {}).get("id")
    if uid not in allowed_users():
        log.warning("clic de usuario no autorizado: %s", uid); return await answer("No autorizado", True)
    p = str(cq.get("data", "")).split(":")
    if len(p) != 4 or p[0] != "a" or p[2] not in ("y", "n"): return await answer("Solicitud inválida")
    r = _get(p[1])
    if not r or not hmac.compare_digest(r["nonce"], p[3]): return await answer("Solicitud inválida")
    await expire_due()
    if r["status"] != "pending":
        return await answer(f"Ya estaba: {_get(p[1])['status']}")
    who = (cq["from"].get("username") and "@" + cq["from"]["username"]) or str(uid)
    done = await decide(p[1], "approve" if p[2] == "y" else "deny", who)
    await answer("Aprobado ✅" if p[2] == "y" and done else "Rechazado ⛔" if done else "Ya estaba decidida")

async def poll_loop():
    """Long-polling a Telegram (no requiere URL pública). Solo UN proceso debe hacer polling por bot."""
    if not _token() or os.getenv("VIGIA_TELEGRAM_MODE", "poll") != "poll": return
    if not allowed_users(): log.warning("sin usuarios autorizados: nadie podrá aprobar por Telegram (VIGIA_TELEGRAM_ALLOWED_USERS)")
    try: await _tg("deleteWebhook")
    except Exception: pass
    offset, to = None, int(os.getenv("VIGIA_TELEGRAM_POLL_TIMEOUT", "25"))
    while True:
        try:
            for u in await _tg("getUpdates", _timeout=to + 10, offset=offset, timeout=to, allowed_updates=["callback_query"]):
                offset = u["update_id"] + 1
                await handle_update(u)
        except asyncio.CancelledError: raise
        except Exception as e:
            log.warning("polling telegram: %s", e); await asyncio.sleep(3)

# ---------------- API ----------------
class ApprovalIn(BaseModel):
    agent: str; action: str
    namespace: str = ""; mission_id: str = ""; trace_id: str = ""; rule: str = ""; summary: str = ""
    ttl_s: float = 300

class DecideIn(BaseModel):
    decision: str; by: str = "api"

@router.post("/approvals")
async def create(b: ApprovalIn):
    now = time.time()
    r = dict(id=secrets.token_hex(6), ts=now, expires_at=now + max(1.0, min(b.ttl_s, 86400)), status="pending",
             agent=_clean(b.agent, 80), action=_clean(b.action, 120), namespace=_clean(b.namespace, 80),
             mission_id=_clean(b.mission_id, 80), trace_id=_clean(b.trace_id, 40), rule=_clean(b.rule, 80),
             summary=_clean(b.summary, 300), nonce=secrets.token_hex(4), decided_by=None, decided_at=None, tg_chat=None, tg_msg=None)
    db.x("INSERT INTO approvals VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", tuple(r.values()))
    notified = await _notify(r)
    return {"id": r["id"], "status": "pending", "notified": notified}

@router.get("/approvals")
def list_(status: str = "pending", limit: int = 50):
    return [_public(r) for r in db.q("SELECT * FROM approvals WHERE status=? ORDER BY ts DESC LIMIT ?", (status, limit))]

@router.get("/approvals/{aid}")
async def get(aid: str):
    await expire_due(); r = _get(aid)
    if not r: raise HTTPException(404)
    return _public(r)

@router.get("/approvals/{aid}/wait")
async def wait(aid: str, timeout: float = 25):
    end = time.time() + min(timeout, 55)
    while True:
        await expire_due(); r = _get(aid)
        if not r: raise HTTPException(404)
        if r["status"] != "pending" or time.time() >= end: return _public(r)
        await asyncio.sleep(0.3)

@router.post("/approvals/{aid}/decide")
async def decide_api(aid: str, b: DecideIn):
    if b.decision not in ("approve", "deny"): raise HTTPException(400, "decision: approve|deny")
    if not _get(aid): raise HTTPException(404)
    await expire_due()
    done = await decide(aid, b.decision, _clean(b.by, 60))
    return {"decided": bool(done), **_public(_get(aid))}

@router.post("/telegram/webhook/{secret}")
async def webhook(secret: str, request: Request, x_telegram_bot_api_secret_token: Optional[str] = Header(None)):
    want = os.getenv("VIGIA_TELEGRAM_WEBHOOK_SECRET", "")
    if not want or not hmac.compare_digest(secret, want) or (x_telegram_bot_api_secret_token is not None and not hmac.compare_digest(x_telegram_bot_api_secret_token, want)):
        raise HTTPException(403)
    await handle_update(await request.json()); return {"ok": True}
