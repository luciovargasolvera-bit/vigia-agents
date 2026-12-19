"""Director de Misión con Vigía: cada paso corre bajo Guard, con memoria y plano de control conectados.
Variables: VIGIA_URL (plano de control), BIBLIOTECARIO_URL."""
import os, vigia
from vigia import Guard, Budget, ControlClient, PolicyEngine
from vigia.integrations.bibliotecario import BibliotecarioSink, query_warnings
from vigia.integrations.director import run_step

vigia.configure()                                   # lee VIGIA_URL; sin ella, trazas en memoria
BIB = os.getenv("BIBLIOTECARIO_URL", "http://bibliotecario.railway.internal:8080")
ctrl = ControlClient(os.environ["VIGIA_URL"]) if os.getenv("VIGIA_URL") else None

guard = Guard(namespace="tomi-personal",
              budgets=[Budget("global", max_usd=2.0), Budget("ns:tomi-personal", max_usd=1.0)],
              policy=PolicyEngine.from_file("examples/policies.example.yaml") if os.path.exists("examples/policies.example.yaml") else None,
              control=ctrl,
              lesson_sinks=[BibliotecarioSink(BIB, "tomi-personal")],
              notifiers=[lambda lvl, msg, ctx: print(f"[{lvl}] {msg}")])

def ejecutar_plan(mission_id, plan, agentes):
    """plan: [{agent, action, ...}]  agentes: {agent_id: url}"""
    with vigia.span(f"mision:{mission_id}", "mission", namespace="tomi-personal", mission_id=mission_id):
        prev = None
        for i, paso in enumerate(plan[:6]):
            memoria = query_warnings(BIB, "tomi-personal", paso["agent"], paso["action"])
            prev = run_step(guard, agent_url=agentes[paso["agent"]], agent_id=paso["agent"], action=paso["action"],
                            mission_id=mission_id, step_id=f"s{i}", context_from_prev_step=prev,
                            memory_context=memoria, namespace="tomi-personal")["output"]
        return prev
