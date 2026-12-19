# Vigía

**Reliability framework for AI agents** — tracing, real-time cost control and self-healing in one library plus a small control plane (LLMOps Control Plane). Works standalone (in-memory) or connected to a server.

**Framework de confiabilidad para agentes de IA**: observabilidad, control de costos y auto-reparación en tiempo real. Diseñado para arquitecturas multi-agente (orquestador + agentes + memoria compartida), pero funciona con cualquier función que llame a un LLM.

```
pip install vigia-agents     # librería (solo depende de httpx); el import sigue siendo `vigia`
pip install "vigia-agents[server]"  # + plano de control y dashboard
pip install "vigia-agents[yaml]"    # + políticas en YAML
```

## Qué resuelve

| Problema | Qué hace Vigía |
|---|---|
| "No sé cuánto gasta cada misión/agente" | Trazas con tokens y USD por span; agrega por namespace, agente, modelo y misión |
| "Un agente se quedó en bucle y quemó mi presupuesto" | Presupuestos por alcance, detector de bucles y circuit breaker |
| "Un modelo/agente falla y todo se cae" | Reintentos con backoff, fallback de modelos, cuarentena automática con sondeo |
| "El modelo devolvió basura" | Validación de salida + reparación + reintento |
| "Cometemos el mismo error dos veces" | Cada fallo o recuperación se convierte en una **lección** (Objetivo/Acción/Resultado/Lección) que se guarda en tu memoria compartida |

## Uso mínimo

```python
from vigia import Guard, Budget, Retry

guard = Guard(namespace="tomi-personal",
              budgets=[Budget("global", max_usd=1.0), Budget("agent:browser", max_tokens=200_000)])

def llamar(model):                       # tu código; recibe el modelo elegido por Vigía
    return cliente.chat(model=model, messages=msgs)   # respuesta con .usage (OpenAI/Anthropic/Ollama)

resp = guard.call(llamar, agent="planner", action="plan",
                  models=["gpt-4o", "gpt-4o-mini", "ollama/qwen2.5:7b"],   # de más capaz a más barato
                  mission_id="m-42", validate=lambda r: ("plan" in r.choices[0].message.content, "sin plan"))
```

Lo que pasa por debajo: al 80% del presupuesto baja al modelo más barato, al 100% aborta con `BudgetExceeded`; tras 2 fallos seguidos cambia de modelo; tras 5 abre el circuit breaker; 3 llamadas idénticas en la misma misión lanzan `LoopDetected`.

### Async (`acall`)

```python
async def llamar(model):                 # async def, o una función normal (se ejecuta en un hilo)
    return await cliente.chat(model=model, messages=msgs)

resp = await guard.acall(llamar, agent="planner", action="plan", models=[...], timeout=30)
await asyncio.gather(*[guard.acall(...) for _ in range(50)])   # seguro: trazas aisladas por tarea
```
Misma lógica que `call`. Diferencias: `timeout` **cancela** la corrutina de verdad; `validate`, `repair`, notificadores y `lesson_sinks` pueden ser `async`; una cancelación (`CancelledError`) no deja colgada la sonda del circuit breaker; el `ControlClient` usa `httpx.AsyncClient` (sin bloquear el event loop). Hay `arun_step` y `aquery_warnings` para el Director y el Bibliotecario.

## Políticas declarativas

```yaml
- name: navegador-caro-requiere-aprobacion
  when: {agent: "browser*", budget_pct_gte: 0.5}
  do: [{action: require_approval}]
```
Acciones: `abort`, `degrade_model`, `switch_model`, `open_circuit`, `require_approval`, `notify`. Valida con `vigia policies archivo.yaml`.

## Aprobaciones humanas por Telegram

Para acciones sensibles (borrar archivos, enviar correos, gastar mucho), una política pide permiso y el agente **espera** a que una persona toque un botón:

