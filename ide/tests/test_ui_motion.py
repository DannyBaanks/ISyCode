"""The animations: when they run, when they must not, and what they say."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QRect
from PySide6.QtGui import QImageReader
from PySide6.QtWidgets import QWidget

from core.ui_preferences import UiPreferences
from ui.app import AppController
from ui.cat import pose_for
from ui.constellation import Constellation, parse_results
from ui.effects import BeamWipe, LandingLines, changed_lines
from ui.main_window import MainWindow
from ui.motion import Motion, motion, season
from ui.scenery import ASSETS, STYLES

DIFF = "--- a/api/app.py\n+++ b/api/app.py\n@@ -1 +1,2 @@\n-x = 1\n+x = 2\n+y = 3\n"


@pytest.fixture
def clock(qtbot):
    """The shared clock, moving, without needing the focus of a real desktop."""
    shared = motion()
    before = shared.level, shared.needs_focus
    shared.needs_focus = False
    shared.set_level("full")
    yield shared
    shared.set_level(before[0])
    shared.needs_focus = before[1]


@pytest.fixture
def window(qtbot, tmp_path, clock):
    UiPreferences().save(animations="full")
    project = tmp_path / "tienda"
    for folder in ("api", "web", "node_modules", ".git"):
        (project / folder).mkdir(parents=True)
    (project / "api" / "app.py").write_text("x = 1\n")
    win = MainWindow(AppController(project))
    qtbot.addWidget(win)
    win.chat.life._pulse_timer.stop()  # a real peak of the machine that runs the tests would move the cat
    win.resize(1366, 768)
    win.show()
    qtbot.waitExposed(win)
    return win


def start_turn(window):
    window._worker = SimpleNamespace(
        _cancelled=False, isRunning=lambda: False, isFinished=lambda: True, cancel=lambda: None,
        resolve_approval=lambda *a: True)
    window.chat.live = True
    window.chat.set_status_working()
    window.chat.add_user_message("hola")


def settle(window, clock, qtbot):
    qtbot.waitUntil(lambda: window.chat.life not in clock._clients and window.chat.bay not in clock._clients,
                    timeout=12_000)


# --- the clock ---------------------------------------------------------------

def test_clock_is_off_while_nothing_moves(window, clock, qtbot):
    window.chat.add_user_message("hola")  # the cover is no longer on screen
    qtbot.waitUntil(lambda: not clock.running(), timeout=3000)
    start_turn(window)
    assert clock.running()
    window._on_session_done("")
    settle(window, clock, qtbot)
    assert not clock.running()
    assert window.chat.life.pose == "sleep"


def test_clock_stops_with_the_window_hidden_and_comes_back(window, clock, qtbot):
    qtbot.waitUntil(clock.running, timeout=3000)
    window.hide()
    qtbot.waitUntil(lambda: not clock.running(), timeout=3000)
    window.show()
    qtbot.waitUntil(clock.running, timeout=3000)


def test_clock_needs_the_focus_in_a_real_session(window, clock, monkeypatch, qtbot):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QGuiApplication
    monkeypatch.setattr(QGuiApplication, "applicationState", lambda: Qt.ApplicationState.ApplicationInactive)
    clock.needs_focus = True
    clock.wake()
    assert not clock.running()


def test_cover_rests_when_nobody_is_near_and_wakes_with_the_keyboard(window, clock, qtbot):
    cover = window.chat.empty_state.cover
    cover.awake = 0.01
    qtbot.waitUntil(lambda: cover not in clock._clients, timeout=3000)
    window.chat.input.setPlainText("a")
    assert cover in clock._clients


def test_slow_machine_gets_fewer_frames_and_recovers(clock):
    fresh = Motion()
    fresh._timer.setInterval(33)
    now = 100.0
    fresh._last = now
    for _ in range(60):
        now += 0.15
        fresh._pace(now)
    assert fresh.slowdown > 1
    for _ in range(2000):
        now += 0.033
        fresh._pace(now)
    assert fresh.slowdown == 1


# --- levels ------------------------------------------------------------------

def test_off_removes_every_drawing_and_still_keeps_them_quiet(window, clock, qtbot):
    chat = window.chat
    clock.set_level("off")
    assert not chat.empty_state.cover.isVisible() and not chat.life.isVisible()
    start_turn(window)
    assert not chat.bay_slot.isVisible() and not clock.running()
    clock.set_level("still")
    assert chat.bay_slot.isVisible() and chat.life.isVisible()
    window._on_approval_requested("a", "edit", {"path": "api/app.py", "approval_kind": "files"}, DIFF)
    assert chat.life.pose == "ask" and chat.bay.target == "api"
    chat.bay.light_up("api/app.py")
    assert chat.bay.lit == {"api": 1.0}
    assert not clock.running()


def test_level_is_saved_from_settings_and_rejects_unknown_values(window, clock):
    panel = window.settings_panel
    panel.animations.setCurrentIndex(panel.animations.findData("off"))
    panel.save()
    assert UiPreferences().load()["animations"] == "off"
    assert clock.level == "off"
    with pytest.raises(ValueError):
        UiPreferences().save(animations="disco")


def test_system_preference_for_less_motion_is_the_default(clock, monkeypatch):
    monkeypatch.setattr("ui.motion.system_prefers_stillness", lambda: True)
    clock.set_level("auto")
    assert clock.level == "still"
    assert UiPreferences().load()["animations"] == "auto"


# --- what they say ------------------------------------------------------------

def test_bay_shows_project_folders_and_lights_only_applied_changes(window, clock, qtbot):
    bay = window.chat.bay
    assert bay.folders == ["api", "web"]
    start_turn(window)
    window._on_tool_call({"tool": "read", "arguments": {"path": "api/app.py"}, "id": "1"})
    assert bay.target == "api" and not bay.lit
    window._on_tool_result({"tool": "read", "arguments": {"path": "api/app.py"}, "id": "1", "success": True})
    window._on_tool_call({"tool": "edit", "arguments": {"path": "api/app.py"}, "id": "2"})
    window._on_tool_result({"tool": "edit", "arguments": {"path": "api/app.py"}, "id": "2", "success": False})
    assert not bay.lit
    window._on_tool_call({"tool": "edit", "arguments": {"path": "api/app.py"}, "id": "3"})
    window._on_tool_result({"tool": "edit", "arguments": {"path": "api/app.py"}, "id": "3", "success": True})
    assert set(bay.lit) == {"api"}
    window._new_session()
    assert not bay.lit


def test_paths_outside_the_project_belong_to_the_root_house(window):
    bay = window.chat.bay
    assert bay.folder_of("/etc/passwd") == bay.folder_of("README.md") == bay.folder_of("../x/y") == ""
    assert bay.folder_of(str(window.controller.working_dir / "web" / "a.html")) == "web"


def test_quick_tools_wait_their_turn_under_the_beam(window, clock, qtbot):
    bay = window.chat.bay
    start_turn(window)
    for path in ("api/app.py", "web/index.html"):
        bay.show_state("reading", path)
    assert bay.target == "api" and bay.pending == [("reading", "web")]
    qtbot.waitUntil(lambda: bay.target == "web", timeout=4000)


def test_busy_folders_stay_in_a_crowded_bay(window):
    bay = window.chat.bay
    bay.folders = [f"m{i:02d}" for i in range(60)]
    bay.lit = {"m55": 1.0}
    shown = bay.visible_folders()
    assert "m55" in shown and "" in shown and len(shown) < 20


def test_replaying_a_saved_conversation_does_not_animate(window, clock, qtbot):
    window.chat.add_user_message("hola")
    window.chat.start_assistant_stream()
    window.chat.append_chunk("texto " * 80)
    window.chat.end_assistant_stream()
    assert window.chat.life.pose == "sleep" and window.chat.life.energy == 0


def test_tide_only_rises_with_text_from_the_model(window, clock, qtbot):
    # The border follows the live tok/s of the counter, fed by what really arrives.
    life = window.chat.life
    start_turn(window)
    window.context_meter.begin_turn()
    qtbot.wait(200)
    assert life._amp == 0
    window.context_meter.feed(240)
    qtbot.waitUntil(lambda: life._amp > 0.3, timeout=3000)
    qtbot.waitUntil(lambda: life._amp == 0, timeout=8000)
    window.context_meter.end_turn()


def test_approved_lines_fly_only_after_the_change_is_applied(window, clock, qtbot):
    start_turn(window)
    args = {"path": "api/app.py", "approval_kind": "files"}
    window._on_approval_requested("a", "edit", args, DIFF)
    window.chat.active_approval_card()._choose(True)
    assert not window.findChildren(LandingLines)
    window._on_tool_call({"tool": "edit", "arguments": args, "id": "1"})
    window._on_tool_result({"tool": "edit", "arguments": args, "id": "1", "success": True})
    assert len(window.findChildren(LandingLines)) == 1 and not window.chat.bay.lit
    qtbot.waitUntil(lambda: "api" in window.chat.bay.lit, timeout=3000)
    qtbot.waitUntil(lambda: not window.findChildren(LandingLines), timeout=3000)


def test_a_real_turn_moves_the_scenery_from_start_to_rest(window, clock, qtbot, monkeypatch):
    """The real worker, agent, tools and approval; only the model's answers are written here."""
    from core.agent.providers.base import BaseProvider, CompletionResponse, ProviderConfig, ToolCall
    from core.agent.providers.registry import SecretBroker

    class Scripted(BaseProvider):
        answers = [
            CompletionResponse(content="Leo el archivo.", tool_calls=[ToolCall("1", "read", {"path": "api/app.py"})]),
            CompletionResponse(content="", tool_calls=[ToolCall("2", "write", {"path": "nuevo/hola.py", "content": "y = 3\n"})]),
            CompletionResponse(content="Listo.", tool_calls=[]),
        ]

        def __init__(self):
            super().__init__(ProviderConfig("prueba", "openai", "modelo", "http://127.0.0.1:9"), SecretBroker())

        async def complete(self, messages, tools=None):
            return self.answers.pop(0)

        async def stream(self, messages, tools=None):
            yield ""

        async def close(self):
            pass

    controller = window.controller
    controller.add_provider("prueba", "ollama", "modelo")
    monkeypatch.setattr(controller.provider_registry, "from_config", lambda config: Scripted())
    window._refresh_provider_models()
    window.provider_combo.setCurrentIndex(window.provider_combo.findData("prueba"))
    window._set_mode("coder")
    window._start_agent("crea el saludo")
    qtbot.waitUntil(lambda: window.chat.active_approval_card() is not None, timeout=15_000)
    assert window.chat.life.pose == "ask" and window.chat.bay.state == "approval"
    assert not window.chat.bay.lit
    window.chat.active_approval_card()._choose(True)
    qtbot.waitUntil(lambda: set(window.chat.bay.lit) == {"nuevo"}, timeout=15_000)
    assert (controller.working_dir / "nuevo" / "hola.py").read_text() == "y = 3\n"
    qtbot.waitUntil(lambda: not window.chat.live, timeout=15_000)
    qtbot.waitUntil(lambda: not window._agent_busy(), timeout=15_000)
    settle(window, clock, qtbot)
    assert window.chat.life.pose == "sleep"


