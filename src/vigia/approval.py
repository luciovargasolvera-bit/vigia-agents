"""Aprobadores: cómo el Guard pide una decisión humana. Todos devuelven 'approved' | 'denied' | 'expired'.
- RemoteApprover: usa el plano de control (Telegram con botones). Es el de producción.
- CallbackApprover: tu propia función (UI propia, Slack, tests).
- ConsoleApprover: pregunta por terminal (desarrollo).
Si pedir la aprobación falla (red, servidor caído), el Guard falla CERRADO: la acción se rechaza."""
from __future__ import annotations
import asyncio, inspect, os, time
import httpx

class Approver:
    def decide(self, ctx: dict, timeout: float) -> str: raise NotImplementedError
    async def adecide(self, ctx: dict, timeout: float) -> str:
        return await asyncio.to_thread(self.decide, ctx, timeout)

class RemoteApprover(Approver):
    def __init__(self, url: str, token: str | None = None, poll_s: float = 25.0):
        self.url, self.poll_s = url.rstrip("/"), poll_s
        tok = token or os.getenv("VIGIA_TOKEN")
        self.headers = {"Authorization": f"Bearer {tok}"} if tok else {}

    def decide(self, ctx, timeout):
        r = httpx.post(f"{self.url}/approvals", json={**ctx, "ttl_s": timeout}, headers=self.headers, timeout=10)
        r.raise_for_status(); aid = r.json()["id"]
        deadline = time.monotonic() + timeout + 5            # el servidor expira primero; este margen es solo red
        while (left := deadline - time.monotonic()) > 0:
            try:
                st = httpx.get(f"{self.url}/approvals/{aid}/wait", params={"timeout": min(self.poll_s, left)},
                               timeout=min(self.poll_s, left) + 10).json()["status"]
                if st != "pending": return st
            except httpx.HTTPError: time.sleep(1)
        return "expired"

    async def adecide(self, ctx, timeout):
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.post(f"{self.url}/approvals", json={**ctx, "ttl_s": timeout}, headers=self.headers)
            r.raise_for_status(); aid = r.json()["id"]
            deadline = time.monotonic() + timeout + 5
            while (left := deadline - time.monotonic()) > 0:
                try:
                    w = await c.get(f"{self.url}/approvals/{aid}/wait", params={"timeout": min(self.poll_s, left)}, timeout=min(self.poll_s, left) + 10)
                    if w.json()["status"] != "pending": return w.json()["status"]
                except httpx.HTTPError: await asyncio.sleep(1)
        return "expired"

def _status(v) -> str:
    return v if v in ("approved", "denied", "expired") else ("approved" if v else "denied")

class CallbackApprover(Approver):
    """fn(ctx) -> bool | 'approved'|'denied'|'expired'. Puede ser async."""
    def __init__(self, fn): self.fn = fn
    def decide(self, ctx, timeout):
        r = self.fn(ctx)
        if inspect.isawaitable(r):
            async def _w(): return await r
            r = asyncio.run(_w())
        return _status(r)
    async def adecide(self, ctx, timeout):
        r = await asyncio.to_thread(self.fn, ctx)
        if inspect.isawaitable(r): r = await r
        return _status(r)

class ConsoleApprover(Approver):
    def decide(self, ctx, timeout):
        print(f"\n🔐 {ctx['agent']}.{ctx['action']} (misión {ctx.get('mission_id') or '-'}, regla {ctx.get('rule')}) {ctx.get('summary', '')}")
        return "approved" if input("¿Aprobar? [s/N] ").strip().lower() in ("s", "si", "sí", "y", "yes") else "denied"