```yaml
- name: terminal-requiere-aprobacion
  when: {agent: "terminal*", action: "rm*"}
  do: [{action: require_approval, timeout_s: 300, remember: mission}]   # include_args: true (opcional)
```
```python
guard = Guard(policy=PolicyEngine.from_file("policies.yaml"), approver=RemoteApprover(os.environ["VIGIA_URL"]))
guard.call(...)   # ó await guard.acall(...): se bloquea hasta ✅ / ⛔ ; lanza ApprovalDenied o ApprovalTimeout
```
Configuración (en el servidor `vigia serve`):
1. Crea un bot con @BotFather → `TELEGRAM_BOT_TOKEN`. Escríbele un mensaje y ejecuta `vigia telegram whoami` para ver tu `chat_id` y `user_id`.
2. `TELEGRAM_CHAT_ID=<chat_id>` y `VIGIA_TELEGRAM_ALLOWED_USERS=<user_id>[,otros]` (en grupos es obligatorio listar usuarios).
3. `vigia telegram test` y `vigia doctor` para verificar. Por defecto usa *long-polling* (no necesita URL pública; un solo proceso por bot). Modo webhook: `VIGIA_TELEGRAM_MODE=webhook` + `VIGIA_TELEGRAM_WEBHOOK_SECRET`, y apunta el webhook de Telegram a `/telegram/webhook/<secreto>`.

Seguridad (diseñada para fallar cerrado):
- Solo los usuarios autorizados pueden decidir; cada solicitud lleva un *nonce* y las decisiones son atómicas e idempotentes (un segundo clic no cambia nada).
- Sin respuesta a tiempo → **expira y cuenta como rechazo**. Si el plano de control no responde al pedir la aprobación → también se rechaza.
- Los **argumentos de la acción no se envían a Telegram** salvo `include_args: true` (cuidado con secretos).
- `VIGIA_API_TOKEN` en el servidor exige `Authorization: Bearer` en toda escritura (POST/PUT); los clientes lo toman de `VIGIA_TOKEN`. **Defínelo siempre** si el servidor es alcanzable fuera de una red privada.
- Los rechazos se guardan como lecciones para el Bibliotecario. Sin `approver`, `require_approval` lanza `ApprovalRequired`.
- Alternativas: `CallbackApprover(fn)` para tu propia UI/Slack, `ConsoleApprover()` para desarrollo, o `POST /approvals/{id}/decide` (con token).

## Plano de control (opcional)

```
vigia serve --port 8080        # API + dashboard en /
export VIGIA_URL=http://localhost:8080
```
- Recibe spans (`POST /ingest/span`), calcula costos, expone `/costs`, `/economy`, `/traces`, `/live` (SSE).
- **Salud de agentes** (`/control/state`): cuarentena automática (N fallos seguidos o tasa de error alta) → sondeo tras cooldown → recuperación, con backoff exponencial. `Guard(control=ControlClient(url))` respeta la cuarentena en todos los procesos.
- **Presupuestos** (`PUT /budget`) y **alertas** (Telegram, correo, webhook).
- **Evals con costo** (`/evals/runs`, `/evals/compare`): detecta regresiones de costo, latencia y aciertos entre versiones.

## Integraciones

- `vigia.integrations.director.run_step`: ejecuta un paso `POST /execute` bajo Guard, propagando la traza.
- `vigia.integrations.fastapi.instrument(app, "browser")`: los agentes continúan la traza automáticamente.
- `vigia.integrations.bibliotecario.BibliotecarioSink`: guarda lecciones en `/memory/commit` (ajusta `payload_fn` a tu contrato).

## Estado y límites (v0.1)

Es una v0.3: API estable en lo esencial, pero puede cambiar. Conocido: el gasto local es por proceso (el plano de control unifica entre procesos), en `call` (síncrono) el `timeout` no mata el hilo del callback (en `acall` sí cancela), y no guarda prompts ni respuestas (solo metadatos y conteos).

Hoja de ruta: exportador OpenTelemetry (OTLP), Postgres como almacenamiento, repetición de trazas para depurar.

Licencia Apache-2.0. Ver `docs/ARCHITECTURE.md` y `CONTRIBUTING.md`.
