"""Trazas y spans. Funciona sin servidor (MemorySink) o enviando al plano de control (HttpSink)."""
from __future__ import annotations
import collections, contextvars, functools, os, queue, threading, time, uuid
from . import costs

_ctx: contextvars.ContextVar = contextvars.ContextVar("vigia_ctx", default=None)  # (trace_id, span_id, base)

class Sink:
    def emit(self, span: dict) -> None: ...

class NullSink(Sink): ...

class MemorySink(Sink):
    def __init__(self, maxlen: int = 10000):
        self.spans = collections.deque(maxlen=maxlen)
    def emit(self, span): self.spans.append(span)

class HttpSink(Sink):
    """Cola en segundo plano; si el plano de control cae, descarta en silencio (nunca bloquea al agente)."""
    def __init__(self, url: str, timeout: float = 3.0, maxsize: int = 5000, token: str | None = None):
        import httpx
        token = token or os.getenv("VIGIA_TOKEN")
        self.url, self._q = url.rstrip("/"), queue.Queue(maxsize=maxsize)
        self._c = httpx.Client(timeout=timeout, headers={"Authorization": f"Bearer {token}"} if token else {})
        threading.Thread(target=self._run, daemon=True).start()
    def _run(self):
        while True:
            s = self._q.get()
            try: self._c.post(f"{self.url}/ingest/span", json=s)
            except Exception: pass
    def emit(self, span):
        try: self._q.put_nowait(span)
        except queue.Full: pass

_sink: Sink = NullSink()

def configure(url: str | None = None, sink: Sink | None = None, enabled: bool = True) -> Sink:
    global _sink
    if not enabled or os.getenv("VIGIA_ENABLED", "1") == "0": _sink = NullSink()
    elif sink is not None: _sink = sink
    elif (url or os.getenv("VIGIA_URL")): _sink = HttpSink(url or os.getenv("VIGIA_URL"))
    else: _sink = MemorySink()
    return _sink

def get_sink() -> Sink: return _sink
configure()

def _id() -> str: return uuid.uuid4().hex[:16]

def headers() -> dict:
    """Propaga la traza a otro servicio (agente, Bibliotecario)."""
    c = _ctx.get()
    return {"X-Trace-Id": c[0], "X-Parent-Span": c[1]} if c else {}

def adopt(request_headers, **base) -> None:
    """En el servicio receptor: continúa la traza del llamador."""
    h = {k.lower(): v for k, v in dict(request_headers).items()}
    _ctx.set((h.get("x-trace-id") or _id(), h.get("x-parent-span"), base))

_KNOWN = ("agent", "namespace", "mission_id", "step_id")

class span:
    def __init__(self, name: str, kind: str = "step", **attrs):
        self.name, self.kind, self.a = name, kind, attrs
        self.out = dict(tokens_in=0, tokens_out=0, tokens_cached=0, tokens_saved=0, model=None)
        self._events, self._fail = [], None

    def __enter__(self):
        parent = _ctx.get()
        self.tid, self.pid = (parent[0], parent[1]) if parent else (_id(), None)
        self.base = parent[2] if parent else {}
        self.sid, self.t0 = _id(), time.time()
        inherit = {k: v for k, v in self.a.items() if k in _KNOWN and v is not None}
        self._tok = _ctx.set((self.tid, self.sid, {**self.base, **inherit}))
        return self

    def record_llm(self, model, tokens_in, tokens_out, cached=0):
        self.out.update(model=model, tokens_in=tokens_in, tokens_out=tokens_out, tokens_cached=cached)
    def saved(self, n: int): self.out["tokens_saved"] += n
    def set(self, **kw): self.a.update(kw)
    def event(self, name: str, **kw): self._events.append({"t": time.time(), "name": name, **kw})
    def fail(self, reason: str): self._fail = reason

    def __exit__(self, et, ev, tb):
        _ctx.reset(self._tok)
        b = {**self.base, **self.a}
        known = {k: b.pop(k) for k in _KNOWN if k in b}
        if self._events: b["events"] = self._events
        err = (str(ev)[:500] if ev else self._fail)
        cost = costs.price(self.out["model"], self.out["tokens_in"], self.out["tokens_out"], self.out["tokens_cached"]) if self.kind == "llm" else 0.0
        _sink.emit(dict(span_id=self.sid, trace_id=self.tid, parent_id=self.pid, name=self.name,
                        kind=self.kind, start_ts=self.t0, end_ts=time.time(),
                        status="error" if (et or self._fail) else "ok", error=err,
                        attrs=b, cost_usd=cost, **known, **self.out))
        return False

def traced(name=None, kind="step", **attrs):
    def deco(fn):
        @functools.wraps(fn)
        def w(*a, **k):
            with span(name or fn.__name__, kind, **attrs): return fn(*a, **k)
        return w
    return deco
