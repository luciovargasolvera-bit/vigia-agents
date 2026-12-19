"""Plano de control: salud de agentes y cuarentena automática con sondeo (half-open) y backoff.
healthy -> quarantined (N fallos seguidos o tasa de error alta) -> probing (tras cooldown) -> healthy | quarantined (x2 cooldown)."""
import os, time
from typing import Optional
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from . import db, alerts

COOLDOWN = float(os.getenv("VIGIA_QUARANTINE_COOLDOWN", "60"))
MAX_COOLDOWN = 900.0
CONSEC = int(os.getenv("VIGIA_QUARANTINE_CONSEC", "5"))
RATE = float(os.getenv("VIGIA_QUARANTINE_RATE", "0.5"))
WINDOW = 300.0

router = APIRouter(prefix="/control", tags=["control"])

def _spans(agent, since):
    return db.q("SELECT status FROM spans WHERE agent=? AND kind IN ('step','llm','tool') AND start_ts>=? ORDER BY start_ts DESC", (agent, since))

def _consec(rows):
    n = 0
    for r in rows:
        if r["status"] == "ok": break
        n += 1
    return n

def _set(agent, status, reason, now, strikes, manual=0, until=None):
    db.x("INSERT OR REPLACE INTO control_state VALUES(?,?,?,?,?,?,?)", (agent, status, reason, now, until, strikes, manual))

async def evaluate(now: Optional[float] = None):
    now = now or time.time()
    seen = {r["agent"] for r in db.q("SELECT DISTINCT agent FROM spans WHERE agent IS NOT NULL AND start_ts>=?", (now - WINDOW,))}
    known = {r["agent"]: r for r in db.q("SELECT * FROM control_state")}
    for ag in seen | set(known):
        row = known.get(ag)
        if row and row["manual"]:
            if row["until"] and row["until"] > now: continue
            _set(ag, "healthy", "override manual expirado", now, 0); row = None
        status = row["status"] if row else "healthy"
        since, strikes = (row["since"], row["strikes"]) if row else (now - WINDOW, 0)
        if status == "healthy":
            rows = _spans(ag, max(since, now - WINDOW)); c, n = _consec(rows), len(rows)
            err = sum(r["status"] != "ok" for r in rows)
            if c >= CONSEC or (n >= 10 and err / n >= RATE):
                s = strikes + 1; cd = min(COOLDOWN * 2 ** (s - 1), MAX_COOLDOWN)
                why = f"{c} fallos seguidos" if c >= CONSEC else f"{err}/{n} spans con error"
                _set(ag, "quarantined", why, now, s, until=now + cd)
                await alerts.fire(f"quar:{ag}:{int(now)}", "crit", f"agent:{ag}", f"agente en cuarentena {cd:.0f}s ({why})")
        elif status == "quarantined" and row["until"] and now >= row["until"]:
            _set(ag, "probing", "cooldown cumplido: se permite una sonda", now, strikes)
        elif status == "probing":
            rows = _spans(ag, since)
            if rows and rows[0]["status"] == "ok":
                _set(ag, "healthy", "sonda exitosa", now, 0)
                await alerts.fire(f"rec:{ag}:{int(now)}", "info", f"agent:{ag}", "agente recuperado")
            elif rows:
                s = strikes + 1; cd = min(COOLDOWN * 2 ** (s - 1), MAX_COOLDOWN)
                _set(ag, "quarantined", "la sonda falló", now, s, until=now + cd)
                await alerts.fire(f"quar:{ag}:{int(now)}", "crit", f"agent:{ag}", f"sonda fallida; cuarentena {cd:.0f}s")

@router.get("/state")
def state():
    return {"agents": {r["agent"]: {"status": r["status"], "reason": r["reason"], "until": r["until"], "strikes": r["strikes"], "manual": bool(r["manual"])}
                       for r in db.q("SELECT * FROM control_state")}}

class Override(BaseModel):
    agent: str; status: str; ttl_s: float = 300; reason: str = "override manual"

@router.post("/override")
def override(o: Override):
    if o.status not in ("healthy", "quarantined"): raise HTTPException(400, "status: healthy|quarantined")
    now = time.time()
    _set(o.agent, o.status, o.reason, now, 0, manual=1, until=now + o.ttl_s)
    return {"ok": True}
