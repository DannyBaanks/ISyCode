"""Escribir con @, / o ! no pierde ni bloquea un mensaje normal, y Ctrl+K abre lo que dice."""
import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QApplication, QMessageBox

from ui import theme
from ui.app import AppController
from ui.main_window import MainWindow
from ui.shell import NAVIGATION


@pytest.fixture
def window(qtbot, tmp_path, monkeypatch):
    theme.apply_theme(QApplication.instance())
    (tmp_path / "app.py").write_text("print(1)")
    (tmp_path / "src").mkdir()
    (tmp_path / "id_rsa").write_text("clave")
    win = MainWindow(AppController(tmp_path))
    qtbot.addWidget(win)
    win.sent, win.attached = [], []
    monkeypatch.setattr(win, "_start_agent", lambda prompt, **_kw: win.sent.append(prompt))
    monkeypatch.setattr(win.chat, "attach_files", lambda paths: win.attached.extend(paths))
    win.resize(1366, 768)
    win.show()
    qtbot.wait(30)
    return win


def notice(win):
    found = win.chat._composer_notices.get("unsent")
    return found.notice_label.text() if found else ""


@pytest.mark.parametrize("text", [
    "usa @pytest.fixture en la prueba", "pregúntale a @dannybaanks", "instala @types/node",
    "le falta el @Override", "revisa @src", "qué es @credentials",
])
def test_an_at_word_that_is_no_file_is_sent_as_text(window, text):
    window._handle_prompt_submitted(text)
    assert window.sent == [text]
    assert not window.attached and not notice(window)


def test_a_real_file_is_attached_even_next_to_decorators(window):
    text = "@a.b @c.d @e.f @g.h @i.j @k.l mira @app.py"
    window._handle_prompt_submitted(text)
    assert window.sent == [text]
    assert window.attached == [str(window.controller.working_dir / "app.py")]


@pytest.mark.parametrize("text", ["lee @../fuera.txt", "lee @id_rsa"])
def test_a_path_that_must_not_leave_still_stops_the_message(window, text):
    window._handle_prompt_submitted(text)
    assert not window.sent and not window.attached
    assert "No se envió nada" in notice(window)
    assert window.chat.input.toPlainText() == text


def test_the_reason_is_right_above_the_box_and_leaves_when_typing(window, qtbot):
    window._handle_prompt_submitted("lee @../fuera.txt")
    frame = window.chat._composer_notices["unsent"]
    qtbot.wait(20)
    gap = window.chat.input.mapTo(window, QPoint(0, 0)).y() - (frame.mapTo(window, QPoint(0, 0)).y() + frame.height())
    assert frame.isVisible() and 0 <= gap < 90
    window.chat.input.insertPlainText(" y dime")
    assert not notice(window)


def test_an_unknown_slash_can_still_be_sent(window):
    text = "/ayudame con esto"
    window._handle_prompt_submitted(text)
    assert not window.sent
    assert "/ayuda" in notice(window)
    window.chat._composer_notices["unsent"].action_button.click()
    assert window.sent == [text]
    assert window.chat.input.toPlainText() == "" and not notice(window)


def test_cancelling_a_shell_keeps_what_was_written(window, monkeypatch):
    monkeypatch.setattr(QMessageBox, "warning", lambda *_a, **_k: QMessageBox.StandardButton.Cancel)
    window._handle_prompt_submitted("!importante revisa el login")
    assert window.chat.input.toPlainText() == "!importante revisa el login"


def test_ctrl_k_opens_first_the_page_with_that_name(window, qtbot):
    dialog = window.open_command_palette()
    for title, label, _symbol in NAVIGATION:
        for written in {title, label, label.lower()}:
            dialog.input.setText(written)
            first = dialog.results.item(0)
            assert first.data(Qt.ItemDataRole.UserRole) == f"panel:{title}", written
    for written, command in (("deshacer", "undo"), ("compactar", "compact"), ("/undo", "undo")):
        dialog.input.setText(written)
        assert dialog.results.item(0).data(Qt.ItemDataRole.UserRole) == command


def test_the_buttons_of_the_system_dialogs_are_in_spanish():
    from ui.main import use_spanish
    app = QApplication.instance()
    translator = use_spanish(app)
    try:
        assert app.translate("QPlatformTheme", "Cancel") == "Cancelar"
    finally:
        app.removeTranslator(translator)
