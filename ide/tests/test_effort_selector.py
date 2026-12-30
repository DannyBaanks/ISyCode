"""The moon in the message box: when it is there, what it keeps and how it is used without a mouse."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QAccessible
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QToolButton

from core import efforts
from core.model_profiles import ModelProfileStore
from ui.app import AppController
from ui.effort import MoonDial, phases
from ui.main_window import MainWindow
from ui.motion import motion
from ui.panels.modelo import ModeloPanel

LEVELS = ["low", "medium", "high", "xhigh", "max"]


def published(model, levels, default=""):
    return {"model": model, "defaultReasoningEffort": default,
            "supportedReasoningEfforts": [{"reasoningEffort": level, "description": ""} for level in levels]}


@pytest.fixture
def window(tmp_path):
    app = QApplication.instance() or QApplication([])
    level = motion().level
    controller = AppController(tmp_path)
    controller.add_provider("P", "openai-compatible", "uno", endpoint="https://example.com/v1", api_key="k")
    efforts.remember("P", [published("uno", LEVELS, "medium"), published("dos", ["low", "high"]), {"id": "mudo"}])
    window = MainWindow(controller=controller)
    motion().set_level("still")  # the window has just applied the saved preference
    window.resize(1366, 800)
    window.show()
    app.processEvents()
    yield window
    window.close()
    window.deleteLater()
    motion().set_level(level)
    app.processEvents()


def pick(window, model):
    if window.model_combo.findText(model) < 0:
        window.model_combo.addItem(model)
    window.model_combo.setCurrentText(model)


def saved(model):
    return ModelProfileStore().value("P", model, "reasoning_effort")


def test_it_shows_only_for_a_model_with_something_to_choose(window):
    chip = window.effort_chip
    assert chip.isVisible() and chip.text() == "Auto"
    pick(window, "mudo")
    assert not chip.isVisible()
    pick(window, "never-asked")
    assert not chip.isVisible()
    pick(window, "dos")
    assert chip.isVisible()


def test_each_model_keeps_its_own_choice(window):
    chip = window.effort_chip
    chip.choose("max")
    pick(window, "dos")
    assert chip.text() == "Auto"
    chip.choose("low")
    pick(window, "uno")
    assert (chip.text(), saved("uno"), saved("dos")) == ("Máximo", "max", "low")
    config = window.controller.provider_registry.get_config("P", "uno")
    assert config.reasoning_effort == "max"
    chip.choose("")
    assert saved("uno") is None and window.controller.provider_registry.get_config("P", "uno").reasoning_effort == ""


def test_a_level_that_went_away_returns_to_automatic_and_says_so(window):
    chip = window.effort_chip
    chip.choose("xhigh")
    efforts.remember("P", [published("uno", ["low", "medium"], "low")])
    window._on_models_discovered("P", ["uno"])
    assert chip.text() == "Auto" and saved("uno") is None
    assert "ya no tiene el effort «Muy alto»" in window.statusBar().currentMessage()
    assert "ya no tiene" in chip.toolTip() and chip.property("tone") == "warn"
    chip.open()
    assert "ya no tiene" in chip.popup.source.text() and "Bajo" in chip.popup.meaning.text()
    chip.choose("low")
    assert chip.property("tone") == "" and "ya no tiene" not in chip.toolTip()
    chip.popup.hide()


def test_a_level_that_went_away_with_the_whole_choice_is_still_explained(window):
    chip = window.effort_chip
    chip.choose("high")
    efforts.remember("P", [published("uno", [])])
    chip.refresh()
    assert chip.isVisible() and "ya no tiene" in chip.toolTip() and saved("uno") is None


def test_the_dial_works_with_the_keyboard_and_keeps_every_move(window):
    chip = window.effort_chip
    chip.setFocus()
    QTest.keyClick(chip, Qt.Key.Key_Space)
    dial = chip.popup.dial
    assert chip.popup.isVisible() and dial.value() == 0
    for key, level, label in ((Qt.Key.Key_Right, "low", "Bajo"), (Qt.Key.Key_Up, "medium", "Medio"), (Qt.Key.Key_End, "max", "Máximo"),
                              (Qt.Key.Key_Left, "xhigh", "Muy alto"), (Qt.Key.Key_Home, None, "Automático")):
        QTest.keyClick(dial, key)
        assert (saved("uno"), chip.popup.name.text()) == (level, label)
    QTest.keyClick(chip.popup, Qt.Key.Key_Escape)
    assert not chip.popup.isVisible()


def test_the_shortcuts_go_up_and_down_without_opening_it(window):
    chip = window.effort_chip
    chip.step(1)
    chip.step(1)
    assert saved("uno") == "medium" and window.statusBar().currentMessage() == "Effort: Medio"
    chip.step(-1)
    chip.step(-1)
    chip.step(-1)
    assert saved("uno") is None and window.statusBar().currentMessage() == "Effort: Automático"
    pick(window, "mudo")
    chip.step(1)
    assert saved("mudo") is None and "no tiene effort" in window.statusBar().currentMessage()


def test_the_mouse_lands_on_the_nearest_stop_and_under_the_water_is_automatic(window):
    chip = window.effort_chip
    chip.open()
    dial = chip.popup.dial
    for stop in range(1, 6):
        QTest.mouseClick(dial, Qt.MouseButton.LeftButton, pos=dial.spot(stop).toPoint() + QPoint(4, -3))
        assert saved("uno") == LEVELS[stop - 1]
    assert dial.value_at(QPointF(20, dial.height() - 6)) == 0
    QTest.mouseClick(chip.popup.auto, Qt.MouseButton.LeftButton)
    assert saved("uno") is None and not chip.popup.auto.isVisible()
    chip.popup.hide()


def test_a_screen_reader_finds_a_named_slider_and_hears_the_cost(window):
    chip = window.effort_chip
    chip.choose("high")
    chip.open()
    reader = QAccessible.queryAccessibleInterface(chip.popup.dial)
    assert reader.role() == QAccessible.Role.Slider
    assert reader.text(QAccessible.Text.Name) == "Effort de uno"
    spoken = reader.text(QAccessible.Text.Description)
    assert spoken.startswith("Alto, 3 de 5") and "tarda más y gasta más" in spoken
    assert chip.accessibleName() == "Effort: Alto"
    chip.popup.hide()


def test_with_reduced_motion_nothing_moves(window):
    chip = window.effort_chip
    chip.open()
    chip.popup.dial.setValue(4)
    assert chip.popup.dial._position == 4 and chip._position == 4
    assert chip.popup.dial not in motion()._clients and chip not in motion()._clients
    motion().set_level("off")
    assert not chip.popup.grab().isNull()
    chip.popup.hide()


@pytest.mark.parametrize("count", range(1, 13))
def test_any_number_of_unknown_levels_fits(count):
    QApplication.instance() or QApplication([])
    dial = MoonDial()
    dial.resize(232, dial.HEIGHT)
    levels = [efforts.Level(f"nivel-{number}") for number in range(count)]
    dial.set_levels(levels, "nivel-0", levels[-1].id)
    spots = [dial.spot(stop) for stop in range(1, count + 1)]
    assert all(20 <= spot.x() <= 232 - 20 and 20 <= spot.y() < dial._horizon() for spot in spots)
    assert all(after.x() - before.x() >= 12 and after.y() < before.y() for before, after in zip(spots, spots[1:]))
    assert [dial.value_at(spot) for spot in spots] == list(range(1, count + 1))
    assert dial.value() == count and not dial.grab().isNull()


def test_the_moon_grows_evenly_and_thinking_off_is_a_new_moon():
    assert phases(["none", "a", "b", "c"]) == pytest.approx([0, 0.16, 0.58, 1])
    assert phases(["false", "true"]) == [0.0, 1.0]
    assert phases([]) == []


def test_next_to_the_editor_only_the_moon_is_left_and_the_popup_stays_inside(window):
    chip = window.effort_chip
    window.resize(1024, 768)
    window.panel_bar.set_view("code")
    QApplication.processEvents()
    assert chip.isVisible() and chip.toolButtonStyle() == Qt.ToolButtonStyle.ToolButtonIconOnly
    chip.open()
    area, box = window.frameGeometry(), chip.popup.geometry()
    assert area.left() <= box.left() and box.right() <= area.right() and area.top() <= box.top() and box.bottom() <= area.bottom()
    chip.popup.hide()


def test_written_by_hand_it_can_be_seen_and_taken_off(window):
    ModelProfileStore().set_field("P", "mudo", "reasoning_effort", "raro")
    pick(window, "mudo")
    chip = window.effort_chip
    assert chip.isVisible() and chip.text() == "Raro"
    chip.open()
    assert "no publica" in chip.popup.source.text()
    chip.popup.dial.setValue(0)
    assert saved("mudo") is None
    chip.popup.hide()


def test_asking_again_reports_a_failure_and_keeps_the_levels(window, monkeypatch):
    chip = window.effort_chip
    chip.open()
    monkeypatch.setattr("ui.effort.ask", lambda _owner, _work, done: done(None, ValueError("sin red")))
    chip.popup.again.click()
    assert chip.popup.source.text().startswith("No se pudo preguntar a P. Sigo con lo que dijo el ")
    assert chip.popup.again.isEnabled() and len(chip.popup.dial.levels) == 5
    monkeypatch.setattr("ui.effort.ask", lambda _owner, _work, done: (
        efforts.remember("P", [published("uno", ["a", "b"])]), done(None, None)))
    chip.popup.again.click()
    assert [level.id for level in chip.popup.dial.levels] == ["a", "b"] and chip.popup.source.text().startswith("Niveles según P")
    chip.popup.hide()


def test_models_asked_one_by_one_are_asked_once(window, monkeypatch):
    asked = []
    monkeypatch.setattr("ui.effort.ask", lambda _owner, _work, done: (asked.append(1), done(None, ValueError())))
    window.controller.add_provider("Local", "ollama", "gemma4")
    chip = window.effort_chip
    chip.ask_alone = True
    for model in ("gemma4", "gpt-oss", "gemma4"):
        chip.set_model("Local", model)
    assert len(asked) == 2 and not chip.isVisible()
    chip.set_model("P", "uno")
    assert len(asked) == 2  # its list already brings them


# -- the Modelo tab ------------------------------------------------------------------

def test_the_model_sheet_offers_the_same_levels_and_both_agree(window):
    panel, chip = window.modelo_panel, window.effort_chip
    effort = panel.inputs["reasoning_effort"]
    assert [effort.itemData(index) for index in range(effort.count())] == [None, *LEVELS]
    assert not effort.isEditable() and panel.origins["reasoning_effort"].text() == "según el proveedor"
    chip.choose("high")
    assert effort.currentData() == "high"
    effort.setCurrentIndex(effort.findData("low"))
    panel._save_manual()
    assert chip.text() == "Bajo" and saved("uno") == "low"
    effort.setCurrentIndex(0)
    panel._save_manual()
    assert chip.text() == "Auto" and saved("uno") is None


def test_a_silent_provider_lets_you_write_it(tmp_path):
    QApplication.instance() or QApplication([])
    controller = AppController(tmp_path)
    controller.add_provider("P", "openai-compatible", "mudo", endpoint="https://example.com/v1", api_key="k")
    efforts.remember("P", [{"id": "mudo"}, published("fijo", ["solo"])])
    panel = ModeloPanel(controller)
    effort = panel.inputs["reasoning_effort"]
    assert effort.isEditable() and effort.count() == 1 and panel.origins["reasoning_effort"].text() == "el proveedor no lo dice"
    assert not panel._edited()
    effort.setEditText("dos palabras")
    panel._save_manual()
    assert "una sola palabra" in panel.status.text() and saved("mudo") is None
    effort.setEditText("minimal")
    panel._save_manual()
    assert saved("mudo") == "minimal" and effort.currentText() == "minimal" and not panel._edited()
    panel.model_edit.setText("fijo")
    panel._load()
    assert not effort.isEnabled() and panel.origins["reasoning_effort"].text() == "no se elige"
    panel.deleteLater()


def test_the_test_button_is_an_icon_with_a_name(window):
    assert window.model_ping_button.text() == "" and window.model_ping_button.accessibleName() == "Probar el modelo"
    assert isinstance(window.effort_chip, QToolButton)
