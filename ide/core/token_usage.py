"""Token accounting for the IDE, with the TUI's honesty rules.

Parity with src/isycode/usage.py (UsageLedger) and context_meter.py:
- Provider-reported counters are exact; missing/malformed usage makes the
  totals a lower bound (unknown_requests), never silently zero.
- Anthropic cache reads/writes are added to input (reported separately);
  OpenAI cached_tokens are already inside prompt_tokens.
- Local estimates are (chars + 3) // 4 and always marked with ~.
- Cost is estimated only when the vendored models.dev snapshot carries a
  price for that exact model; otherwise it stays unknown, never invented.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

MAX_COUNTER = 10**12


def _valid(value) -> bool:
    return type(value) is int and 0 <= value <= MAX_COUNTER


def estimate_tokens(text: str) -> int:
    """Same local estimate as the TUI context meter: (chars + 3) // 4."""
    return (len(text or "") + 3) // 4


@dataclass(frozen=True)
class NormalizedUsage:
    input_tokens: int
    output_tokens: int
    reasoning_tokens: int = 0
    cache_read_tokens: int = 0
    cache_creation_tokens: int = 0
    complete: bool = True  # False: some counter malformed, totals are a floor

    @property
    def total(self) -> int:
        return self.input_tokens + self.output_tokens


def normalize_usage(raw) -> NormalizedUsage | None:
    """One provider response's usage, or None when not honestly reported."""
    if not isinstance(raw, dict) or not raw:
        return None
    # Google: usageMetadata
    if "promptTokenCount" in raw or "candidatesTokenCount" in raw:
        prompt = raw.get("promptTokenCount")
        candidates = raw.get("candidatesTokenCount")
        thoughts = raw.get("thoughtsTokenCount", 0)
        cached = raw.get("cachedContentTokenCount", 0)
        ok = all(_valid(v) for v in (prompt, candidates, thoughts, cached))
        prompt = prompt if _valid(prompt) else 0
        candidates = candidates if _valid(candidates) else 0
        thoughts = thoughts if _valid(thoughts) else 0
        cached = cached if _valid(cached) else 0
        return NormalizedUsage(prompt, candidates + thoughts,
                               reasoning_tokens=thoughts, cache_read_tokens=cached,
                               complete=ok)
    # Anthropic: input/output + separate cache counters
    if "input_tokens" in raw or "output_tokens" in raw:
        inp, out = raw.get("input_tokens"), raw.get("output_tokens")
        cache_read = raw.get("cache_read_input_tokens", 0)
        cache_creation = raw.get("cache_creation_input_tokens", 0)
        ok = all(_valid(v) for v in (inp, out, cache_read, cache_creation))
        inp = inp if _valid(inp) else 0
        out = out if _valid(out) else 0
        cache_read = cache_read if _valid(cache_read) else 0
        cache_creation = cache_creation if _valid(cache_creation) else 0
        return NormalizedUsage(inp + cache_read + cache_creation, out,
                               cache_read_tokens=cache_read,
                               cache_creation_tokens=cache_creation, complete=ok)
    # OpenAI-compatible / Ollama: prompt/completion (+ details)
    if "prompt_tokens" in raw or "completion_tokens" in raw:
        prompt, completion = raw.get("prompt_tokens"), raw.get("completion_tokens")
        ok = _valid(prompt) and _valid(completion)
        prompt = prompt if _valid(prompt) else 0
        completion = completion if _valid(completion) else 0
        reasoning = 0
        cached = 0
        details = raw.get("completion_tokens_details")
        if isinstance(details, dict) and _valid(details.get("reasoning_tokens")):
            reasoning = details["reasoning_tokens"]
        prompt_details = raw.get("prompt_tokens_details")
        if isinstance(prompt_details, dict) and _valid(prompt_details.get("cached_tokens")):
            cached = prompt_details["cached_tokens"]
        return NormalizedUsage(prompt, completion, reasoning_tokens=reasoning,
                               cache_read_tokens=cached, complete=ok)
    return None


@dataclass
class UsageBucket:
    requests: int = 0
    unknown_requests: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    cache_read_tokens: int = 0
    cache_creation_tokens: int = 0
    last_input_tokens: int | None = None

    @property
    def total(self) -> int:
        return self.input_tokens + self.output_tokens

    def record(self, usage: NormalizedUsage | None) -> None:
        self.requests += 1
        if usage is None:
            self.unknown_requests += 1
            return
        if not usage.complete:
            self.unknown_requests += 1
        self.input_tokens += usage.input_tokens
        self.output_tokens += usage.output_tokens
        self.reasoning_tokens += usage.reasoning_tokens
        self.cache_read_tokens += usage.cache_read_tokens
        self.cache_creation_tokens += usage.cache_creation_tokens
        self.last_input_tokens = usage.input_tokens


