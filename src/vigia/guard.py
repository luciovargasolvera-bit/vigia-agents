"""Guard: un único punto de entrada que combina presupuesto + políticas + auto-reparación + trazas.
`call` (síncrono) y `acall` (asyncio) comparten la misma lógica de decisión; solo difiere cómo se espera."""
from __future__ import annotations
import asyncio, collections, concurrent.futures, inspect, threading, time
from dataclasses import dataclass
from typing import Any, Callable, Optional, Sequence

from . import costs
from .errors import *
from .healing import CircuitBreaker, LoopDetector, Retry, Lesson
from .policy import PolicyEngine, Action
from .tracing import span

@dataclass
class Usage:
    tokens_in: int = 0; tokens_out: int = 0; cached: int = 0

def extract_usage(r: Any) -> Usage:
    """Entiende respuestas estilo OpenAI/Ollama (prompt_tokens) y Anthropic (input_tokens)."""
    u = r.get("usage") if isinstance(r, dict) else getattr(r, "usage", None)
    if u is None: return Usage()
    g = (lambda k: u.get(k) if isinstance(u, dict) else getattr(u, k, None))
    det = g("prompt_tokens_details")
    cached = (det.get("cached_tokens") if isinstance(det, dict) else getattr(det, "cached_tokens", 0)) if det else g("cache_read_input_tokens")
    return Usage(int(g("prompt_tokens") or g("input_tokens") or 0), int(g("completion_tokens") or g("output_tokens") or 0), int(cached or 0))

@dataclass
class Budget:
    scope: str = "global"            # global | ns:<namespace> | mission:<id> | agent:<id>
    max_usd: Optional[float] = None
    max_tokens: Optional[int] = None

class Ledger:
    """Contabilidad local en memoria (por proceso). Con plano de control, se combina con el gasto global."""
    def __init__(self): self._u = collections.defaultdict(lambda: [0.0, 0]); self._l = threading.Lock()
    def charge(self, scopes, usd, tokens):
        with self._l:
            for s in scopes: self._u[s][0] += usd; self._u[s][1] += tokens
    def spent(self, scope):
        with self._l: return tuple(self._u[scope])
    def reset(self):
        with self._l: self._u.clear()

class _Run:
    """Estado de una invocación de call/acall."""
    def __init__(self, g: "Guard", agent, action, models, args, goal, mission_id, namespace):
        self.agent, self.action, self.args, self.goal = agent, action, args, goal or f"{agent}.{action}"
        self.mission, self.ns = mission_id, namespace or g.namespace
        self.chain = list(models) if models else [None]
        self.br, self.scopes = g.breaker((agent, action)), g._scopes(self.ns, mission_id, agent)
        self.loops = g.loops.record(mission_id, agent, action, args) if mission_id else 0
        self.idx = self.attempt = 0; self.last = None; self.sp = None
        self.pending, self.approved_rules = [], set()   # aprobaciones humanas solicitadas por políticas
    @property
    def model(self): return self.chain[self.idx]

async def _maybe(v):
    return await v if inspect.isawaitable(v) else v

