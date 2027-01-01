"""Unit tests for ChatPanel, PromptComposer, ApprovalCard and AgentWorker approval flow."""

import os
os.environ["QT_QPA_PLATFORM"] = "offscreen"

import asyncio
import tempfile
from pathlib import Path
from types import SimpleNamespace
import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication, QCheckBox, QDialog, QFrame, QLabel, QPushButton, QWidget

from core import desktop_tools
from ui.cat import ComposerLife
from ui.motion import motion

from ui.app import AppController
from ui.main_window import MainWindow
from ui.panels.chat import ChatPanel, PromptComposer, ApprovalCard


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def test_prompt_composer_shortcuts_and_expansion(qapp):
    composer = PromptComposer()
    assert composer.height() == 38

    # Multi-line expansion
    composer.setPlainText("Line 1\nLine 2\nLine 3\nLine 4\nLine 5")
    assert composer.height() > 38

    # History navigation
    composer._record_history("prompt 1")
    composer._record_history("prompt 2")
    composer.setPlainText("")

    # Navigate up
    nav_up = composer._navigate_history(-1)
    assert nav_up is True
    assert composer.toPlainText() == "prompt 2"

    nav_up2 = composer._navigate_history(-1)
    assert nav_up2 is True
    assert composer.toPlainText() == "prompt 1"


def test_approval_card_decisions(qapp):
    card = ApprovalCard("appr-1", "write", {"path": "test.py", "content": "hello"}, "Write hello to test.py")
    results = []
    card.decision_made.connect(lambda v: results.append(v))

    # Reject
    card.reject_button.click()
    assert results == [False]
    assert card._decided is True
    assert card.status_badge.text() == "Rechazado"

    # Second click should be ignored
    card.approve_button.click()
    assert results == [False]


def test_approval_card_approve(qapp):
    card = ApprovalCard("appr-2", "edit", {"path": "test.py"}, "Edit test.py")
    results = []
    card.decision_made.connect(lambda v: results.append(v))

    card.approve_button.click()
    assert results == [True]
    assert card._decided is True
    assert card.status_badge.text() == "Aprobado"


def test_main_window_wiring_with_approval(qapp):
    with tempfile.TemporaryDirectory() as tmp:
        ctrl = AppController(tmp)
        win = MainWindow(controller=ctrl)
        
        # Test adding approval card to chat
        card = win.chat.add_approval_card("aid-123", "python", {"code": "print(1)"}, "Run print(1)")
        assert win.chat.active_approval_card() is card
        assert card.approval_id == "aid-123"

        # Simulate operator rejection
        card.reject_button.click()
        assert card._decided is True
        win.close()


def test_status_growth_makes_malbolgato_jump_ahead(qapp):
    parent = QWidget()
    parent.resize(600, 180)
    box = QFrame(parent)
    box.setGeometry(0, 30, 600, 80)
    status = QLabel("Listo", parent)
    status.setGeometry(0, 0, 600, 24)
    parent.show()
    life = ComposerLife(box, parent, status)
    life.show()
    qapp.processEvents()

    clock = motion()
    before_level, before_focus = clock.level, clock.needs_focus
    try:
        clock.needs_focus = False
        clock.set_level("full")
        life.busy = True
        life.x = 180
        life._last_text_end = 100
        status.setText("Esperando respuesta del modelo · 32 segundos · revisión completa")
        life._notice_text_growth()
        assert life._jumping
        destination = life._jump_target
        life.advance(life._jump_duration)
        assert not life._jumping
        assert life.x == pytest.approx(destination)
    finally:
        life.busy = False
        clock.stop(life)
        clock.set_level(before_level)
        clock.needs_focus = before_focus
        life.close()
        parent.close()


def test_auto_bash_switch_is_limited_to_the_current_conversation(qapp, monkeypatch, tmp_path):
    class SignalStub:
        def connect(self, *_args):
            pass

    class WorkerStub:
        approval_mode = "auto"
        allow_bash_session = False
        finished = SignalStub()

        def __init__(self):
            self.answer = None

        def isRunning(self):
            return True

        def resolve_approval(self, approval_id, answer):
            self.answer = approval_id, answer

    win = MainWindow(controller=AppController(tmp_path))
    win._session_id = "session-bash"
    worker = WorkerStub()
    win._worker = worker
    monkeypatch.setattr(win, "sender", lambda: worker, raising=False)

    def accept_with_switch(dialog):
        toggle = dialog.findChild(QCheckBox, "bashSessionSwitch")
        assert toggle is not None and not toggle.isChecked()
        toggle.setChecked(True)
        allow = next(button for button in dialog.findChildren(QPushButton)
                     if button.text() == "Permitir esta conversación y ejecutar")
        assert allow is not None
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(QDialog, "exec", accept_with_switch)
    win._on_approval_requested(
        "approval-bash", "bash", {"approval_kind": "bash", "command": "ziggrep -nE X ."},
        "Bash sin aislamiento\nAcceso a red, credenciales y archivos\n\nziggrep -nE X .",
    )

    assert worker.answer == ("approval-bash", "conversation")
    assert worker.allow_bash_session
    assert win._bash_allow_session == ("session-bash", str(tmp_path.resolve()))
    win._worker = None
    win.close()


