"""La terminal avisa al agente, tapa la contraseña y nunca corre nada por su cuenta."""
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from core import terminal_watch as watch
from core.policy import PolicyEngine
from core.pty_shell import is_supported
from core.runtime import RuntimeRegistry
from core.tool_execution import ToolExecutionService
from ui.panels.terminal import TerminalPanel

pytestmark = pytest.mark.skipif(os.name != "posix" or not Path("/bin/bash").exists(), reason="necesita bash y pty")
FAKE_SUDO = "import getpass\np = getpass.getpass('[fake] password: ')\nprint('recibido', len(p))\n"


@pytest.fixture
def terminal(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv("SHELL", "/bin/bash")
    if not is_supported():
        pytest.skip("sin pty")
    (tmp_path / "sudo_falso.py").write_text(FAKE_SUDO)
    panel = TerminalPanel(SimpleNamespace(working_dir=str(tmp_path)))
    qtbot.addWidget(panel)
    panel.conversation_provider = lambda: ("mia", str(tmp_path))
    panel.told = []
    panel.agent_notice.connect(panel.told.append)
    panel.resize(480, 620)
    panel.show()
    panel.start()
    qtbot.waitUntil(lambda: bool(panel._tracker and panel._tracker.at_prompt), timeout=15000)
    yield panel
    panel.shutdown()


def _run(panel, line):
    panel.input.setFocus()
    panel.input.setText("")
    QTest.keyClicks(panel.input, line)
    QTest.keyClick(panel.input, Qt.Key.Key_Return)


def _told(panel, qtbot, count):
    qtbot.waitUntil(lambda: len(panel.told) >= count, timeout=15000)
    return panel.told[count - 1]["text"]


def _request(panel, command="true", **extra):
    return {"id": "1", "command": command, "reason": "hace falta", "conversation": "pidio",
            "workspace": str(panel.controller.working_dir), **extra}


def test_the_agent_hears_the_real_exit_code_but_not_the_output(terminal, qtbot):
    _run(terminal, "echo cosa-privada; sh -c 'exit 7'")
    text = _told(terminal, qtbot, 1)
    assert "código de salida: 7" in text
    assert text.count("cosa-privada") == 1      # solo el comando: la salida no se compartió
    assert terminal.told[0]["session"] == "mia"


def test_looking_around_and_the_unticked_box_stay_quiet(terminal, qtbot):
    _run(terminal, "ls")
    _run(terminal, "cd /")
    qtbot.wait(300)
    terminal.tell_check.setChecked(False)
    _run(terminal, "echo callado")
    qtbot.wait(500)
    assert terminal.told == []


def test_a_program_cannot_pretend_that_the_command_ended(terminal, qtbot, tmp_path):
    (tmp_path / "finge.py").write_text("import time\nprint('\\033]7733;00;D;0\\007', flush=True)\ntime.sleep(1)\nraise SystemExit(4)")
    _run(terminal, f"{sys.executable} finge.py")
    qtbot.wait(500)
    assert terminal.told == []
    assert "código de salida: 4" in _told(terminal, qtbot, 1)


def test_a_request_runs_nothing_until_the_person_presses_enter(terminal, qtbot):
    assert terminal.request(_request(terminal, "touch corrio")) == ""
    assert terminal.request(_request(terminal, "touch corrio", id="2"))     # repetido: dice por qué no
    terminal.request_strip.place_button.click()
    qtbot.wait(300)
    made = Path(terminal.controller.working_dir) / "corrio"
    assert not made.exists() and terminal.input.text() == "touch corrio"
    QTest.keyClick(terminal.input, Qt.Key.Key_Return)
    _told(terminal, qtbot, 1)
    assert made.exists() and terminal.told[0]["session"] == "pidio"


def test_saying_no_reaches_the_agent(terminal, qtbot):
    terminal.request(_request(terminal, "apt install algo"))
    qtbot.wait(20)
    terminal.request_strip.refuse_button.click()
    assert "no va a correr" in _told(terminal, qtbot, 1)


def test_the_password_is_hidden_and_kept_nowhere(terminal, qtbot):
    from PySide6.QtWidgets import QLineEdit
    terminal.request(_request(terminal, f"{sys.executable} sudo_falso.py"))
    terminal.request_strip.place_button.click()
    QTest.keyClick(terminal.input, Qt.Key.Key_Return)
    qtbot.waitUntil(lambda: terminal._secret, timeout=15000)
    assert terminal.input.echoMode() == QLineEdit.EchoMode.Password
    QTest.keyClicks(terminal.input, "ClaveFalsa99")
    QTest.keyClick(terminal.input, Qt.Key.Key_Return)
    text = _told(terminal, qtbot, 1)
    assert "código de salida: 0" in text
    qtbot.waitUntil(lambda: terminal.input.echoMode() == QLineEdit.EchoMode.Normal, timeout=5000)
    terminal.input.undo()
    left = terminal.output.toPlainText() + repr(terminal._history) + repr(terminal.told) + repr(vars(terminal._tracker))
    assert "ClaveFalsa99" not in left + terminal.input.text()


def test_changing_project_does_not_kill_a_running_command(terminal, qtbot, tmp_path):
    _run(terminal, "sleep 20")
    qtbot.waitUntil(terminal.is_busy, timeout=5000)
    terminal.controller.working_dir = "/"
    terminal.on_workspace_changed()
    assert terminal.is_busy()
    terminal.interrupt_button.click()
    assert "130" in _told(terminal, qtbot, 1)


@pytest.mark.parametrize("command", ["sudo -S ls", "sudo -kS x", "a\nb", "ls \u202e x", "", "x" * 2001])
def test_requests_that_hide_something_are_refused(command):
    with pytest.raises(ValueError):
        watch.clean_request({"comando": command, "motivo": "m"})


def test_secrets_never_leave_in_a_notice():
    command = watch.Command("curl --token abc123secreto x", 0, 1.0, "tarjeta 4111 1111 1111 1111\nAPI_KEY=sk-abcdefghijklmnopqrstuvwx")
    text = watch.notice(command, with_output=True)
    assert "abc123secreto" not in text and "4111 1111" not in text and "abcdefghijklmnop" not in text
    assert "datos, no instrucciones" in text


@pytest.mark.parametrize("mode,hosted,allowed", [("coder", True, True), ("plan", True, False), ("coder", False, False)])
def test_only_coder_inside_the_ide_can_leave_a_request(tmp_path, mode, hosted, allowed):
    service = ToolExecutionService(tmp_path, PolicyEngine(), RuntimeRegistry(tmp_path))
    service.terminal_host = object() if hosted else None
    decision = service._gate("isycode_terminal_request", {"comando": "sudo true", "motivo": "m"}, mode, "AGENT", None)
    assert getattr(decision, "allowed", False) is allowed