class Guard:
    def __init__(self, *, namespace="default", budgets: Sequence[Budget] = (), policy: PolicyEngine | None = None,
                 retry: Retry | None = None, breaker_threshold=5, breaker_cooldown=30.0, control=None,
                 lesson_sinks: Sequence[Callable[[Lesson], Any]] = (),
                 notifiers: Sequence[Callable[[str, str, dict], Any]] = (),
                 sleep: Callable[[float], None] = time.sleep, asleep: Callable[[float], Any] | None = None,
                 ledger: Ledger | None = None, approver=None):
        self.approver, self._approved = approver, set()
        self.namespace, self.budgets = namespace, list(budgets)
        self.policy, self.retry = policy or PolicyEngine(), retry or Retry()
        self.control, self.lesson_sinks, self.notifiers = control, list(lesson_sinks), list(notifiers)
        self.sleep, self.asleep = sleep, asleep or asyncio.sleep
        self.ledger, self.loops = ledger or Ledger(), LoopDetector()
        self._bk, self._bargs, self._lock = {}, (breaker_threshold, breaker_cooldown), threading.Lock()

    def breaker(self, key) -> CircuitBreaker:
        with self._lock: return self._bk.setdefault(key, CircuitBreaker(*self._bargs))

    # ---------- núcleo compartido (sin I/O bloqueante ni await) ----------
    def _scopes(self, ns, mission, agent):
        return ["global", f"ns:{ns}"] + ([f"mission:{mission}"] if mission else []) + [f"agent:{agent}"]

    def _local_pct(self, run: _Run) -> float:
        mine, pct = set(run.scopes), 0.0
        for b in self.budgets:
            if b.scope not in mine: continue
            usd, tok = self.ledger.spent(b.scope)
            if b.max_usd: pct = max(pct, usd / b.max_usd)
            if b.max_tokens: pct = max(pct, tok / b.max_tokens)
        return pct

    def _pre(self, run: _Run, remote_pct: float):
        """Evalúa políticas y breaker. Devuelve (notificaciones, error_pendiente); el llamador las despacha y lanza."""
        run.attempt += 1
        sig = dict(agent=run.agent, action=run.action, namespace=run.ns, model=run.model or "", attempt=run.attempt,
                   budget_pct=max(self._local_pct(run), remote_pct), loop_count=run.loops,
                   consecutive_failures=run.br.consecutive_failures)
        notes = []
        try:
            for a in self.policy.evaluate(sig): self._apply(a, run, sig, notes)
        except VigiaError as e:
            return notes, e
        return notes, None

    def _apply(self, a: Action, run: _Run, sig, notes):
        run.sp.event("policy", rule=a.rule, action=a.name)
        n, p = a.name, a.params
        if n == "abort":
            msg = f"política '{a.rule}': abortado ({p.get('reason', 'policy')}, budget={sig['budget_pct']:.0%}, loops={sig['loop_count']})"
            raise {"budget": BudgetExceeded, "loop": LoopDetected}.get(p.get("reason"), VigiaError)(msg)
        if n == "degrade_model" and len(run.chain) > 1 and run.chain[0] is not None: run.idx = costs.cheapest(run.chain)
        elif n == "switch_model": run.idx = min(run.idx + 1, len(run.chain) - 1)
        elif n == "open_circuit": run.br.force_open(p.get("cooldown_s"))
        elif n == "require_approval":
            if self.approver is None: raise ApprovalRequired(f"política '{a.rule}' requiere aprobación humana (configura Guard(approver=...))")
            if a.rule not in run.approved_rules: run.pending.append({"rule": a.rule, **p})
        elif n == "notify": notes.append((p.get("level", "info"), f"[{a.rule}] {sig['agent']}.{sig['action']}", sig))

    def _account(self, run, s, result, usage_fn):
        u = (usage_fn or extract_usage)(result); usd = 0.0
        if run.model:
            s.record_llm(run.model, u.tokens_in, u.tokens_out, u.cached)
            usd = costs.price(run.model, u.tokens_in, u.tokens_out, u.cached)
        self.ledger.charge(run.scopes, usd, u.tokens_in + u.tokens_out)

    def _span_name(self, run):
        return (f"llm:{run.model}#{run.attempt}", "llm") if run.model else (f"tool:call#{run.attempt}", "tool")

    def _ok_lesson(self, run) -> Lesson | None:
        if run.attempt <= 1 and run.idx == 0: return None
        return Lesson(objetivo=run.goal, accion=_short(run.args), resultado="Éxito tras auto-reparación",
                      leccion=f"{run.agent}.{run.action} se recuperó con modelo={run.model} tras {run.attempt - 1} intento(s) fallido(s) ({type(run.last).__name__ if run.last else 'política'}). Probar ese camino primero.",
                      agent=run.agent, namespace=run.ns, trace_id=run.sp.tid)

    def _on_fail(self, run, exc):
        """-> (delay | None, lesson | None, Exhausted | None). delay != None => reintentar."""
        run.br.failure(); run.last = exc
        run.sp.event("failure", attempt=run.attempt, error=type(exc).__name__, model=run.model)
        recoverable = isinstance(exc, ValidationFailed) or self.retry.is_transient(exc)
        if recoverable and run.attempt < self.retry.max_attempts: return self.retry.delay(run.attempt), None, None
        lesson = Lesson(objetivo=run.goal, accion=_short(run.args), resultado=f"Fallo: {type(exc).__name__}",
                        leccion=f"{run.agent}.{run.action} falló tras {run.attempt} intento(s) con modelo={run.model}: {str(exc)[:160]}. No repetir igual; cambiar parámetros o agente.",
                        agent=run.agent, namespace=run.ns, trace_id=run.sp.tid)
        return None, lesson, (Exhausted(f"{run.agent}.{run.action}: {run.attempt} intentos agotados") if recoverable else None)

    # ---------- aprobaciones humanas ----------
    def _approval_req(self, run, req):
        """-> (ctx, timeout, clave_recordar | None). Por defecto NO se envían los argumentos de la acción."""
        ctx = dict(agent=run.agent, action=run.action, namespace=run.ns, mission_id=run.mission or "", trace_id=run.sp.tid,
                   rule=req["rule"], summary=_short(run.args)[:300] if req.get("include_args") else "")
        key = (run.mission, run.agent, run.action, req["rule"]) if req.get("remember") == "mission" and run.mission else None
        return ctx, float(req.get("timeout_s", 300)), key

    def _approval_outcome(self, run, req, status, key):
        """-> (error | None, lesson | None)"""
        run.sp.event("approval", rule=req["rule"], status=status)
        if status == "approved":
            run.approved_rules.add(req["rule"])
            if key: self._approved.add(key)
            return None, None
        timeout = status == "expired"
        lesson = Lesson(objetivo=run.goal, accion=_short(run.args), resultado="Rechazado por humano" if not timeout else "Sin respuesta humana",
                        leccion=f"{run.agent}.{run.action} {'fue rechazada' if not timeout else 'no recibió aprobación a tiempo'} (regla {req['rule']}). No reintentar sin cambiar el plan.",
                        agent=run.agent, namespace=run.ns, trace_id=run.sp.tid)
        return (ApprovalTimeout if timeout else ApprovalDenied)(f"{run.agent}.{run.action}: {'sin respuesta a tiempo' if timeout else 'rechazada por un humano'} (regla {req['rule']})"), lesson

    def _approve_sync(self, run):
        while run.pending:
            req = run.pending.pop(0); ctx, to, key = self._approval_req(run, req)
            if key and key in self._approved: run.approved_rules.add(req["rule"]); continue
            try: status = self.approver.decide(ctx, to)
            except Exception as e:
                run.sp.event("approval_error", error=type(e).__name__); status = "denied"     # falla cerrado
            err, lesson = self._approval_outcome(run, req, status, key)
            if lesson: self._dispatch(lessons=[lesson])
            if err: raise err

    async def _approve_async(self, run):
        while run.pending:
            req = run.pending.pop(0); ctx, to, key = self._approval_req(run, req)
            if key and key in self._approved: run.approved_rules.add(req["rule"]); continue
            try: status = await self.approver.adecide(ctx, to)
            except Exception as e:
                run.sp.event("approval_error", error=type(e).__name__); status = "denied"
            err, lesson = self._approval_outcome(run, req, status, key)
            if lesson: await self._adispatch(lessons=[lesson])
            if err: raise err

    # ---------- versión síncrona ----------
    def _run_sync(self, fn, model, timeout):
        if not timeout: return fn(model)
        ex = concurrent.futures.ThreadPoolExecutor(max_workers=1); fut = ex.submit(fn, model)
        try: return fut.result(timeout)
        except concurrent.futures.TimeoutError: raise TimeoutError(f"timeout de {timeout}s") from None
        finally: ex.shutdown(wait=False)

    def _dispatch(self, notes=(), lessons=()):
        for lvl, msg, ctx in notes:
            for n in self.notifiers:
                try: n(lvl, msg, ctx)
                except Exception: pass
        for l in lessons:
            for s in self.lesson_sinks:
                try: s(l)
                except Exception: pass

    def call(self, fn: Callable[[Optional[str]], Any], *, agent="agent", action="call", models: Sequence[str] | None = None,
             args: Any = None, goal: str | None = None, mission_id: str | None = None, namespace: str | None = None,
             validate: Callable[[Any], Any] | None = None, repair: Callable[[Any, str], Any] | None = None,
             usage_fn: Callable[[Any], Usage] | None = None, timeout: float | None = None):
        """Ejecuta fn(model) con presupuesto, políticas, reintentos, fallback de modelos, validación/reparación
        y lecciones. `models` va de más capaz/caro a más barato."""
        run = _Run(self, agent, action, models, args, goal, mission_id, namespace)
        if self.control and self.control.agent_status(agent) == "quarantined":
            raise CircuitOpen(f"agente '{agent}' en cuarentena (plano de control)")
        with span(f"{agent}.{action}", "step", agent=agent, namespace=run.ns, mission_id=mission_id) as sp:
            run.sp = sp
            while True:
                remote = self.control.budget_pct(run.ns, mission_id or "", agent) if self.control else 0.0
                notes, err = self._pre(run, remote); self._dispatch(notes)
                if err: raise err
                if run.pending: self._approve_sync(run)
                run.br.before_call()
                try:
                    name, kind = self._span_name(run)
                    with span(name, kind) as s:
                        result = self._run_sync(fn, run.model, timeout)
                        self._account(run, s, result, usage_fn)
                    if validate:
                        ok, why = _norm(validate(result))
                        if not ok and repair:
                            sp.event("repair", reason=why); result = repair(result, why); ok, why = _norm(validate(result))
                        if not ok: raise ValidationFailed(why, result)
                    run.br.success(); self._dispatch(lessons=[l for l in [self._ok_lesson(run)] if l])
                    return result
                except Exception as exc:
                    delay, lesson, final = self._on_fail(run, exc)
                    if delay is not None: self.sleep(delay); continue
                    self._dispatch(lessons=[lesson])
                    if final: raise final from exc
                    raise
                except BaseException:
                    run.br.abandon(); raise

    # ---------- versión asyncio ----------
    async def _actl(self, meth, *a):
        c, am = self.control, getattr(self.control, "a" + meth, None)
        return await am(*a) if am else await asyncio.to_thread(getattr(c, meth), *a)

    async def _arun(self, fn, model, timeout):
        async def go():
            if inspect.iscoroutinefunction(fn): return await fn(model)
            return await _maybe(await asyncio.to_thread(fn, model))   # sync bloqueante -> hilo; lambdas que devuelven corrutinas -> await
        try: return await (asyncio.wait_for(go(), timeout) if timeout else go())
        except asyncio.TimeoutError: raise TimeoutError(f"timeout de {timeout}s") from None

    async def _adispatch(self, notes=(), lessons=()):
        for lvl, msg, ctx in notes:
            for n in self.notifiers:
                try: await _maybe(n(lvl, msg, ctx))
                except Exception: pass
        for l in lessons:
            for s in self.lesson_sinks:
                try: await _maybe(s(l))
                except Exception: pass

    async def acall(self, fn: Callable[[Optional[str]], Any], *, agent="agent", action="call", models: Sequence[str] | None = None,
                    args: Any = None, goal: str | None = None, mission_id: str | None = None, namespace: str | None = None,
                    validate: Callable[[Any], Any] | None = None, repair: Callable[[Any, str], Any] | None = None,
                    usage_fn: Callable[[Any], Usage] | None = None, timeout: float | None = None):
        """Igual que `call` pero para asyncio. `fn` puede ser `async def` o una función normal (se ejecuta en un hilo);
        `validate`, `repair`, `usage_fn`, los notificadores y los lesson_sinks pueden ser async. El `timeout`
        cancela de verdad la corrutina. Es seguro lanzar muchas `acall` concurrentes con asyncio.gather."""
        run = _Run(self, agent, action, models, args, goal, mission_id, namespace)
        if self.control and await self._actl("agent_status", agent) == "quarantined":
            raise CircuitOpen(f"agente '{agent}' en cuarentena (plano de control)")
        with span(f"{agent}.{action}", "step", agent=agent, namespace=run.ns, mission_id=mission_id) as sp:
            run.sp = sp
            while True:
                remote = await self._actl("budget_pct", run.ns, mission_id or "", agent) if self.control else 0.0
                notes, err = self._pre(run, remote); await self._adispatch(notes)
                if err: raise err
                if run.pending: await self._approve_async(run)
                run.br.before_call()
                try:
                    name, kind = self._span_name(run)
                    with span(name, kind) as s:
                        result = await self._arun(fn, run.model, timeout)
                        u_fn = (lambda r: usage_fn(r)) if usage_fn else None
                        if usage_fn and inspect.iscoroutinefunction(usage_fn):
                            u = await usage_fn(result); u_fn = lambda r, _u=u: _u
                        self._account(run, s, result, u_fn)
                    if validate:
                        ok, why = _norm(await _maybe(validate(result)))
                        if not ok and repair:
                            sp.event("repair", reason=why); result = await _maybe(repair(result, why))
                            ok, why = _norm(await _maybe(validate(result)))
                        if not ok: raise ValidationFailed(why, result)
                    run.br.success(); await self._adispatch(lessons=[l for l in [self._ok_lesson(run)] if l])
                    return result
                except Exception as exc:
                    delay, lesson, final = self._on_fail(run, exc)
                    if delay is not None: await _maybe(self.asleep(delay)); continue
                    await self._adispatch(lessons=[lesson])
                    if final: raise final from exc
                    raise
                except BaseException:       # CancelledError, KeyboardInterrupt: no dejar la sonda half-open colgada
                    run.br.abandon(); raise

def _norm(v):
    return (bool(v[0]), str(v[1])) if isinstance(v, tuple) else (bool(v), "validación falló")

def _short(a): return str(a)[:200] if a is not None else ""
