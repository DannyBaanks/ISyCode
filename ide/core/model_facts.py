"""What each provider's own ``/models`` list says about a model: window, output and price.

Only numbers the provider sent, kept with the connection that sent them. No request is
made here: the list the IDE already asks for is read a little further.
"""
from __future__ import annotations

import json
import math
from functools import lru_cache

from core.ide_state import atomic_write, state_home, state_lock

MAX_ROWS = 2000
_CONTEXT = ("max_input_tokens", "context_length", "context_window", "inputTokenLimit", "max_model_len", "max_context_length")
_OUTPUT = ("max_output_tokens", "outputTokenLimit", "max_completion_tokens")


def _path():
    return state_home() / "model_facts.json"


def _whole(value) -> int | None:
    return value if type(value) is int and 0 < value <= 10**9 else None


def _per_million(value) -> float | None:
    """Prices come per token, as text or number."""
    try:
        price = float(value) * 1_000_000
    except (TypeError, ValueError):
        return None
    return round(price, 6) if math.isfinite(price) and 0 <= price < 10_000 else None


def facts_of(item: dict) -> dict:
    top = item.get("top_provider") if isinstance(item.get("top_provider"), dict) else {}
    pricing = item.get("pricing") if isinstance(item.get("pricing"), dict) else {}
    facts = {
        "context": next((n for n in (_whole(item.get(key)) for key in _CONTEXT) if n), None),
        "output": next((n for n in (_whole(row.get(key)) for row in (item, top) for key in _OUTPUT) if n), None),
        "price_in": _per_million(pricing.get("prompt")), "price_out": _per_million(pricing.get("completion")),
        "price_cache": _per_million(pricing.get("input_cache_read")),
    }
    return {key: value for key, value in facts.items() if value is not None}


@lru_cache(maxsize=4)
def _read(path, stamp) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _load() -> dict:
    path = _path()
    try:
        stamp = path.stat().st_mtime_ns
    except OSError:
        return {}
    return _read(path, stamp)


def remember(provider: str, items) -> None:
    rows = {}
    for item in items if isinstance(items, list) else []:
        if isinstance(item, dict) and isinstance(item.get("id") or item.get("name"), str):
            facts = facts_of(item)
            if facts:
                rows[f"{provider}::{str(item.get('id') or item.get('name')).removeprefix('models/')}"] = facts
    if not rows:
        return
    path = _path()
    with state_lock(path.with_suffix(".lock")):
        data = {key: value for key, value in _load().items() if not key.startswith(provider + "::")}
        data.update(rows)
        atomic_write(path, json.dumps(dict(list(data.items())[-MAX_ROWS:]), ensure_ascii=False) + "\n")


def lookup(provider: str, model: str) -> dict:
    row = _load().get(f"{provider}::{model}")
    return row if isinstance(row, dict) else {}


__all__ = ["facts_of", "lookup", "remember"]
