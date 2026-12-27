"""Malbolgato se ondula con los picos de la PC, y la onda azul del contador sigue ahí."""
import os, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core.system_pulse import SystemPulse, spike
from tests.test_token_meter import meter, qapp  # noqa: F401
from tests.test_ui_motion import clock, start_turn, window  # noqa: F401
from ui.cat import malbolgato_frame, malbolgato_pose


def test_only_a_jump_or_a_limit_counts():
    assert spike(20, 80, 80) == (0.0, "")           # full, but as always
    strength, label = spike(20, 86, 79)
    assert strength == 1.0 and label == "RAM 86%"
    assert spike(97, 50, 50) == (1.0, "CPU 97%")
    assert spike(10, 99, 99)[0] == 1.0               # almost no memory left is a warning by itself
    readings = iter([(5, 60), (5, 60), (5, 68)] + [(5, 68)] * 60)
    pulse = SystemPulse(lambda: next(readings))
    seen = [pulse.read()[0] for _ in range(63)]
    assert seen[1] == 0 and seen[2] > 0.9 and seen[-1] == 0  # a new normal stops being news


def test_the_cat_waves_with_a_peak_and_rests_after(window, clock, qtbot):  # noqa: F811
    life = window.chat.life
    life._pulse_timer.stop()
    life.pulse = SystemPulse(lambda: next(readings))
    readings = iter([(5, 40), (99, 40), (5, 40)])
    life._feel()
    assert life._strain == 0
    life._feel()
    qtbot.waitUntil(lambda: life.wobble > 0.6, timeout=3000)
    assert life.strain_label == "CPU 99%"
    life._feel()
    qtbot.waitUntil(lambda: life.wobble < 0.05, timeout=8000)


def test_the_sleeping_cat_does_not_wake_up_by_itself():
    drawings = [malbolgato_pose("sleep", 1, 0, since, 0) for since in (0, 0.5, 1.5, 30, 300)]
    assert drawings[0] == (5, 0) and set(drawings[2:]) == {(5, 4)}


def test_the_paws_follow_the_ground():
    assert malbolgato_pose("walk", 1, 0, 0, 10) == malbolgato_pose("walk", 1, 99, 99, 10)
    assert malbolgato_pose("walk", 1, 0, 0, 10) != malbolgato_pose("walk", 1, 0, 0, 20)


def test_the_black_cat_has_an_edge_that_can_be_seen(qapp):  # noqa: F811
    image = malbolgato_frame(0, 0, 50)
    middle = [image.pixelColor(x, 25) for x in range(image.width())]
    first = next(color for color in middle if color.alpha() > 60)
    assert first.lightness() > 60


def test_the_blue_wave_is_back_between_the_figures(meter):  # noqa: F811
    meter.resize(760, meter.HEIGHT)
    def blue():
        image, (left, right) = meter.grab().toImage(), meter.flat_zones()
        return sum(image.pixelColor(x, y).blue() - image.pixelColor(x, y).red() > 25
                   for x in range(int(left) + 5, int(right) - 5, 3) for y in range(10, meter.HEIGHT - 6, 3))
    meter.grab()
    assert blue() == 0
    meter.begin_turn()
    for _ in range(12):
        meter.feed(400)
        meter.clock[0] += 0.25
    assert blue() > 40
    meter.end_turn()
    assert any(meter._still)  # the last trace stays at rest
