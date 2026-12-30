"""How hard each model can think, in the provider's own words.

The levels and the default come from the provider's model list, or from its CLI, and are
kept on disk with the connection that sent them. Nothing here says which model has which
level: a provider that does not publish them stays ``silent`` and the IDE offers no choice.

Who publishes them, and where (official documentation, read on 30 December 2026):

==================  ==========================================================
Codex CLI           ``model/list``: supportedReasoningEfforts, defaultReasoningEffort
Claude Code CLI     ``initialize``: supportedEffortLevels (no default)
Anthropic API       ``/v1/models``: capabilities.effort (no default)
OpenRouter          ``/models``: reasoning.supported_efforts, default_effort
xAI                 ``/v1/models``: capabilities.reasoning_effort, default_reasoning_effort
DeepSeek            ``/models``: effort.supported_levels, default_level
Mistral             ``/v1/models``: reasoning_efforts (no default)
Venice              ``/models``: model_spec.capabilities.reasoningEffortOptions, defaultReasoningEffort
Vercel AI Gateway   ``/v1/models``: reasoning_options (no default)
Ollama 0.34.3+      ``/api/show``: thinking.values, thinking.default
LM Studio           ``/api/v1/models``: capabilities.reasoning.allowed_options, default
==================  ==========================================================

OpenAI's own API, Groq, Gemini, Kimi, Cerebras, Hugging Face, Fireworks and Together do
not document the levels in their lists. A gateway that copies any of the shapes above is
read without being named here.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache

from core.ide_state import atomic_write, state_home, state_lock

MAX_LEVELS, MAX_ROWS = 12, 4000
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,31}\Z")
#: Only to sort words that everybody uses. A level missing here is still offered, where the provider put it.
_RANK = {word: rank for rank, words in enumerate(
    (("none", "off", "false", "disabled"), ("minimal",), ("low",), ("medium",), ("high",), ("xhigh",), ("max",), ("ultra",)))
    for word in words}
_RANK.update({"on": 4, "true": 4, "enabled": 4})
OFF = frozenset({"none", "off", "false", "disabled"})
_SPANISH = {"none": "Sin pensar", "off": "Apagado", "false": "Apagado", "disabled": "Apagado",
            "on": "Encendido", "true": "Encendido", "enabled": "Encendido",
            "minimal": "Mínimo", "low": "Bajo", "medium": "Medio", "high": "Alto",
            "xhigh": "Muy alto", "max": "Máximo", "ultra": "Ultra"}


@dataclass(frozen=True)
class Level:
    id: str          # what is sent
    note: str = ""   # the provider's own description, if it wrote one

    @property
    def label(self) -> str:
        return level_label(self.id)


@dataclass(frozen=True)
class Efforts:
    """``levels``: offered. ``none``: the provider says there is no choice.
    ``silent``: it was asked and does not say. ``unknown``: not asked yet."""

    state: str = "unknown"
    levels: tuple[Level, ...] = ()
    default: str = ""
    checked_at: str = ""

    def ids(self) -> tuple[str, ...]:
        return tuple(level.id for level in self.levels)

    def index(self, level: str) -> int:
        return self.ids().index(level) if level in self.ids() else -1


def level_label(level: str) -> str:
    """Spanish for the common words; anything else keeps the provider's word."""
    return _SPANISH.get(level.lower()) or level[:1].upper() + level[1:]


def valid_level(value) -> bool:
    return isinstance(value, str) and bool(_ID.match(value))


