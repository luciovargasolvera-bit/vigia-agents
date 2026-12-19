"""Conecta Vigía con El Bibliotecario: cada lección (éxito tras reparación o fallo) se guarda como memoria,
y se pueden consultar alertas de fallos previos antes de actuar. Ajusta `payload_fn` a tu contrato real."""
import threading
import httpx

def _default_payload(lesson, namespace):
    return {"namespace": namespace, "agent": lesson.agent, "visibility": "namespace",
            "content": lesson.as_text(), "structured": lesson.as_dict()}

class BibliotecarioSink:
    """Úsalo como lesson_sink: Guard(lesson_sinks=[BibliotecarioSink(url, 'tomi-personal')])."""
    def __init__(self, url, namespace, payload_fn=_default_payload, timeout=5.0):
        self.url, self.ns, self.payload_fn, self.timeout = url.rstrip("/"), namespace, payload_fn, timeout
    def __call__(self, lesson):
        body = self.payload_fn(lesson, self.ns)
        threading.Thread(target=self._post, args=(body,), daemon=True).start()
    def _post(self, body):
        try: httpx.post(f"{self.url}/memory/commit", json=body, timeout=self.timeout)
        except Exception: pass

def query_warnings(url, namespace, agent, task, timeout=3.0) -> dict:
    """POST /memory/query -> contexto mínimo + alertas de fallos previos. {} si no responde."""
    try:
        return httpx.post(f"{url.rstrip('/')}/memory/query", timeout=timeout,
                          json={"namespace": namespace, "agent": agent, "task": task}).json()
    except Exception:
        return {}

async def aquery_warnings(url, namespace, agent, task, timeout=3.0) -> dict:
    """Versión async de query_warnings."""
    try:
        async with httpx.AsyncClient(timeout=timeout) as c:
            return (await c.post(f"{url.rstrip('/')}/memory/query", json={"namespace": namespace, "agent": agent, "task": task})).json()
    except Exception:
        return {}
