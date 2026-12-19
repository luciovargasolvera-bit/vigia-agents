"""Piezas de auto-reparación: circuit breaker, detector de bucles, reintentos, lecciones."""
from __future__ import annotations
import hashlib, json, random, threading, time, collections
from dataclasses import dataclass, asdict
from .errors import CircuitOpen

class CircuitBreaker:
    CLOSED, OPEN, HALF = "closed", "open", "half_open"
    def __init__(self, failure_threshold=5, cooldown=30.0, clock=time.monotonic):
        self.threshold, self.cooldown, self.clock = failure_threshold, cooldown, clock
        self.state, self.consecutive_failures, self._until, self._probe = self.CLOSED, 0, 0.0, False
        self._lock = threading.Lock()
    def before_call(self):
        with self._lock:
            if self.state == self.OPEN:
                if self.clock() < self._until: raise CircuitOpen(f"circuito abierto ({self._until - self.clock():.0f}s restantes)")
                self.state, self._probe = self.HALF, False
            if self.state == self.HALF:
                if self._probe: raise CircuitOpen("circuito semi-abierto: ya hay una sonda en curso")
                self._probe = True
    def success(self):
        with self._lock: self.state, self.consecutive_failures, self._probe = self.CLOSED, 0, False
    def failure(self):
        with self._lock:
            self.consecutive_failures += 1; self._probe = False
            if self.state == self.HALF or self.consecutive_failures >= self.threshold: self._open(self.cooldown)
    def abandon(self):
        """La llamada fue cancelada (p. ej. asyncio.CancelledError): libera la sonda sin contar éxito ni fallo."""
        with self._lock: self._probe = False
    def force_open(self, cooldown: float | None = None):
        with self._lock: self._open(cooldown or self.cooldown)
    def _open(self, cd): self.state, self._until = self.OPEN, self.clock() + cd

class LoopDetector:
    """Cuenta llamadas idénticas (agent, action, args) dentro de una misión."""
    def __init__(self, max_missions=1000):
        self._c: "collections.OrderedDict[str,int]" = collections.OrderedDict(); self.max = max_missions
        self._lock = threading.Lock()
    def record(self, mission_id, agent, action, args) -> int:
        h = hashlib.sha1(json.dumps([mission_id, agent, action, args], sort_keys=True, default=str).encode()).hexdigest()
        with self._lock:
            self._c[h] = self._c.get(h, 0) + 1; self._c.move_to_end(h)
            while len(self._c) > self.max * 10: self._c.popitem(last=False)
            return self._c[h]

_TRANSIENT_NAMES = {"ReadTimeout", "ConnectTimeout", "ConnectError", "RemoteProtocolError", "PoolTimeout",
                    "RateLimitError", "APIConnectionError", "APITimeoutError", "InternalServerError", "ServiceUnavailableError"}
_TRANSIENT_HTTP = {408, 409, 425, 429, 500, 502, 503, 504}

def default_is_transient(exc: BaseException) -> bool:
    if isinstance(exc, (TimeoutError, ConnectionError)): return True
    if type(exc).__name__ in _TRANSIENT_NAMES: return True
    code = getattr(exc, "status_code", None) or getattr(getattr(exc, "response", None), "status_code", None)
    return code in _TRANSIENT_HTTP

@dataclass
class Retry:
    max_attempts: int = 3
    base: float = 0.5
    cap: float = 8.0
    jitter: float = 0.25
    is_transient: callable = default_is_transient
    def delay(self, attempt: int) -> float:
        d = min(self.cap, self.base * 2 ** (attempt - 1))
        return d * (1 + random.uniform(-self.jitter, self.jitter))

@dataclass
class Lesson:
    """Formato compatible con el Bibliotecario: Objetivo, Acción, Resultado, Lección."""
    objetivo: str; accion: str; resultado: str; leccion: str
    agent: str = ""; namespace: str = ""; trace_id: str = ""
    def as_dict(self): return asdict(self)
    def as_text(self):
        return f"Objetivo: {self.objetivo}\nAcción: {self.accion}\nResultado: {self.resultado}\nLección: {self.leccion}"