def test_refused_lines_fall_and_light_nothing(window, clock, qtbot):
    start_turn(window)
    window._on_approval_requested("a", "edit", {"path": "api/app.py", "approval_kind": "files"}, DIFF)
    window.chat.active_approval_card()._choose(False)
    assert window.findChildren(LandingLines)[0].target is None
    qtbot.waitUntil(lambda: not window.findChildren(LandingLines), timeout=3000)
    assert not window.chat.bay.lit


def test_an_effect_cut_short_still_lands_and_closes(window, clock, qtbot):
    landed = []
    layer = LandingLines(window, DIFF, QRect(10, 10, 300, 90), window.rect().center(), on_land=lambda: landed.append(1))
    layer.begin()
    window.resize(1200, 760)
    qtbot.waitUntil(lambda: not window.findChildren(LandingLines), timeout=3000)
    assert landed == [1]


def test_project_change_sweeps_once_and_frees_its_picture(window, clock, qtbot, tmp_path):
    other = tmp_path / "juego"
    (other / "motor").mkdir(parents=True)
    window._switch_workspace(str(other))
    assert len(window.findChildren(BeamWipe)) == 1
    assert window.chat.bay.folders == ["motor"]
    qtbot.waitUntil(lambda: not window.findChildren(BeamWipe), timeout=4000)


