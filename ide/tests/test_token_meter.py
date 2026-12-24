"""The wave counter: live figures, the provider's own numbers, and silence at rest."""
from __future__ import annotations

import pytest
from PySide6.QtWidgets import QApplication

import ui.token_meter as token_meter
from ui.motion import motion
from ui.token_meter import TokenMeter


@pytest.fixture
def meter(qapp, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(token_meter.time, "monotonic", lambda: clock[0])
    meter = TokenMeter()
    meter.clock = clock
    meter.resize(640, meter.HEIGHT)
    meter.show()
    yield meter
    meter.reset()
    meter.deleteLater()


def test_live_speed_then_the_reported_one(meter):
    meter.begin_turn()
    for _ in range(8):
        meter.clock[0] += 0.25
        meter.feed(200)  # 50 tokens each quarter of a second
    rate, estimated = meter.speed()
    assert estimated and 150 <= rate <= 220
    meter.answered({"provider": "SPUR", "model": "spur-glm-5-3", "seconds": 2.0,
                    "usage": {"prompt_tokens": 1000, "completion_tokens": 360}})
    meter.end_turn()
    assert meter.speed() == (180.0, False)
    assert meter.book.conversation.total == 1360


def test_nothing_ticks_at_rest(meter):
    assert meter not in motion()._clients
    meter.begin_turn()
    meter.feed(400)
    meter.end_turn()
    for _ in range(100):
        meter.advance(0.05)
    assert meter._energy == 0 and not meter._slow.isActive() and meter not in motion()._clients
    before = meter._still
    meter.advance(0.05)
    assert meter._still is before  # the last wave stays drawn


def test_the_wave_shows_what_arrived(meter):
    meter.begin_turn()
    assert max(meter._heights(), default=0) == 0
    meter.feed(800)
    heights = meter._heights()
    assert heights[-1] > 0.5 and heights[0] == 0
    assert not meter.grab().toImage().isNull()


def test_waiting_says_why(meter):
    meter.begin_turn()
    meter.pause("Adaption llegó a su límite de uso; reintento 1 de 4 en 60 s")
    assert "límite" in meter._note
    meter.feed(40)
    assert meter._note == ""  # it answers again


def test_unknown_window_is_said_not_guessed(meter):
    meter.set_context(1200, None, estimated=False)
    assert meter.percent() is None and "no publica su ventana" in meter.breakdown_text()


def test_details_open_with_the_share_of_each_model(meter):
    from ui.token_meter import UsageDialog
    meter.answered({"provider": "SPUR", "model": "a", "usage": {"prompt_tokens": 900, "completion_tokens": 100}})
    meter.answered({"provider": "Adaption", "model": "b", "usage": {"prompt_tokens": 90, "completion_tokens": 10}})
    dialog = UsageDialog(meter)
    assert not dialog.grab().toImage().isNull()
    assert QApplication.instance() is not None
    dialog.deleteLater()
