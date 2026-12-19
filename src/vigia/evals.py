from .tracing import span

class eval_scenario(span):
    """Escenario de evals con traza propia (costo/latencia incluidos).
        with eval_scenario(run_id, "inj-web-03", "prompt_injection") as e:
            e.passed(ok)
    Si el escenario lanza excepción queda passed=False."""
    def __init__(self, run_id, scenario, category="", namespace="evals"):
        super().__init__(f"eval:{scenario}", "eval", namespace=namespace,
                         run_id=run_id, scenario=scenario, category=category)
        self._passed = None
    def passed(self, ok: bool): self._passed = bool(ok)
    def __exit__(self, et, ev, tb):
        self.a["passed"] = int(False if et else bool(self._passed))
        return super().__exit__(et, ev, tb)
