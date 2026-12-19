"""Cliente del plano de control. Falla abierto: si no responde, no frena a los agentes."""
import time
import httpx

class ControlClient:
    def __init__(self, url: str, ttl: float = 5.0, timeout: float = 1.5):
        self.url, self.ttl, self.timeout, self._cache = url.rstrip("/"), ttl, timeout, {}
    def _get(self, path, **params):
        key = (path, tuple(sorted(params.items()))); hit = self._cache.get(key)
        if hit and time.monotonic() - hit[0] < self.ttl: return hit[1]
        try: data = httpx.get(f"{self.url}{path}", params=params, timeout=self.timeout).json()
        except Exception: data = None
        self._cache[key] = (time.monotonic(), data); return data
    def agent_status(self, agent: str) -> str:
        d = self._get("/control/state")
        return ((d or {}).get("agents", {}).get(agent) or {}).get("status", "healthy")
    def budget_pct(self, namespace="", mission_id="", agent="") -> float:
        d = self._get("/budget/check", namespace=namespace, mission_id=mission_id, agent=agent)
        return float((d or {}).get("max_pct", 0.0))

    # ---- versiones async (no bloquean el event loop) ----
    async def _aget(self, path, **params):
        key = (path, tuple(sorted(params.items()))); hit = self._cache.get(key)
        if hit and time.monotonic() - hit[0] < self.ttl: return hit[1]
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as c:
                data = (await c.get(f"{self.url}{path}", params=params)).json()
        except Exception: data = None
        self._cache[key] = (time.monotonic(), data); return data
    async def aagent_status(self, agent: str) -> str:
        d = await self._aget("/control/state")
        return ((d or {}).get("agents", {}).get(agent) or {}).get("status", "healthy")
    async def abudget_pct(self, namespace="", mission_id="", agent="") -> float:
        d = await self._aget("/budget/check", namespace=namespace, mission_id=mission_id, agent=agent)
        return float((d or {}).get("max_pct", 0.0))
