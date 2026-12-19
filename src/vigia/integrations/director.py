"""Ejecuta un paso del Director de Misión (POST /execute) bajo un Guard, propagando la traza."""
import httpx
from ..tracing import headers

class AgentStepError(Exception):
    def __init__(self, msg, status_code=None): super().__init__(msg); self.status_code = status_code

def run_step(guard, *, agent_url, agent_id, action, mission_id, step_id, context_from_prev_step=None,
             memory_context=None, namespace=None, timeout=60.0, **guard_kw):
    payload = {"mission_id": mission_id, "step_id": step_id, "action": action,
               "context_from_prev_step": context_from_prev_step, "memory_context": memory_context}
    def _do(_model):
        r = httpx.post(f"{agent_url.rstrip('/')}/execute", json=payload, headers=headers(), timeout=timeout)
        if r.status_code >= 400: raise AgentStepError(f"HTTP {r.status_code}", r.status_code)
        data = r.json()
        if data.get("status") != "ok": raise AgentStepError(str(data.get("output"))[:300])
        return data
    return guard.call(_do, agent=agent_id, action=action, args=payload["action"], mission_id=mission_id,
                      namespace=namespace, **guard_kw)

async def arun_step(guard, *, agent_url, agent_id, action, mission_id, step_id, context_from_prev_step=None,
                    memory_context=None, namespace=None, timeout=60.0, **guard_kw):
    """Versión asyncio de run_step: usa guard.acall + httpx.AsyncClient."""
    payload = {"mission_id": mission_id, "step_id": step_id, "action": action,
               "context_from_prev_step": context_from_prev_step, "memory_context": memory_context}
    async def _do(_model):
        async with httpx.AsyncClient(timeout=timeout) as c:
            r = await c.post(f"{agent_url.rstrip('/')}/execute", json=payload, headers=headers())
        if r.status_code >= 400: raise AgentStepError(f"HTTP {r.status_code}", r.status_code)
        data = r.json()
        if data.get("status") != "ok": raise AgentStepError(str(data.get("output"))[:300])
        return data
    return await guard.acall(_do, agent=agent_id, action=action, args=payload["action"], mission_id=mission_id,
                             namespace=namespace, **guard_kw)
