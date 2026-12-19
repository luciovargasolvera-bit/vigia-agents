"""Motor de políticas declarativas: señales -> acciones.
Ejemplo YAML:
  - name: degradar-al-80
    when: {budget_pct_gte: 0.8}
    do: [{action: degrade_model}, {action: notify, level: warn}]
Señales: budget_pct, loop_count, consecutive_failures, attempt (numéricas, sufijos _gte _gt _lte _lt _eq)
         agent, action, model, namespace (texto, admiten comodines tipo 'browser*')."""
from __future__ import annotations
import fnmatch, json, operator
from dataclasses import dataclass, field

_OPS = {"gte": operator.ge, "gt": operator.gt, "lte": operator.le, "lt": operator.lt, "eq": operator.eq}
_TEXT = ("agent", "action", "model", "namespace")
ACTIONS = {"abort", "degrade_model", "switch_model", "open_circuit", "require_approval", "notify"}

@dataclass
class Action:
    name: str
    params: dict = field(default_factory=dict)
    rule: str = ""

DEFAULT_RULES = [
    {"name": "presupuesto-agotado", "when": {"budget_pct_gte": 1.0},
     "do": [{"action": "notify", "level": "crit"}, {"action": "abort", "reason": "budget"}]},
    {"name": "presupuesto-80", "when": {"budget_pct_gte": 0.8},
     "do": [{"action": "degrade_model"}, {"action": "notify", "level": "warn"}]},
    {"name": "bucle", "when": {"loop_count_gte": 3},
     "do": [{"action": "abort", "reason": "loop"}]},
    {"name": "fallos-consecutivos-2", "when": {"consecutive_failures_gte": 2},
     "do": [{"action": "switch_model"}]},
    {"name": "fallos-consecutivos-5", "when": {"consecutive_failures_gte": 5},
     "do": [{"action": "open_circuit", "cooldown_s": 60}, {"action": "notify", "level": "crit"}]},
]

def _match(when: dict, sig: dict) -> bool:
    for k, v in when.items():
        if k in _TEXT:
            if not fnmatch.fnmatch(str(sig.get(k, "")), str(v)): return False
            continue
        name, _, op = k.rpartition("_")
        if op not in _OPS: name, op = k, "eq"
        if name not in sig or not _OPS[op](sig[name], v): return False
    return True

class PolicyEngine:
    def __init__(self, rules: list[dict] | None = None):
        self.rules = DEFAULT_RULES if rules is None else rules
        self.validate()

    def validate(self):
        for r in self.rules:
            if "name" not in r or "when" not in r or "do" not in r:
                raise ValueError(f"regla inválida (requiere name/when/do): {r}")
            for d in r["do"]:
                if d.get("action") not in ACTIONS:
                    raise ValueError(f"regla '{r['name']}': acción desconocida {d.get('action')!r}; válidas: {sorted(ACTIONS)}")

    @classmethod
    def from_file(cls, path: str) -> "PolicyEngine":
        txt = open(path, encoding="utf-8").read()
        if path.endswith((".yaml", ".yml")):
            import yaml  # pip install vigia[yaml]
            data = yaml.safe_load(txt)
        else:
            data = json.loads(txt)
        return cls(data["policies"] if isinstance(data, dict) else data)

    def evaluate(self, signals: dict) -> list[Action]:
        out = []
        for r in self.rules:
            if _match(r["when"], signals):
                out += [Action(d["action"], {k: v for k, v in d.items() if k != "action"}, r["name"]) for d in r["do"]]
        return out
