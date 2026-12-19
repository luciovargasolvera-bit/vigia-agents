"""Alertas: presupuestos (80%/100%), picos de costo por mision y tasa de errores.
Canales (todos opcionales, por variable de entorno):
  TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID | VIGIA_WEBHOOK_URL | SMTP_HOST/SMTP_USER/SMTP_PASS/ALERT_EMAIL_TO
Siempre queda registrado en la tabla `alerts` y en GET /alerts."""
import asyncio, json, os, smtplib, time, logging
from email.message import EmailMessage
import httpx
from . import db

log = logging.getLogger("observatorio.alerts")
db.x("""CREATE TABLE IF NOT EXISTS alerts(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, key TEXT UNIQUE,
  level TEXT, scope TEXT, message TEXT, delivered TEXT)""")

INTERVAL = int(os.getenv("VIGIA_ALERT_INTERVAL", "30"))
SPIKE_X = float(os.getenv("VIGIA_SPIKE_FACTOR", "4"))       # mision > 4x la mediana
ERR_RATE = float(os.getenv("VIGIA_ERR_RATE", "0.3"))         # >30% spans con error (15 min)

async def _send(text: str) -> str:
    ok = []
    async with httpx.AsyncClient(timeout=8) as c:
        t, cid = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
        if t and cid:
            try: await c.post(f"{os.getenv('VIGIA_TELEGRAM_API', 'https://api.telegram.org')}/bot{t}/sendMessage", json={"chat_id": cid, "text": text}); ok.append("telegram")
            except Exception as e: log.warning("telegram: %s", e)
        w = os.getenv("VIGIA_WEBHOOK_URL")
        if w:
            try: await c.post(w, json={"text": text}); ok.append("webhook")
            except Exception as e: log.warning("webhook: %s", e)
    if os.getenv("SMTP_HOST") and os.getenv("ALERT_EMAIL_TO"):
        def mail():
            m = EmailMessage(); m["Subject"] = "Vigía: " + text[:60]
            m["From"] = os.getenv("SMTP_USER", "observatorio"); m["To"] = os.getenv("ALERT_EMAIL_TO"); m.set_content(text)
            with smtplib.SMTP(os.environ["SMTP_HOST"], int(os.getenv("SMTP_PORT", "587")), timeout=10) as s:
                s.starttls(); s.login(os.environ["SMTP_USER"], os.environ["SMTP_PASS"]); s.send_message(m)
        try: await asyncio.to_thread(mail); ok.append("email")
        except Exception as e: log.warning("email: %s", e)
    return ",".join(ok) or "solo-log"

async def fire(key: str, level: str, scope: str, msg: str):
    """Una vez por `key` (ej. scope+nivel+dia). Idempotente."""
    if db.q("SELECT 1 FROM alerts WHERE key=?", (key,)): return
    icon = {"warn": "⚠️", "crit": "🛑", "info": "ℹ️"}.get(level, "")
    delivered = await _send(f"{icon} Vigía [{scope}] {msg}")
    db.x("INSERT OR IGNORE INTO alerts(ts,key,level,scope,message,delivered) VALUES(?,?,?,?,?,?)",
         (time.time(), key, level, scope, msg, delivered))

def _spent(scope, period, since):
    kind, _, val = scope.partition(":")
    col = {"ns": "namespace", "mission": "mission_id", "agent": "agent"}.get(kind)
    w, a = (f"{col}=?", [val]) if col else ("1=1", [])
    if period == "day": w += " AND start_ts>=?"; a.append(since)
    return db.q(f"SELECT COALESCE(SUM(cost_usd),0) usd, COALESCE(SUM(tokens_in+tokens_out),0) tok FROM spans WHERE {w}", a)[0]

async def evaluate():
    now = time.time(); day = time.strftime("%Y-%m-%d", time.gmtime(now))
    # 1) presupuestos
    for b in db.q("SELECT * FROM budgets"):
        sp = _spent(b["scope"], b["period"], now - 86400)
        for lim, k, unit in ((b["max_usd"], "usd", "USD"), (b["max_tokens"], "tok", "tokens")):
            if not lim: continue
            pct = sp[k] / lim
            for thr, lvl in ((1.0, "crit"), (0.8, "warn")):
                if pct >= thr:
                    await fire(f"bud:{b['scope']}:{unit}:{int(thr*100)}:{day}", lvl, b["scope"],
                               f"{pct:.0%} del presupuesto ({sp[k]:.4g}/{lim} {unit}, periodo {b['period']})")
                    break
    # 2) pico de costo por mision (ultima hora vs mediana de 7 dias)
    rows = db.q("""SELECT m.trace_id, m.name, m.namespace,
        (SELECT SUM(cost_usd) FROM spans s WHERE s.trace_id=m.trace_id) usd
        FROM spans m WHERE m.kind='mission' AND m.start_ts>=? ORDER BY m.start_ts""", (now - 7 * 86400,))
    costs = sorted(r["usd"] or 0 for r in rows)
    if len(costs) >= 10:
        med = costs[len(costs) // 2]
        if med > 0:
            for r in rows:
                if r["usd"] and r["usd"] > SPIKE_X * med:
                    recent = db.q("SELECT 1 FROM spans WHERE trace_id=? AND kind='mission' AND start_ts>=?", (r["trace_id"], now - 3600))
                    if recent:
                        await fire(f"spike:{r['trace_id']}", "warn", f"ns:{r['namespace']}",
                                   f"mision '{r['name']}' costo ${r['usd']:.4f} (> {SPIKE_X:g}x mediana ${med:.4f}) trace={r['trace_id']}")
    # 3) tasa de errores (15 min)
    e = db.q("SELECT COUNT(*) n, SUM(status!='ok') err FROM spans WHERE start_ts>=?", (now - 900,))[0]
    if e["n"] and e["n"] >= 10 and (e["err"] or 0) / e["n"] > ERR_RATE:
        await fire(f"err:{day}:{int(now // 3600)}", "crit", "global",
                   f"{e['err']}/{e['n']} spans con error en 15 min")

async def loop():
    while True:
        try: await evaluate()
        except Exception as ex: log.exception("alerts: %s", ex)
        await asyncio.sleep(INTERVAL)
