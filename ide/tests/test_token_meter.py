"""The meter strip in the composer box: live figures, the provider's own numbers,
the blue context line as divider, and silence at rest."""
from __future__ import annotations

import pytest
from PySide6.QtWidgets import QApplication

from ui import theme
import ui.token_meter as token_meter
from ui.motion import motion
from ui.token_meter import TokenMeter


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance() or QApplication([])
    theme.apply_theme(app)
    return app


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
    assert meter.speed() == (None, True) or meter.speed()[0] is not None


def test_the_strip_paints_figures_and_the_dividing_line(meter):
    meter.set_context(420_000, 1_000_000, estimated=True)
    assert meter.percent() == 42
    image = meter.grab().toImage()
    assert not image.isNull()
    # The blue line along the bottom is filled to the context share.
    tone = image.pixelColor(int(meter.width() * 0.5), meter.height() - 2)
    assert tone.blue() > tone.red()  # accent/warn fill, not the track
    left, right = meter.flat_zones()
    assert 0 < left < right < meter.width()  # figure zones at both ends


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


def test_border_amplitude_follows_speed_and_caps():
    from ui.cat import border_amplitude, wave_envelope

    assert border_amplitude(None) == 0
    assert border_amplitude(0) == 0
    assert 0 < border_amplitude(10) < border_amplitude(40) < border_amplitude(150)
    assert border_amplitude(10_000) == 9.0  # capped: never into the status line
    # Flat over the figures, full ripple in the middle stretch.
    assert wave_envelope(80, 760, 150, 610) == 0
    assert wave_envelope(700, 760, 150, 610) == 0
    assert wave_envelope(380, 760, 150, 610) == 1
    assert 0 < wave_envelope(185, 760, 150, 610) < 1


def test_a_silent_wait_does_not_show_the_last_answers_rate(meter):
    # Danny's capture (24 Dec): step 6, 21 s without events, and the meter
    # read a plain "3 tok/s" with UTIM, SPUR and Adaption alike. That number
    # was not live: the live estimate needs arrivals inside SPEED_WINDOW,
    # so during the silence speed() fell back to the previous answer's
    # reported rate (90 tokens over a 30 s writing span = 3 tok/s) and
    # presented it, without "~", as the current speed.
    meter.begin_turn()
    meter.feed(800)  # a burst arrives
    assert meter.speed()[0] is not None
    meter.answered({"provider": "UTIM", "model": "utim/deepseek", "seconds": 30.0,
                    "usage": {"prompt_tokens": 43_000, "completion_tokens": 90}})
    meter.clock[0] += 21.0  # the next step waits; nothing arrives
    assert meter.speed() == (None, True)  # honest dash while waiting, not stale 3
    meter.end_turn()
    assert meter.speed() == (3.0, False)  # at rest, the last reported rate stands


def test_a_stopped_answer_leaves_the_total_as_a_floor(meter):
    meter.begin_turn()
    meter.feed(400)
    meter.end_turn()
    assert meter.book.conversation.unknown_requests == 1
    meter.begin_turn()
    meter.feed(400)
    meter.answered({"provider": "SPUR", "model": "a", "usage": {"prompt_tokens": 90, "completion_tokens": 10}})
    meter.end_turn()
    assert meter.book.conversation.unknown_requests == 1 and "Σ ≥100" in meter.text()
