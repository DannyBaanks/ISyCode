"""Selection follows the outer viewport of a long, auto-sized message."""
import pytest

pytest.importorskip("PySide6")
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import QApplication

from ui.panels.chat import AutoTextBrowser, ChatPanel


@pytest.fixture
def chat(qtbot):
    panel = ChatPanel()
    qtbot.addWidget(panel)
    panel.resize(900, 660)
    panel.show()
    return panel


def start_drag(qtbot, chat, direction, *, user=False):
    text = "\n\n".join(f"Línea {n:03} con texto para seleccionar dentro de este mensaje."
                       for n in range(180))
    if user:
        chat.add_user_message(text)
    else:
        chat.append_chunk(text)
    body = chat.findChild(AutoTextBrowser)
    view = chat.scroll.viewport()
    bar = chat.scroll.verticalScrollBar()
    qtbot.waitUntil(lambda: bar.maximum() > 1500)
    bar.setValue(bar.maximum() // 2)
    qtbot.wait(50)

    def at(y):
        return body.viewport().mapFrom(view, QPoint(view.width() // 2, y))

    middle = view.height() // 2
    qtbot.mousePress(body.viewport(), Qt.MouseButton.LeftButton, pos=at(middle))
    qtbot.mouseMove(body.viewport(), pos=at(middle + 55 * direction))
    return body, bar, at


@pytest.mark.parametrize("direction", (-1, 1))
@pytest.mark.parametrize("user", (False, True))
def test_stationary_pointer_at_edge_extends_selection_and_release_stops(qtbot, chat, direction, user):
    body, bar, at = start_drag(qtbot, chat, direction, user=user)
    edge = chat.scroll.viewport().height() + 5 if direction > 0 else -5
    try:
        qtbot.mouseMove(body.viewport(), pos=at(edge))
        start = bar.value()
        anchor, end = body.textCursor().anchor(), body.textCursor().position()
        qtbot.waitUntil(lambda: direction * (bar.value() - start) > 80, timeout=1200)
        assert body.textCursor().anchor() == anchor
        assert direction * (body.textCursor().position() - end) > 0
    finally:
        qtbot.mouseRelease(body.viewport(), Qt.MouseButton.LeftButton, pos=at(edge))
    stopped = bar.value()
    selected = body.textCursor().selectedText()
    qtbot.wait(100)
    assert bar.value() == stopped
    assert selected and body.textCursor().selectedText() == selected
    assert not chat._selection_timer.isActive()


def test_wheel_during_drag_and_stream_refresh_keep_anchor(qtbot, chat):
    body, bar, at = start_drag(qtbot, chat, 1)

    def pos():
        return at(chat.scroll.viewport().height() // 2 + 55)

    try:
        old = bar.value()
        anchor, end = body.textCursor().anchor(), body.textCursor().position()
        viewport = chat.scroll.viewport()
        point = body.viewport().mapToGlobal(pos())
        event = QWheelEvent(QPointF(viewport.mapFromGlobal(point)), QPointF(point),
                            QPoint(), QPoint(0, -120), Qt.MouseButton.LeftButton,
                            Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.ScrollUpdate, False)
        QApplication.sendEvent(viewport, event)
        qtbot.waitUntil(lambda: bar.value() > old and body.textCursor().position() > end)
        assert body.textCursor().anchor() == anchor
        selected = body.textCursor().selectedText()
        chat.append_chunk("\n\nOtra línea")
        chat.end_assistant_stream()
        qtbot.wait(80)
        assert body.textCursor().selectedText() == selected
        assert body.textCursor().anchor() == anchor
        assert bar.value() < bar.maximum()
    finally:
        qtbot.mouseRelease(body.viewport(), Qt.MouseButton.LeftButton, pos=pos())
    body.copy()
    assert QApplication.clipboard().text() == body.textCursor().selection().toPlainText()


def test_clear_log_drops_drag_before_destroying_bubble(qtbot, chat):
    body, bar, at = start_drag(qtbot, chat, -1)
    chat.clear_log()
    qtbot.mouseRelease(chat, Qt.MouseButton.LeftButton)
    qtbot.wait(80)
    assert not chat._selection_timer.isActive()
    assert chat._selection_browser is None
    assert chat.stack.currentWidget() == chat.empty_state
