"""Plano de control de Vigía: ingesta, costos, presupuestos, control de agentes, evals y dashboard."""
import asyncio, json, os, time
from contextlib import asynccontextmanager
from typing import Optional
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel
from .. import costs
import hmac
from fastapi import Request
from fastapi.responses import JSONResponse
from . import db, alerts, control, evals_api, approvals

@asynccontextmanager
async def lifespan(_):
    async def tick():
        while True:
            try: await control.evaluate(); await approvals.expire_due()
            except Exception: pass
            await asyncio.sleep(float(os.getenv("VIGIA_CONTROL_INTERVAL", "5")))
    tasks = [asyncio.create_task(alerts.loop()), asyncio.create_task(tick()), asyncio.create_task(approvals.poll_loop())]
    yield
    for t in tasks: t.cancel()

app = FastAPI(title="Vigía", lifespan=lifespan)
app.include_router(evals_api.r)
app.include_router(control.router)
app.include_router(approvals.router)

@app.middleware("http")
async def _auth(request: Request, call_next):
    """Si VIGIA_API_TOKEN está definido, toda escritura (POST/PUT/DELETE) exige 'Authorization: Bearer <token>'.
    Las lecturas (dashboard) y el webhook de Telegram (que lleva su propio secreto) quedan fuera."""
    tok = os.getenv("VIGIA_API_TOKEN")
    if tok and request.method not in ("GET", "HEAD", "OPTIONS") and not request.url.path.startswith("/telegram/webhook/"):
        if not hmac.compare_digest(request.headers.get("authorization", ""), f"Bearer {tok}"):
            return JSONResponse({"detail": "unauthorized"}, status_code=401)
    return await call_next(request)
SUBS: "set[asyncio.Queue]" = set()

class Span(BaseModel):
    span_id: str; trace_id: str; parent_id: Optional[str] = None
    name: str; kind: str = "step"
    agent: Optional[str] = None; namespace: Optional[str] = None
    mission_id: Optional[str] = None; step_id: Optional[str] = None
    model: Optional[str] = None
    start_ts: float; end_ts: Optional[float] = None
    status: str = "ok"; error: Optional[str] = None
    tokens_in: int = 0; tokens_out: int = 0; tokens_cached: int = 0; tokens_saved: int = 0
    attrs: dict = {}

@app.post("/ingest/span")
async def ingest(s: Span):
    end = s.end_ts or time.time(); dur = (end - s.start_ts) * 1000
    cost = costs.price(s.model, s.tokens_in, s.tokens_out, s.tokens_cached) if s.kind == "llm" else 0.0
    db.x("INSERT OR REPLACE INTO spans VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
         (s.span_id, s.trace_id, s.parent_id, s.name, s.kind, s.agent, s.namespace, s.mission_id, s.step_id,
          s.model, s.start_ts, end, dur, s.status, s.error, s.tokens_in, s.tokens_out, s.tokens_cached,
          s.tokens_saved, cost, json.dumps(s.attrs)))
    ev = {**s.model_dump(), "duration_ms": round(dur, 1), "cost_usd": cost}
    for qu in list(SUBS):
        try: qu.put_nowait(ev)
        except asyncio.QueueFull: pass
    return {"ok": True, "cost_usd": cost}

@app.get("/live")
async def live():
    qu: asyncio.Queue = asyncio.Queue(maxsize=500); SUBS.add(qu)
    async def gen():
        try:
            yield "retry: 2000\n\n"
            while True:
                try: ev = await asyncio.wait_for(qu.get(), 15)
                except asyncio.TimeoutError: yield ": ping\n\n"; continue
                yield f"data: {json.dumps(ev)}\n\n"
        finally: SUBS.discard(qu)
    return StreamingResponse(gen(), media_type="text/event-stream")

def _spent(scope: str):
    kind, _, val = scope.partition(":")
    col = {"ns": "namespace", "mission": "mission_id", "agent": "agent"}.get(kind)
    where, args = (f"{col}=?", [val]) if col else ("1=1", [])
    b = db.q("SELECT * FROM budgets WHERE scope=?", (scope,))
    if b and b[0]["period"] == "day": where += " AND start_ts>=?"; args.append(time.time() - 86400)
    r = db.q(f"SELECT COALESCE(SUM(cost_usd),0) usd, COALESCE(SUM(tokens_in+tokens_out),0) tok FROM spans WHERE {where}", args)[0]
    return r, (b[0] if b else None)

class BudgetIn(BaseModel):
    scope: str; max_usd: Optional[float] = None; max_tokens: Optional[int] = None; period: str = "day"