def _token(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return value if valid_level(value) else ""


def _made(values, default="", *, notes=None, order="") -> dict:
    ids = list(dict.fromkeys(token for token in (_token(value) for value in values) if token))[:MAX_LEVELS]
    if order == "descending":
        ids.reverse()
    known = [level for level in ids if level.lower() in _RANK]
    if len(known) == len(ids) or order == "none":
        # A stable sort. With no order from the provider, unknown words go last.
        ids.sort(key=lambda level: _RANK.get(level.lower(), len(_RANK)))
    default = _token(default)
    if len(ids) < 2:
        ids = []  # A single option is not a choice.
    row = {"levels": [{"id": level, **({"note": notes[level]} if notes and notes.get(level) else {})} for level in ids]}
    if default in ids:
        row["default"] = default
    return row


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _list(value) -> list | None:
    return value if isinstance(value, list) else None


def efforts_of(item: dict) -> dict | None:
    """The levels in one entry of a model list. ``None``: it does not talk about them.

    An empty ``levels`` is an answer too: the provider says that there is no choice.
    """
    # Codex CLI
    options = _list(item.get("supportedReasoningEfforts"))
    if options is not None:
        rows = [_dict(option) for option in options]
        notes = {row["reasoningEffort"]: row["description"].strip()[:160] for row in rows
                 if isinstance(row.get("reasoningEffort"), str) and isinstance(row.get("description"), str)}
        return _made([row.get("reasoningEffort") for row in rows], item.get("defaultReasoningEffort"), notes=notes)
    # Claude Code CLI
    if _list(item.get("supportedEffortLevels")) is not None:
        return _made(item["supportedEffortLevels"])
    if item.get("supportsEffort") is False:
        return _made([])
    capabilities = _dict(item.get("capabilities"))
    # Anthropic API: an object whose keys come in no particular order
    effort = capabilities.get("effort")
    if isinstance(effort, dict) and "supported" in effort:
        if effort["supported"] is not True:
            return _made([])
        return _made([name for name, value in effort.items() if _dict(value).get("supported") is True], order="none")
    # xAI
    if _list(capabilities.get("reasoning_effort")) is not None:
        return _made(capabilities["reasoning_effort"], capabilities.get("default_reasoning_effort"))
    # LM Studio
    reasoning = _dict(capabilities.get("reasoning"))
    if _list(reasoning.get("allowed_options")) is not None:
        return _made(reasoning["allowed_options"], reasoning.get("default"))
    # Mistral: null means unknown or not applicable
    if _list(item.get("reasoning_efforts")) is not None:
        return _made(item["reasoning_efforts"])
    # DeepSeek
    effort = _dict(item.get("effort"))
    if _list(effort.get("supported_levels")) is not None:
        return _made(effort["supported_levels"], effort.get("default_level"))
    # OpenRouter: highest first. Null accepts "all gateway values" without naming them, so nothing is offered.
    reasoning = _dict(item.get("reasoning"))
    if reasoning:
        if "supported_efforts" not in reasoning:
            return _made([])
        levels = _list(reasoning["supported_efforts"])
        if levels is None:
            return None
        if reasoning.get("mandatory") is True:
            levels = [level for level in levels if level not in OFF]
        return _made(levels, reasoning.get("default_effort"), order="descending")
    # Venice
    spec = _dict(_dict(item.get("model_spec")).get("capabilities"))
    if _list(spec.get("reasoningEffortOptions")) is not None:
        return _made(spec["reasoningEffortOptions"], spec.get("defaultReasoningEffort"))
    if spec.get("supportsReasoningEffort") is False:
        return _made([])
    # Vercel AI Gateway
    options = _list(item.get("reasoning_options"))
    if options is not None:
        return _made(next((option["values"] for option in map(_dict, options)
                           if option.get("type") == "effort" and _list(option.get("values")) is not None), []))
    # Ollama /api/show
    thinking = _dict(item.get("thinking"))
    if _list(thinking.get("values")) is not None:
        return _made(thinking["values"], thinking.get("default"))
    return None


# -- what was read, on disk -------------------------------------------------

def _path():
    return state_home() / "model_efforts.json"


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


def _write(provider: str, change) -> None:
    path = _path()
    with state_lock(path.with_suffix(".lock")):
        data = json.loads(json.dumps(_load()))
        saved = _dict(data.get(provider))
        data[provider] = change({"checked_at": saved.get("checked_at", ""), "models": _dict(saved.get("models"))})
        atomic_write(path, json.dumps(data, ensure_ascii=False) + "\n")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def names_of(item: dict) -> list[str]:
    """Every name under which the IDE may hold the model (an alias and what it points to)."""
    keys = ("value", "resolvedModel") if "value" in item else ("model",) if "supportedReasoningEfforts" in item else ("id", "key", "name")
    names = [item[key].removeprefix("models/") for key in keys if isinstance(item.get(key), str) and item[key]]
    return names if keys[0] == "value" else names[:1]


def remember(provider: str, items) -> None:
    """Replace what this connection said with its newest list. A list without levels is an answer."""
    rows = {}
    for item in (items if isinstance(items, list) else [])[:MAX_ROWS]:
        if isinstance(item, dict) and (row := efforts_of(item)) is not None:
            rows.update({name: row for name in names_of(item)})
    _write(provider, lambda _saved: {"checked_at": _now(), "models": rows})


def remember_one(provider: str, model: str, item: dict) -> None:
    """The answer about a single model, for those that are asked one by one (Ollama)."""
    row = {**(efforts_of(item) or {"silent": True}), "checked_at": _now()}
    _write(provider, lambda saved: {**saved, "models": {**saved["models"], model: row}})


def lookup(provider: str, model: str) -> Efforts:
    saved = _dict(_load().get(provider))
    row = _dict(_dict(saved.get("models")).get(model))
    checked = row.get("checked_at") or saved.get("checked_at") or ""
    if row and not row.get("silent"):
        levels = tuple(Level(level["id"], level.get("note", "")) for level in map(_dict, _list(row.get("levels")) or [])
                       if valid_level(level.get("id")))
        default = row.get("default", "")
        return Efforts("levels" if levels else "none", levels, default if any(default == level.id for level in levels) else "", checked)
    return Efforts("silent" if checked else "unknown", checked_at=checked)


def to_send(provider: str, model: str, chosen: str | None) -> str:
    """What travels with the request: the choice, unless the provider no longer offers it."""
    if not chosen:
        return ""
    known = lookup(provider, model)
    if known.state == "none" or (known.state == "levels" and chosen not in known.ids()):
        return ""
    return chosen  # Offered, or written by hand for a provider that does not publish its levels.


__all__ = ["Efforts", "Level", "OFF", "efforts_of", "level_label", "lookup", "remember", "remember_one",
           "to_send", "valid_level"]
