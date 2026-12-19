# Changelog
## 0.3.0
- Aprobaciones humanas por Telegram: acción `require_approval` con espera real en `call`/`acall`; `RemoteApprover`, `CallbackApprover`, `ConsoleApprover`; errores `ApprovalDenied`/`ApprovalTimeout`.
- Servidor: `/approvals` (+ `/wait`, `/decide`), long-polling o webhook de Telegram, usuarios autorizados, nonce, expiración, dashboard.
- `VIGIA_API_TOKEN`/`VIGIA_TOKEN`: autenticación Bearer en escrituras.
- CLI: `vigia telegram whoami|test`; `vigia doctor` revisa usuarios autorizados y token.
## 0.2.0
- `Guard.acall`: versión asyncio de `call` (timeout con cancelación real, hooks async, seguro con `gather`).
- `ControlClient.aagent_status` / `abudget_pct` (httpx async); `arun_step`, `aquery_warnings`.
- `CircuitBreaker.abandon()`: una cancelación en half-open ya no deja la sonda bloqueada.
- Refactor: `call` y `acall` comparten el núcleo de decisión.
## 0.1.0
- Versión inicial: Guard, políticas, breaker, trazas, plano de control, evals, alertas.