def test_no_sweep_or_flight_without_movement(window, clock, tmp_path):
    clock.set_level("still")
    other = tmp_path / "juego"
    other.mkdir()
    window._switch_workspace(str(other))
    assert not window.findChildren(BeamWipe)


def test_bay_gives_its_room_back_in_a_short_window(window):
    window.chat.add_user_message("hola")
    assert window.chat.bay_slot.isVisible()
    window.resize(1100, 560)
    window.chat.resize(700, 420)
    assert not window.chat.bay_slot.isVisible()


@pytest.mark.parametrize(("phase", "tool", "pose"), [
    ("provider_wait", "", "think"), ("reasoning", "", "think"),
    ("tool", "read", "sniff"), ("tool", "project_tree", "sniff"),
    ("tool", "edit", "type"), ("tool", "run_command", "run"), ("text", "", "type"), ("approval", "edit", "ask"),
])
def test_cat_gesture_for_each_moment(phase, tool, pose):
    assert pose_for(phase, tool) == pose


# --- test results -------------------------------------------------------------

@pytest.mark.parametrize(("output", "expected"), [
    ("tests/test_a.py ..F.  [ 50%]\ntests/test_b.py s [100%]", {"ok": 3, "fail": 1, "skip": 1}),
    ("..F.s   [100%]\n", {"ok": 3, "fail": 1, "skip": 1}),
    ("tests/test_a.py::test_uno PASSED [ 50%]\ntests/test_a.py::test_dos[a b] FAILED [100%]", {"ok": 1, "fail": 1}),
    ("test_uno (test_a.Caso.test_uno) ... ok\ntest_dos (test_a.Caso.test_dos) ... FAIL\n", {"ok": 1, "fail": 1}),
    ("All tests passed!\nerror: algo\n", {}),
    ("", {}),
])
def test_results_are_read_from_known_outputs_only(output, expected):
    counts: dict[str, int] = {}
    for _group, _test, state in parse_results(output):
        counts[state] = counts.get(state, 0) + 1
    assert counts == expected


