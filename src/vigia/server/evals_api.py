"""Evals con costo: cada escenario corre dentro de una traza; aqui se agrega por run.
Un span kind='eval' lleva attrs {run_id, scenario, category, passed}."""
from fastapi import APIRouter, HTTPException
from . import db

r = APIRouter(prefix="/evals", tags=["evals"])

_SCEN = """
SELECT e.trace_id, json_extract(e.attrs,'$.scenario') scenario,
       json_extract(e.attrs,'$.category') category,
       json_extract(e.attrs,'$.passed') passed,
       e.status, e.duration_ms,
       (SELECT ROUND(SUM(cost_usd),6) FROM spans s WHERE s.trace_id=e.trace_id) usd,
       (SELECT SUM(tokens_in+tokens_out) FROM spans s WHERE s.trace_id=e.trace_id) tokens,
       (SELECT COUNT(*) FROM spans s WHERE s.trace_id=e.trace_id AND s.kind='llm') llm_calls,
       (SELECT COUNT(*) FROM spans s WHERE s.trace_id=e.trace_id AND s.kind='tool') tool_calls,
       (SELECT COUNT(*) FROM spans s WHERE s.trace_id=e.trace_id AND s.status!='ok') errors
FROM spans e WHERE e.kind='eval' AND json_extract(e.attrs,'$.run_id')=?"""

def _summ(rows):
    n = len(rows) or 1
    done = [x for x in rows if x["passed"] is not None]
    lat = sorted(x["duration_ms"] for x in rows) or [0]
    return {"scenarios": len(rows),
            "pass_rate": round(sum(1 for x in done if x["passed"]) / len(done), 3) if done else None,
            "usd": round(sum(x["usd"] or 0 for x in rows), 6),
            "usd_per_scenario": round(sum(x["usd"] or 0 for x in rows) / n, 6),
            "tokens": sum(x["tokens"] or 0 for x in rows),
            "p50_ms": round(lat[len(lat) // 2], 1), "p95_ms": round(lat[min(len(lat) - 1, int(len(lat) * .95))], 1),
            "tool_calls": sum(x["tool_calls"] for x in rows), "errors": sum(x["errors"] for x in rows)}

@r.get("/runs")
def runs(limit: int = 20):
    return db.q("""SELECT json_extract(attrs,'$.run_id') run_id, COUNT(*) scenarios,
        MIN(start_ts) started, SUM(json_extract(attrs,'$.passed')) passed
        FROM spans WHERE kind='eval' GROUP BY run_id ORDER BY started DESC LIMIT ?""", (limit,))

@r.get("/runs/{run_id}")
def run(run_id: str):
    rows = db.q(_SCEN, (run_id,))
    if not rows: raise HTTPException(404, "run sin escenarios")
    cats = {}
    for x in rows: cats.setdefault(x["category"] or "-", []).append(x)
    return {"run_id": run_id, "summary": _summ(rows),
            "by_category": {c: _summ(v) for c, v in cats.items()},
            "worst_cost": sorted(rows, key=lambda x: -(x["usd"] or 0))[:5],
            "failed": [x for x in rows if x["passed"] == 0], "scenarios": rows}

@r.get("/compare")
def compare(a: str, b: str, cost_tol: float = .2, lat_tol: float = .25):
    """a = baseline, b = candidato. Marca regresiones de costo, latencia y aciertos."""
    ra, rb = db.q(_SCEN, (a,)), db.q(_SCEN, (b,))
    if not ra or not rb: raise HTTPException(404, "run inexistente")
    sa, sb = _summ(ra), _summ(rb)
    flags = []
    if sa["usd"] and sb["usd"] > sa["usd"] * (1 + cost_tol): flags.append(f"costo +{sb['usd']/sa['usd']-1:.0%}")
    if sa["p95_ms"] and sb["p95_ms"] > sa["p95_ms"] * (1 + lat_tol): flags.append(f"p95 +{sb['p95_ms']/sa['p95_ms']-1:.0%}")
    if sa["pass_rate"] is not None and sb["pass_rate"] is not None and sb["pass_rate"] < sa["pass_rate"]:
        flags.append(f"aciertos {sa['pass_rate']:.0%} -> {sb['pass_rate']:.0%}")
    ma = {x["scenario"]: x for x in ra}
    diffs = []
    for x in rb:
        o = ma.get(x["scenario"])
        if o and o["passed"] == 1 and x["passed"] == 0: diffs.append({"scenario": x["scenario"], "cambio": "paso -> fallo"})
        elif o and (o["usd"] or 0) > 0 and (x["usd"] or 0) > 2 * o["usd"]:
            diffs.append({"scenario": x["scenario"], "cambio": f"costo x{x['usd']/o['usd']:.1f}"})
    return {"baseline": sa, "candidate": sb, "regression": bool(flags), "flags": flags, "scenario_diffs": diffs}