@dataclass
class UsageBook:
    """Conversation totals, current-turn totals and per-model breakdown."""

    conversation: UsageBucket = field(default_factory=UsageBucket)
    turn: UsageBucket = field(default_factory=UsageBucket)
    by_model: dict[tuple[str, str], UsageBucket] = field(default_factory=dict)

    def begin_turn(self) -> None:
        self.turn = UsageBucket()

    def record(self, provider: str, model: str, raw) -> NormalizedUsage | None:
        usage = normalize_usage(raw)
        self.conversation.record(usage)
        self.turn.record(usage)
        self.by_model.setdefault((provider, model), UsageBucket()).record(usage)
        return usage

    def missing(self) -> None:
        """An answer from before the counter existed: the total is only a floor."""
        self.conversation.unknown_requests += 1

    def reset(self) -> None:
        self.conversation = UsageBucket()
        self.turn = UsageBucket()
        self.by_model = {}


# --- vendored models.dev snapshot: context window + prices -----------------

def _catalog_candidates() -> list[Path]:
    here = Path(__file__).resolve()
    return [
        here.parents[2] / "src" / "isycode" / "assets" / "modelsdev-catalog.json",
        here.parent / "assets" / "modelsdev-catalog.json",
        Path.home() / ".local" / "share" / "isycode" / "modelsdev-catalog.json",
    ]


@lru_cache(maxsize=1)
def _catalog() -> dict:
    for path in _catalog_candidates():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and isinstance(data.get("providers"), dict):
            return data["providers"]
    return {}


def catalog_entry(provider: str, model: str) -> dict | None:
    """Exact provider+model row; a unique model-id match as fallback."""
    providers = _catalog()
    wanted = (model or "").casefold()
    if not wanted:
        return None
    for row in providers.get(provider, []):
        if isinstance(row, dict) and str(row.get("id", "")).casefold() == wanted:
            return row
    matches = [row for rows in providers.values() for row in rows
               if isinstance(row, dict) and str(row.get("id", "")).casefold() == wanted]
    return matches[0] if len(matches) == 1 else None


def _profile(provider: str, model: str, field: str):
    """The value the user wrote (or approved) in the Modelo tab, if any."""
    from core.model_profiles import ModelProfileStore
    return ModelProfileStore().value(provider, model, field)


def context_limit(provider: str, model: str) -> int | None:
    """The model's window: what the user set, what its provider lists, or the snapshot."""
    from core.model_facts import lookup
    if not model:
        return None
    entry = catalog_entry(provider, model) or {}
    for context in (_profile(provider, model, "context_window"), lookup(provider, model).get("context"), entry.get("context")):
        if type(context) is int and 0 < context <= 10**9:
            return context
    return None


def prices(provider: str, model: str) -> tuple[float, float, float | None, str] | None:
    """(input, output, cached input or None, source) in USD per million tokens."""
    from core.model_facts import lookup
    facts, entry = lookup(provider, model), catalog_entry(provider, model) or {}
    for cost_in, cost_out, cached, source in (
            (_profile(provider, model, "price_input"), _profile(provider, model, "price_output"), None, "tu ficha"),
            (facts.get("price_in"), facts.get("price_out"), facts.get("price_cache"), "lista del proveedor"),
            (entry.get("cost_in"), entry.get("cost_out"), None, "models.dev")):
        if all(isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0 for v in (cost_in, cost_out)):
            return float(cost_in), float(cost_out), cached, source
    return None


def estimated_cost_usd(provider: str, model: str, bucket: UsageBucket) -> float | None:
    """USD estimate from known prices ($/1M), or None when unknown.

    Without a price for cached input it is charged in full, so the figure is a ceiling."""
    known = prices(provider, model)
    if known is None:
        return None
    cost_in, cost_out, cached, _source = known
    fresh = bucket.input_tokens
    total = bucket.output_tokens * cost_out
    if cached is not None:
        read = min(bucket.cache_read_tokens, fresh)
        fresh -= read
        total += read * cached
    return (total + fresh * cost_in) / 1_000_000


def compact_tokens(tokens: int) -> str:
    if tokens >= 1_000_000:
        return f"{tokens / 1_000_000:.1f}".rstrip("0").rstrip(".") + "M"
    return f"{tokens / 1000:.0f}k" if tokens >= 1000 else str(tokens)