@app.put("/budget")
def set_budget(b: BudgetIn):
    db.x("INSERT OR REPLACE INTO budgets VALUES(?,?,?,?)", (b.scope, b.max_usd, b.max_tokens, b.period))
    return {"ok": True}

@app.get("/budget/check")
def check(namespace: str = "", mission_id: str = "", agent: str = ""):
    res, top = {"allow": True, "degrade": False, "reasons": []}, 0.0
    for scope in ["global", f"ns:{namespace}", f"mission:{mission_id}", f"agent:{agent}"]:
        spent, b = _spent(scope)
        if not b: continue
        for lim, key, unit in ((b["max_usd"], "usd", "USD"), (b["max_tokens"], "tok", "tokens")):
            if not lim: continue
            pct = spent[key] / lim; top = max(top, pct)
            if pct >= 1: res["allow"] = False; res["reasons"].append(f"{scope}: {spent[key]:.4g}/{lim} {unit}")
            elif pct >= 0.8: res["degrade"] = True; res["reasons"].append(f"{scope}: {pct:.0%} de {unit}")
    res["max_pct"] = round(top, 4)
    return res

@app.get("/costs")
def costs_by(hours: float = 24, group: str = "namespace"):
    if group not in ("namespace", "agent", "model", "mission_id", "kind"): raise HTTPException(400, "group inválido")
    return db.q(f"""SELECT {group} k, COUNT(*) spans, SUM(tokens_in) tin, SUM(tokens_out) tout, SUM(tokens_cached) cached,
        SUM(tokens_saved) saved, ROUND(SUM(cost_usd),6) usd, ROUND(AVG(duration_ms),1) avg_ms, SUM(status!='ok') errors
        FROM spans WHERE start_ts>=? GROUP BY {group} ORDER BY usd DESC""", (time.time() - hours * 3600,))

@app.get("/economy")
def economy(hours: float = 24):
    since = time.time() - hours * 3600
    t = db.q("SELECT SUM(tokens_saved) saved, SUM(tokens_cached) cached, SUM(tokens_in) tin, SUM(cost_usd) usd FROM spans WHERE start_ts>=?", (since,))[0]
    m = db.q("SELECT status, COUNT(*) n, SUM(cost_usd) usd FROM spans WHERE kind='mission' AND start_ts>=? GROUP BY status", (since,))
    waste = db.q("SELECT COALESCE(SUM(cost_usd),0) usd FROM spans WHERE start_ts>=? AND status!='ok' AND kind='llm'", (since,))[0]["usd"]
    ok = next((r for r in m if r["status"] == "ok"), None); allu = t["usd"] or 0
    return {"tokens_saved_by_memory": t["saved"] or 0,
            "cache_hit_ratio": round((t["cached"] or 0) / t["tin"], 3) if t["tin"] else 0,
            "usd_total": round(allu, 6), "usd_wasted_on_failures": round(waste, 6), "missions": m,
            "usd_per_successful_mission": round(allu / ok["n"], 6) if ok and ok["n"] else None}

@app.get("/traces")
def traces(limit: int = 30, namespace: str = ""):
    w, a = "WHERE kind='mission'" + (" AND namespace=?" if namespace else ""), ([namespace] if namespace else [])
    return db.q(f"""SELECT t.trace_id, t.name, t.namespace, t.status, t.start_ts, t.duration_ms,
        (SELECT ROUND(SUM(cost_usd),6) FROM spans s WHERE s.trace_id=t.trace_id) usd,
        (SELECT SUM(tokens_in+tokens_out) FROM spans s WHERE s.trace_id=t.trace_id) tokens
        FROM spans t {w} ORDER BY start_ts DESC LIMIT ?""", a + [limit])

@app.get("/traces/{trace_id}")
def trace(trace_id: str):
    sp = db.q("SELECT * FROM spans WHERE trace_id=? ORDER BY start_ts", (trace_id,))
    if not sp: raise HTTPException(404)
    return {"trace_id": trace_id, "spans": sp, "usd": round(sum(s["cost_usd"] for s in sp), 6),
            "tokens": sum(s["tokens_in"] + s["tokens_out"] for s in sp)}

@app.get("/alerts")
def list_alerts(limit: int = 50):
    return db.q("SELECT ts,level,scope,message,delivered FROM alerts ORDER BY ts DESC LIMIT ?", (limit,))

@app.get("/", response_class=HTMLResponse)
def dash():
    return open(os.path.join(os.path.dirname(__file__), "dashboard.html"), encoding="utf-8").read()