def test_large_suites_keep_every_failure(qtbot, clock):
    sky = Constellation()
    qtbot.addWidget(sky)
    sky.resize(900, sky.HEIGHT)
    assert sky.show_results("tests/test_a.py " + "." * 3000 + "FFF")
    assert len(sky.stars) <= 400 and sum(1 for s in sky.stars if s[2] == "fail") == 3
    assert (sky.total, sky.failed) == (3003, 3)
    assert not sky.show_results("sin pruebas") and not sky.isVisible()


# --- pictures -----------------------------------------------------------------

def test_every_picture_is_bundled_and_readable(qtbot):
    names = [f"bahia-{s}{part}" for s in ("azul", "navidad") for part in ("", "-frente")]
    names += [f"faro-{s}" for s in ("azul", "navidad")]
    names += [f"casa-{style}-{s}{part}" for style in (*STYLES, "clock") for s in ("azul", "navidad")
              for part in ("", "-apagada")]
    for name in names:
        reader = QImageReader(str(ASSETS / f"{name}.webp"))
        assert reader.canRead(), (name, reader.errorString())


def test_missing_pictures_leave_a_plain_page(window, clock, monkeypatch, tmp_path, qtbot):
    monkeypatch.setattr("ui.scenery.ASSETS", tmp_path)
    cover = window.chat.empty_state.cover
    cover._key = None
    cover.repaint()
    assert cover._back is None


def test_season_uses_the_dates_of_the_terminal(monkeypatch):
    monkeypatch.delenv("ISYCODE_SEASON", raising=False)
    assert season(date(2026, 12, 1)) == season(date(2027, 1, 6)) == "navidad"
    assert season(date(2026, 11, 30)) == season(date(2027, 1, 7)) == "azul"
    monkeypatch.setenv("ISYCODE_SEASON", "off")
    assert season(date(2026, 12, 25)) == "azul"


def test_changed_lines_skip_headers():
    assert changed_lines(DIFF) == [("-", "x = 1"), ("+", "x = 2"), ("+", "y = 3")]


def test_strip_never_takes_the_mouse(window):
    from PySide6.QtCore import Qt
    for widget in (window.chat.life, window.chat.empty_state.cover):
        assert isinstance(widget, QWidget)
        assert widget.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
