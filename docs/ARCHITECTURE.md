# Arquitectura

```
            ┌──────────── Plano de control (vigia serve) ────────────┐
            │ ingesta de spans · costos · presupuestos · alertas      │
            │ salud de agentes (cuarentena/sondeo) · evals · dashboard│
            └───────▲──────────────────────────────┬─────────────────┘
        spans (HTTP, async, fail-open)      /control/state, /budget/check
                    │                              │
  ┌─────────────────┴───────── Biblioteca `vigia` (en cada proceso) ──▼──────┐
  │  Guard.call():  control → presupuesto → políticas → breaker → ejecutar    │
  │                 → validar/reparar → reintentar/fallback → lección         │
  └───────────────┬───────────────────────────────────────────────┬──────────┘
                  │ lecciones (/memory/commit)                    │ traza (X-Trace-Id)
           El Bibliotecario                          Director de Misión → agentes (/execute)
```

## Principios
1. **Fail-open**: si el plano de control cae, los agentes siguen (se pierde visibilidad, no disponibilidad).
2. **Sin dependencias duras**: el núcleo solo usa `httpx`; el servidor es un extra.
3. **Políticas como datos**: el comportamiento se configura sin tocar código.
4. **Aprender de los fallos**: cada recuperación o fallo definitivo genera una lección estructurada.

## Flujo de una llamada (`Guard.call`)
1. Consulta de cuarentena al plano de control (si hay `ControlClient`).
2. Señales: `budget_pct` (máx. local/remoto), `loop_count`, `consecutive_failures`, `attempt`.
3. `PolicyEngine.evaluate(señales)` → acciones (`degrade_model`, `switch_model`, `abort`, `open_circuit`, `require_approval`, `notify`).
4. Circuit breaker por (agente, acción): cerrado → abierto → semi-abierto (una sonda).
5. Ejecución con span por intento (tokens y USD) y cargo al ledger.
6. Validación de salida; si falla, `repair()` una vez; si persiste cuenta como fallo.
7. Fallo transitorio → backoff con jitter y reintento; no transitorio → se re-lanza el original; agotado → `Exhausted`.
8. Éxito tras reparación o fallo definitivo → `Lesson` a los `lesson_sinks`.

## Ciclo de salud de agentes (servidor)
`healthy → quarantined` (≥5 fallos seguidos, o ≥50% error con ≥10 spans en 5 min) `→ probing` (tras cooldown, duplicado en cada strike, tope 15 min) `→ healthy` (sonda ok) o `→ quarantined` (sonda falla). `POST /control/override` permite forzar un estado con TTL.

## Esquema de span
`span_id, trace_id, parent_id, name, kind (mission|step|llm|tool|memory|eval), agent, namespace, mission_id, step_id, model, start/end_ts, status, error, tokens_in/out/cached/saved, cost_usd, attrs`.
Los `tokens_saved` miden el ahorro atribuible a la memoria compartida.

## Privacidad
No se almacenan prompts ni respuestas; solo metadatos, conteos y mensajes de error truncados (500 caracteres). Revisa que tus errores no contengan secretos.

## Sync y async
`call` y `acall` comparten el núcleo (`_Run`, `_pre`, `_on_fail`, lecciones); solo cambia cómo se espera (hilo vs. `await`).
`_pre` devuelve (notificaciones, error pendiente) para que las notificaciones se entreguen **antes** de lanzar un `abort`.
En `acall`, las funciones síncronas se ejecutan con `asyncio.to_thread` y el contexto de traza (`contextvars`) viaja con cada tarea.

## Aprobaciones humanas
```
Guard (política require_approval) ──POST /approvals──▶ plano de control ──sendMessage + botones──▶ Telegram
      ▲  espera (long-poll /approvals/{id}/wait)            ▲                                         │
      └──────────── approved | denied | expired ────────────┴── getUpdates (callback_query) ◀────────┘
```
- La decisión vive en el servidor (SQLite): `pending → approved | denied | expired`, con `UPDATE … WHERE status='pending'` como compare-and-set.
- El Guard evalúa las políticas, luego pide aprobaciones y **después** pasa por el circuit breaker (así un rechazo no deja colgada una sonda half-open).
- Aprobada una regla dentro de una ejecución no se vuelve a pedir en los reintentos; con `remember: mission` tampoco en el resto de la misión.
- Un rechazo o un timeout generan una lección para la memoria compartida.
