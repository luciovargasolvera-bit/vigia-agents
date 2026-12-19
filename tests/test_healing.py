import pytest
from vigia.healing import CircuitBreaker, LoopDetector, default_is_transient
from vigia import CircuitOpen

def test_breaker_cycle():
    t = [0.0]; b = CircuitBreaker(failure_threshold=2, cooldown=10, clock=lambda: t[0])
    b.before_call(); b.failure(); b.before_call(); b.failure()
    with pytest.raises(CircuitOpen): b.before_call()
    t[0] = 11; b.before_call()                       # half-open: una sonda
    with pytest.raises(CircuitOpen): b.before_call()  # segunda sonda bloqueada
    b.failure(); assert b.state == "open"             # sonda falla -> reabre
    t[0] = 30; b.before_call(); b.success(); assert b.state == "closed" and b.consecutive_failures == 0

def test_loops():
    d = LoopDetector()
    assert [d.record("m", "a", "x", {"u": 1}) for _ in range(3)] == [1, 2, 3]
    assert d.record("m", "a", "x", {"u": 2}) == 1

def test_transient():
    class E(Exception): status_code = 503
    assert default_is_transient(TimeoutError()) and default_is_transient(E())
    assert not default_is_transient(ValueError())
