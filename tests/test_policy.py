import pytest, json
from vigia import PolicyEngine

def names(sig): return [a.name for a in PolicyEngine().evaluate(sig)]
BASE = dict(budget_pct=0, loop_count=0, consecutive_failures=0, attempt=1, agent="a", action="x", model="m", namespace="n")

def test_defaults():
    assert names(BASE) == []
    assert names({**BASE, "budget_pct": .85}) == ["degrade_model", "notify"]
    assert names({**BASE, "budget_pct": 1.0})[:2] == ["notify", "abort"]
    assert "abort" in names({**BASE, "loop_count": 3})
    assert "open_circuit" in names({**BASE, "consecutive_failures": 5})

def test_glob_and_custom(tmp_path):
    f = tmp_path / "p.json"
    f.write_text(json.dumps({"policies": [{"name": "browser-caro", "when": {"agent": "browser*", "budget_pct_gte": .5},
                                           "do": [{"action": "require_approval"}]}]}))
    e = PolicyEngine.from_file(str(f))
    assert [a.name for a in e.evaluate({**BASE, "agent": "browser-1", "budget_pct": .6})] == ["require_approval"]
    assert e.evaluate({**BASE, "agent": "mail", "budget_pct": .6}) == []

def test_yaml(tmp_path):
    pytest.importorskip("yaml")
    f = tmp_path / "p.yaml"
    f.write_text("- name: r\n  when: {attempt_gte: 2}\n  do: [{action: switch_model}]\n")
    assert PolicyEngine.from_file(str(f)).evaluate({**BASE, "attempt": 2})[0].name == "switch_model"

def test_invalid_action():
    with pytest.raises(ValueError): PolicyEngine([{"name": "x", "when": {}, "do": [{"action": "explotar"}]}])
