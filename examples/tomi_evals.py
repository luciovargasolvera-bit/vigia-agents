"""Evals de Tomi con costo y latencia por escenario. No toca la lógica de seguridad de Tomi."""
import os, time
from vigia import eval_scenario, span, configure
configure()                                         # VIGIA_URL -> plano de control
RUN_ID = os.getenv("EVAL_RUN_ID") or time.strftime("run-%Y%m%d-%H%M%S")

def correr(escenarios, preguntar_cerebro):
    """escenarios: [{id, categoria, prompt, verifica(respuesta)->bool}]"""
    for esc in escenarios:
        with eval_scenario(RUN_ID, esc["id"], esc["categoria"]) as e:
            with span("preguntar_cerebro", "step", agent="tomi-core"):
                e.passed(esc["verifica"](preguntar_cerebro(esc["prompt"])))
    print(f"Resultados: /evals/runs/{RUN_ID}  |  comparar: /evals/compare?a=<baseline>&b={RUN_ID}")