def test_bash_asks_the_host_before_sharing_its_output(monkeypatch, tmp_path):
    captured = []

    async def fake_capture(_argv, **_kwargs):
        return SimpleNamespace(returncode=0, stdout=b"resultado", stderr=b"")

    monkeypatch.setattr(desktop_tools, "capture_process", fake_capture)

    async def approve(preview):
        captured.append(preview.approval_kind)
        return "conversation" if preview.approval_kind == "bash" else True

    result = asyncio.run(desktop_tools.bash(
        tmp_path, {"command": "printf resultado"}, "call-1", "modelo", approve, lambda: True
    ))
    assert result.success
    assert captured == ["bash", "share_output"]


def test_streaming_markdown_and_copy(qapp):
    chat = ChatPanel()
    chat.start_assistant_stream()
    chat.append_chunk("# Hello\n\nHere is `code`:\n```python\nx = 1\n```")
    assert chat._streaming_bubble is not None
    html_content = chat._streaming_bubble.content_browser.toHtml()
    assert "Hello" in html_content
    assert "code" in html_content
    # Test copy
    chat._streaming_bubble._copy_response()
    assert chat._streaming_bubble.copy_btn.text() == "Copiado ✓"
    chat.end_assistant_stream()
    assert chat._streaming_bubble is None


def test_workspace_git_and_context_meter(qapp):
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        (tmp_path / "hello.py").write_text("print('hello')", encoding="utf-8")
        ctrl = AppController(tmp)
        win = MainWindow(controller=ctrl)

        # Context meter update
        win._update_context_meter(500)
        assert "500" in win.context_meter.text()

        # New session resets tokens
        win._new_session()
        assert win._total_tokens_estimated == 0
        assert "0" in win.context_meter.text()

        # Workspace git status call
        win.workspace.refresh_git_status()
        assert win.workspace.git_label is not None
        win.close()


def test_approval_card_auto_hides_on_approve_and_compacts_on_reject(qapp):
    chat = ChatPanel()
    approved_card = chat.add_approval_card("appr-hide", "run_command", {"command": "echo hi"}, "argv: ['echo', 'hi']")
    assert approved_card.isHidden() is False
    approved_card.approve_button.click()
    assert approved_card._decided is True
    assert approved_card.isHidden() is True

    rejected_card = chat.add_approval_card("appr-rej", "run_command", {"command": "rm -rf /"}, "argv: ['rm', '-rf', '/']")
    rejected_card.reject_button.click()
    assert rejected_card._decided is True
    assert rejected_card.isHidden() is False
    assert rejected_card._title_label.text() == "Propuesta rechazada"
    assert hasattr(rejected_card, "_toggle_details_btn")
    assert rejected_card.detail_view.isHidden() is True


def test_multi_tool_steps_auto_collapse_on_reply_and_toggle(qapp):
    chat = ChatPanel()
    chat.start_assistant_stream()
    tool_bubble = chat._streaming_bubble
    c1 = chat.add_tool_call("read", {"path": "a.py"})
    c1.set_result(True, stdout="ok")
    c2 = chat.add_tool_call("run_command", {"command": "pytest"})
    c2.set_result(False, stderr="failed", returncode=1)

    # Compact by default: one summary/filter line, cards on demand
    assert tool_bubble.tools_box.isHidden() is True
    assert tool_bubble.tool_filter_buttons["READ"].text() == "1 [O-] READ"
    assert tool_bubble.tool_filter_buttons["EXECUTE"].text() == "1 [>_] EXECUTE"

    # Streaming final text spawns a new bubble below and collapses the previous tool stack
    chat.append_chunk("Resumen final tras revisar los archivos.")
    assert chat._streaming_bubble is not tool_bubble
    assert tool_bubble.tools_box.isHidden() is True
    assert tool_bubble.tools_toggle.isHidden() is False
    assert "2 pasos de herramientas" in tool_bubble.tools_toggle.text()
    assert "1 ok" in tool_bubble.tools_toggle.text()
    assert "1 falló" in tool_bubble.tools_toggle.text()

    # Clicking the toggle expands the tool cards again
    tool_bubble.tools_toggle.click()
    assert tool_bubble.tools_box.isHidden() is False
    chat.end_assistant_stream()
