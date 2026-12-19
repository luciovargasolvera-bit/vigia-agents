import pytest
from vigia import *

def mk(**kw):
    lessons = []
    g = Guard(namespace="t", sleep=lambda s: None, lesson_sinks=[lessons.append], **kw)
    return g, lessons

def usage(i=100, o=50): return {"usage": {"prompt_tokens": i, "completion_tokens": o}}

def test_retry_then_success_records_lesson():
    g, lessons = mk(); n = {"c": 0}
    def fn(m):
        n["c"] += 1
        if n["c"] < 2: raise TimeoutError("lento")
        return "ok"
    assert g.call(fn, agent="browser", action="open") == "ok" and n["c"] == 2
    assert lessons and lessons[0].resultado.startswith("Éxito") and lessons[0].agent == "browser"

def test_model_fallback_after_consecutive_failures():
    g, lessons = mk(); used = []
    def fn(m):
        used.append(m)
        if m == "gpt-4o": raise ConnectionError("caído")
        return usage()
    g.call(fn, models=["gpt-4o", "gpt-4o-mini"], agent="p", action="plan")
    assert used == ["gpt-4o", "gpt-4o", "gpt-4o-mini"]

def test_non_transient_raises_original_and_lesson():
    g, lessons = mk()
    with pytest.raises(ValueError): g.call(lambda m: (_ for _ in ()).throw(ValueError("mal")), agent="a", action="b")
    assert lessons[-1].resultado.startswith("Fallo")

def test_exhausted():
    g, _ = mk(retry=Retry(max_attempts=2), breaker_threshold=99)
    with pytest.raises(Exhausted): g.call(lambda m: (_ for _ in ()).throw(TimeoutError()), agent="a", action="b")

def test_budget_degrade_then_abort():
    g, _ = mk(budgets=[Budget("global", max_usd=0.01)]); used = []
    def fn(m): used.append(m); return usage(1000, 600)      # gpt-4o: $0.0085
    chain = ["gpt-4o", "gpt-4o-mini"]
    g.call(fn, models=chain, agent="a", action="x")
    g.call(fn, models=chain, agent="a", action="y")          # 85% -> degrada
    assert used == ["gpt-4o", "gpt-4o-mini"]
    g.ledger.charge(["global"], 1.0, 0)
    with pytest.raises(BudgetExceeded): g.call(fn, models=chain, agent="a", action="z")

def test_validation_repair():
    g, _ = mk()
    r = g.call(lambda m: {"x": 1}, validate=lambda r: ("ok" in r, "falta ok"), repair=lambda r, why: {**r, "ok": True})
    assert r == {"x": 1, "ok": True}

def test_validation_fails_exhausts():
    g, _ = mk(retry=Retry(max_attempts=2), breaker_threshold=99)
    with pytest.raises(Exhausted): g.call(lambda m: "malo", validate=lambda r: (False, "nope"))

def test_loop_detected():
    g, _ = mk()
    for _ in range(2): g.call(lambda m: 1, agent="a", action="x", args={"u": 1}, mission_id="m1")
    with pytest.raises(LoopDetected): g.call(lambda m: 1, agent="a", action="x", args={"u": 1}, mission_id="m1")

def test_circuit_opens_and_notifies():
    seen = []
    g, _ = mk(retry=Retry(max_attempts=1), breaker_threshold=3, notifiers=[lambda *a: seen.append(a)])
    for _ in range(3):
        with pytest.raises(Exhausted): g.call(lambda m: (_ for _ in ()).throw(TimeoutError()), agent="a", action="b")
    with pytest.raises(CircuitOpen): g.call(lambda m: 1, agent="a", action="b")

def test_spans_recorded_with_cost():
    sink = configure(sink=MemorySink())
    g, _ = mk()
    g.call(lambda m: usage(1000, 1000), models=["gpt-4o"], agent="a", action="x", mission_id="m")
    llm = [s for s in sink.spans if s["kind"] == "llm"][0]
    assert llm["tokens_in"] == 1000 and abs(llm["cost_usd"] - 0.0125) < 1e-9 and llm["agent"] == "a"
    assert any(s["kind"] == "step" and s["mission_id"] == "m" for s in sink.spans)

def test_timeout():
    import time
    g, _ = mk(retry=Retry(max_attempts=1))
    with pytest.raises(Exhausted): g.call(lambda m: time.sleep(1), timeout=0.05)
