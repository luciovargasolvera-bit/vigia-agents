"""Middleware para agentes FastAPI: continúa la traza del Director y mide cada petición."""
from ..tracing import adopt, span

def instrument(app, agent_id: str):
    @app.middleware("http")
    async def _vigia(request, call_next):
        adopt(request.headers, agent=agent_id)
        with span(f"{agent_id}:{request.url.path}", "step", agent=agent_id) as sp:
            resp = await call_next(request)
            if resp.status_code >= 500: sp.fail(f"HTTP {resp.status_code}")
            return resp
    return app
