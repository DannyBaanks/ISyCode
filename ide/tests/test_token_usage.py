"""Token counter: normalization, TUI parity, honesty without usage."""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication

from core.token_usage import (
    UsageBook,
    context_limit,
    estimate_tokens,
    estimated_cost_usd,
    normalize_usage,
)
from ui.token_meter import TokenMeter


@pytest.fixture(scope="session")
def qapp():
    return QApplication.instance() or QApplication([])


def _tui_ledger():
    path = Path(__file__).resolve().parents[2] / "src" / "isycode" / "usage.py"
    spec = importlib.util.spec_from_file_location("tui_usage", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.UsageLedger()


CASES = [
    {"prompt_tokens": 100, "completion_tokens": 40},
    {"input_tokens": 100, "output_tokens": 40,
     "cache_read_input_tokens": 30, "cache_creation_input_tokens": 10},
    {"prompt_tokens": 100, "completion_tokens": 40,
     "prompt_tokens_details": {"cached_tokens": 25},
     "completion_tokens_details": {"reasoning_tokens": 15}},
    None,
    {},
    {"prompt_tokens": "cien", "completion_tokens": 40},
]


def test_parity_with_tui_ledger():
    ledger = _tui_ledger()
    book = UsageBook()
    for raw in CASES:
        ledger.record(raw)
        book.record("prov", "modelo", raw)
    conv = book.conversation
    assert conv.requests == ledger.requests
    assert conv.unknown_requests == ledger.unknown_requests
    assert conv.input_tokens == ledger.input_tokens
    assert conv.output_tokens == ledger.output_tokens


def test_normalize_google_and_reasoning():
    usage = normalize_usage({"promptTokenCount": 200, "candidatesTokenCount": 50,
                             "thoughtsTokenCount": 20, "cachedContentTokenCount": 80})
    assert (usage.input_tokens, usage.output_tokens) == (200, 70)
    assert usage.reasoning_tokens == 20 and usage.cache_read_tokens == 80
    assert normalize_usage({"error": "boom"}) is None
    partial = normalize_usage({"input_tokens": -1, "output_tokens": 5})
    assert partial.output_tokens == 5 and not partial.complete


def test_estimate_parity_and_book_turns():
    assert estimate_tokens("x" * 100) == 25  # (100 + 3) // 4, TUI formula
    book = UsageBook()
    book.record("a", "m1", {"prompt_tokens": 10, "completion_tokens": 5})
    book.begin_turn()
    book.record("b", "m2", None)
    assert book.conversation.total == 15
    assert book.conversation.unknown_requests == 1
    assert book.turn.unknown_requests == 1
    assert set(book.by_model) == {("a", "m1"), ("b", "m2")}


def test_catalog_context_and_cost_only_when_known():
    # Snapshot row exists for this exact id; unknown model stays unknown.
    assert context_limit("anthropic", "claude-fable-5") == 1_000_000
    assert context_limit("nadie", "modelo-que-no-existe") is None
    book = UsageBook()
    book.record("anthropic", "claude-fable-5",
                {"input_tokens": 1_000_000, "output_tokens": 100_000})
    bucket = book.by_model[("anthropic", "claude-fable-5")]
    assert estimated_cost_usd("anthropic", "claude-fable-5", bucket) == pytest.approx(15.0)
    assert estimated_cost_usd("nadie", "modelo-que-no-existe", bucket) is None


def test_meter_honest_states(qapp):
    meter = TokenMeter()
    meter.set_context(500, 200_000, estimated=True)
    assert "~500" in meter.text() and "0%" in meter.text()
    meter.book.record("prov", "modelo", None)  # no usage reported
    meter.refresh()
    assert "≥" in meter.text()
    assert "cota inferior" in meter.breakdown_text()
    meter.book.record("prov", "modelo", {"prompt_tokens": 1000, "completion_tokens": 500})
    meter.set_context(1000, 200_000, estimated=False)
    meter.set_live_rate(42.0, estimated=False)
    text = meter.text()
    assert "ctx 1k/200k" in text and "Σ ≥2k" in text.replace(" ", " ") or "Σ" in text
    assert "42 tok/s" in text
    assert "costo desconocido" in meter.breakdown_text()
