"""Precios por modelo (USD / 1M tokens). Edita pricing.json o apunta VIGIA_PRICING a tu archivo."""
import fnmatch, json, os
from importlib import resources

def _load():
    p = os.getenv("VIGIA_PRICING")
    txt = open(p, encoding="utf-8").read() if p else resources.files("vigia").joinpath("pricing.json").read_text(encoding="utf-8")
    return json.loads(txt)

_P = _load()

def _entry(model):
    m = _P["models"].get(model or "")
    if m is None:
        for pat, v in _P["models"].items():
            if "*" in pat and fnmatch.fnmatch(model or "", pat):
                return v
    return m or _P["default"]

def price(model, tokens_in, tokens_out, cached=0) -> float:
    m = _entry(model)
    disc = _P.get("cache_read_discount", 0.0)
    fresh = max(tokens_in - cached, 0)
    return (fresh * m["in"] + cached * m["in"] * (1 - disc) + tokens_out * m["out"]) / 1e6

def cheapest(models):
    return min(range(len(models)), key=lambda i: _entry(models[i])["in"] + _entry(models[i])["out"])

def estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4)
