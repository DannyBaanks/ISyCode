"""Terminal panel: HOST SHELL only (PTY-backed on Linux/POSIX via QSocketNotifier).

This console is the human operator's shell, launched by the app on the
host. It is explicitly NOT the IsyVM sandbox and the Agent NEVER receives
access to it as a tool (core/agent/run.py does not advertise bash; the
SandboxRuntime returns UNSUPPORTED_TOOL for bash).

The agent can only leave a request here (core/terminal_watch.py): the person
places it in the box, reviews it and presses Enter. When a command finishes the
panel emits ``command_finished`` and the window tells the agent. While a program
asks for something with the echo off, the box hides it and nothing keeps it.
"""

from __future__ import annotations

from .. import theme
import os
import re
import sys
import threading
from pathlib import Path

from PySide6.QtCore import QEvent, QProcess, QSocketNotifier, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (QCheckBox, QFrame, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit,
                               QPushButton, QVBoxLayout, QWidget)

from core import terminal_watch
from core.pty_shell import PtyShell, PtyShellError, default_shell, is_supported as pty_is_supported

_BANNER = (
    "Esta es la terminal de tu computadora, solo para ti. El agente no escribe aquí: "
    "si necesita algo te lo pide, y tú lo corres."
)

# Dark-theme ANSI SGR palettes (standard 30-37 and bright 90-97)
_ANSI_STANDARD_COLORS: dict[int, str] = {
    0: "#4b5563",  # black / dark gray
    1: "#f87171",  # red
    2: "#4ade80",  # green
    3: "#facc15",  # yellow
    4: "#60a5fa",  # blue
    5: "#c084fc",  # magenta
    6: "#22d3ee",  # cyan
    7: "#e5e7eb",  # white
}

_ANSI_BRIGHT_COLORS: dict[int, str] = {
    0: "#9ca3af",
    1: "#fca5a5",
    2: "#86efac",
    3: "#fde047",
    4: "#93c5fd",
    5: "#d8b4fe",
    6: "#67e8f9",
    7: "#ffffff",
}

# Matches OSC (\x1b]...BEL or ST), CSI (\x1b[...final), or 2-byte ESC sequences
_ANSI_TOKEN_RE = re.compile(
    r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"  # OSC
    r"|\x1b\[[0-?]*[ -/]*[@-~]"           # CSI
    r"|\x1b[@-Z\\-_]"                     # 2-byte ESC (e.g. \x1bc reset)
)

# Matches a partial/incomplete ESC sequence at the tail of a chunk
_INCOMPLETE_ESC_RE = re.compile(
    r"\x1b(?:\][^\x07\x1b]*|\[[0-?]*[ -/]*)?$"
)

MAX_HISTORY = 500
MAX_SCROLLBACK_BLOCKS = 5000


def _xterm_256_color(index: int) -> QColor:
    """Map xterm 256-color index (0..255) to a QColor."""
    index = max(0, min(255, int(index)))
    if index < 8:
        return QColor(_ANSI_STANDARD_COLORS[index])
    if index < 16:
        return QColor(_ANSI_BRIGHT_COLORS[index - 8])
    if index < 232:
        idx = index - 16
        r = (idx // 36) % 6
        g = (idx // 6) % 6
        b = idx % 6
        levels = (0, 95, 135, 175, 215, 255)
        return QColor(levels[r], levels[g], levels[b])
    gray = 8 + (index - 232) * 10
    return QColor(gray, gray, gray)


def _apply_sgr_codes(fmt: QTextCharFormat, params: str) -> QTextCharFormat:
    """Return an updated QTextCharFormat after applying ANSI SGR parameters."""
    new_fmt = QTextCharFormat(fmt)
    if not params:
        return QTextCharFormat()
    codes: list[int] = []
    for part in params.split(";"):
        if part == "":
            codes.append(0)
        else:
            try:
                codes.append(int(part))
            except ValueError:
                continue

    i = 0
    while i < len(codes):
        code = codes[i]
        if code == 0:
            new_fmt = QTextCharFormat()
        elif code == 1:
            new_fmt.setFontWeight(QFont.Weight.Bold)
        elif code == 2:
            new_fmt.setForeground(QColor(theme.TEXT_FAINT))
        elif code == 3:
            new_fmt.setFontItalic(True)
        elif code == 4:
            new_fmt.setFontUnderline(True)
        elif code == 22:
            new_fmt.setFontWeight(QFont.Weight.Normal)
        elif code == 23:
            new_fmt.setFontItalic(False)
        elif code == 24:
            new_fmt.setFontUnderline(False)
        elif 30 <= code <= 37:
            new_fmt.setForeground(QColor(_ANSI_STANDARD_COLORS[code - 30]))
        elif code == 39:
            new_fmt.clearForeground()
        elif 40 <= code <= 47:
            new_fmt.setBackground(QColor(_ANSI_STANDARD_COLORS[code - 40]))
        elif code == 49:
            new_fmt.clearBackground()
        elif 90 <= code <= 97:
            new_fmt.setForeground(QColor(_ANSI_BRIGHT_COLORS[code - 90]))
        elif 100 <= code <= 107:
            new_fmt.setBackground(QColor(_ANSI_BRIGHT_COLORS[code - 100]))
        elif code in (38, 48) and i + 1 < len(codes):
            is_fg = code == 38
            mode = codes[i + 1]
            if mode == 5 and i + 2 < len(codes):
                color = _xterm_256_color(codes[i + 2])
                if is_fg:
                    new_fmt.setForeground(color)
                else:
                    new_fmt.setBackground(color)
                i += 2
            elif mode == 2 and i + 4 < len(codes):
                r, g, b = (max(0, min(255, c)) for c in codes[i + 2:i + 5])
                color = QColor(r, g, b)
                if is_fg:
                    new_fmt.setForeground(color)
                else:
                    new_fmt.setBackground(color)
                i += 4
        i += 1
    return new_fmt


_ASK = "Escribe un comando y pulsa Enter"
_ASK_MORE = "↑↓ historial · Ctrl+C interrumpir · Ctrl+L limpiar"
_ASK_PROGRAM = "Hay un programa corriendo: lo que escribas le llega a él"
_ASK_SECRET = "Escribe tu contraseña y pulsa Enter: no se ve ni se guarda"


class RequestStrip(QFrame):
    """What the agent asks the person to run: the exact command and why. It runs nothing."""

    placed = Signal(object)
    refused = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("terminalRequest")
        self.request: dict | None = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(6)
        self.title = QLabel()
        self.title.setObjectName("terminalRequestTitle")
        self.reason = QLabel()
        self.reason.setWordWrap(True)
        self.reason.setTextFormat(Qt.TextFormat.PlainText)
        theme.set_role(self.reason, "muted")
        self.command = QPlainTextEdit()
        self.command.setObjectName("monoView")
        self.command.setReadOnly(True)
        self.command.setAccessibleName("Comando que pide el agente")
        self.place_button = QPushButton("Ponerlo en la terminal")
        self.place_button.setProperty("variant", "primary")
        self.place_button.setToolTip("Lo escribe en la caja de abajo. No corre hasta que tú pulses Enter.")
        self.place_button.clicked.connect(lambda: self.placed.emit(self.request))
        self.refuse_button = QPushButton("No lo voy a correr")
        self.refuse_button.setProperty("variant", "ghost")
        self.refuse_button.clicked.connect(lambda: self.refused.emit(self.request))
        for widget in (self.title, self.reason, self.command):
            layout.addWidget(widget)
        row = QHBoxLayout()
        row.addWidget(self.place_button)
        row.addWidget(self.refuse_button)
        row.addStretch(1)
        layout.addLayout(row)
        self.hide()

    def show_request(self, request, state, waiting):
        self.request = request
        if request is None:
            self.hide()
            return
        self.title.setText({"new": "El agente te pide correr esto", "placed": "Revísalo abajo y pulsa Enter",
                            "running": "Corriendo lo que pidió el agente"}[state] + (f" · 1 de {waiting}" if waiting > 1 else ""))
        self.reason.setText(request["reason"])
        self.command.setPlainText(request["command"])
        metrics = self.command.fontMetrics()
        lines = 1 + metrics.horizontalAdvance(request["command"]) // max(120, self.width() - 60)
        self.command.setFixedHeight(min(6, lines) * metrics.lineSpacing() + 18)
        self.place_button.setVisible(state == "new")
        self.refuse_button.setVisible(state != "running")
        self.show()


class TerminalPanel(QWidget):
    #: Qué terminó y a quién avisar: {"session", "workspace", "text", "asked"}.
    agent_notice = Signal(object)
    request_arrived = Signal(object)
    options_changed = Signal(dict)

    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.controller = controller
        self._tracker: terminal_watch.CommandTracker | None = None
        self._requests: list[dict] = []
        self._placed: dict | None = None
        self._secret = False
        #: The window says which conversation is on screen: (session, folder) or None.
        self.conversation_provider = lambda: None
        self._process: QProcess | None = None
        self._pty: PtyShell | None = None
        self._notifier: QSocketNotifier | None = None
        self._ansi_buffer: str = ""
        self._ansi_format: QTextCharFormat = QTextCharFormat()
        self._history: list[str] = []
        self._history_index: int = -1
        self._history_draft: str = ""

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        top_row = QHBoxLayout()

        self.help_button = QPushButton("?")
        self.help_button.setObjectName("helpButton")
        self.help_button.setToolTip(
            "Terminal: Consola local del operador humano en el sistema operativo anfitrión.\n"
            "El agente de IA no tiene acceso a esta consola ni puede ejecutar comandos en ella."
        )
        top_row.addWidget(self.help_button)
        layout.addLayout(top_row)

        banner = QLabel(_BANNER)
        banner.setObjectName("hostShellBanner")
        banner.setWordWrap(True)
        top_row.insertWidget(0, banner, 1)

        self.request_strip = RequestStrip()
        self.request_strip.placed.connect(self._place_request)
        self.request_strip.refused.connect(self._refuse_request)
        self.request_arrived.connect(self._add_request)
        layout.addWidget(self.request_strip)

        self.cwd_label = QLabel(f"Directorio de trabajo: {self.controller.working_dir}")
        self.cwd_label.setWordWrap(True)
        theme.set_role(self.cwd_label, "muted")
        layout.addWidget(self.cwd_label)

        self.output = QPlainTextEdit()
        self.output.setObjectName("monoView")
        self.output.setReadOnly(True)
        self.output.setMaximumBlockCount(MAX_SCROLLBACK_BLOCKS)
        self.output.installEventFilter(self)
        layout.addWidget(self.output, stretch=1)

        row = QHBoxLayout()
        self.input = QLineEdit()
        self.input.setPlaceholderText(_ASK)
        self.input.setToolTip(_ASK_MORE)
        self.input.setAccessibleName("Comando para tu terminal")
        self.input.textChanged.connect(self._box_changed)
        self.input.returnPressed.connect(self._send)
        self.input.installEventFilter(self)
        row.addWidget(self.input, stretch=1)
        self.interrupt_button = QPushButton("Ctrl+C")
        self.interrupt_button.setToolTip("Enviar SIGINT al proceso en primer plano")
        self.interrupt_button.clicked.connect(self.send_interrupt)
        row.addWidget(self.interrupt_button)
        self.start_button = QPushButton("Iniciar shell")
        self.start_button.setProperty("variant", "primary")
        self.start_button.clicked.connect(self.start)
        row.addWidget(self.start_button)
        self.restart_button = QPushButton("Reiniciar")
        self.restart_button.setToolTip("Cierra la shell y abre una nueva en la carpeta del proyecto")
        self.restart_button.clicked.connect(self.restart)
        row.addWidget(self.restart_button)
        layout.addLayout(row)

        tell = QHBoxLayout()
        tell.setSpacing(12)
        self.tell_check = QCheckBox("Avisar al agente al terminar")
        self.tell_check.setChecked(True)
        self.tell_check.setToolTip(
            "Cuando termine un comando tuyo, la conversación abierta recibe el comando, el código de salida y cuánto tardó.\n"
            "Si el agente está trabajando le llega en su siguiente paso; si está parado, empieza un turno.\n"
            "No avisa de cd, ls, pwd, clear, history ni exit. Lo que te pidió el agente siempre se le avisa.")
        self.output_check = QCheckBox("con la salida")
        self.output_check.setToolTip("Manda también lo que imprimió, con claves y tarjetas tapadas. "
                                     "En lo que te pidió el agente la salida siempre va.")
        for check in (self.tell_check, self.output_check):
            check.toggled.connect(lambda _on: (self._sync_tell(), self.options_changed.emit(
                {"terminal_tell": self.tell_check.isChecked(), "terminal_output": self.output_check.isChecked()})))
            tell.addWidget(check)
        tell.addStretch(1)
        layout.addLayout(tell)

        # The tty says when a program stops echoing; nobody announces it, so look while one runs.
        self._watch = QTimer(self)
        self._watch.setInterval(120)
        self._watch.timeout.connect(self._sync_input)
        self._sync_shell_buttons()
        self._sync_tell()

    def set_options(self, tell: bool, output: bool) -> None:
        for check, value in ((self.tell_check, tell), (self.output_check, output)):
            check.blockSignals(True)
            check.setChecked(bool(value))
            check.blockSignals(False)
        self._sync_tell()

    def _sync_tell(self) -> None:
        self.output_check.setEnabled(self.tell_check.isChecked())

    # --- what the agent asks for ------------------------------------------

    def request(self, request: dict) -> str:
        """From the agent's thread. Returns why not, or an empty string."""
        if len(self._requests) >= terminal_watch.MAX_REQUESTS:
            return f"Ya hay {len(self._requests)} comandos esperando a la persona; espera a que atienda alguno."
        if any(r["command"] == request["command"] and r["conversation"] == request["conversation"] for r in self._requests):
            return "Ese mismo comando ya está esperando a la persona. No lo repitas."
        self._requests.append(request)
        self.request_arrived.emit(request)
        return ""

    def _add_request(self, _request) -> None:
        self.ensure_started()
        self._sync_requests()

    def _sync_requests(self) -> None:
        current = self._requests[0] if self._requests else None
        running = bool(self._tracker and self._tracker.running and self._tracker.running.context.get("request") is current and current)
        self.request_strip.show_request(
            current, "running" if running else "placed" if current is not None and self._placed is current else "new", len(self._requests))

    def _place_request(self, request) -> None:
        if request is None or request not in self._requests:
            return
        if self.is_busy():
            self.cwd_label.setText("Espera a que termine lo que está corriendo y vuelve a ponerlo.")
            return
        self.input.setText(request["command"])
        self._placed = request
        self.input.setFocus()
        self._sync_requests()

    def _box_changed(self, text: str) -> None:
        if self._placed is not None and not text and not self._sending:
            self._placed = None         # emptied the box: what comes next is not the request
            self._sync_requests()

    _sending = False

    def _refuse_request(self, request) -> None:
        if request in self._requests:
            self._requests.remove(request)
            if self._placed is request:
                self._placed = None
                self.input.clear()
            self._tell(request["conversation"], request["workspace"], terminal_watch.refusal(request), True)
        self._sync_requests()

    def _tell(self, session, workspace, text, asked) -> None:
        self.agent_notice.emit({"session": session, "workspace": workspace, "text": text, "asked": asked})

    def _command_done(self, command) -> None:
        request, target = command.context.get("request"), command.context.get("target")
        if request in self._requests:
            self._requests.remove(request)
        mark = "✓" if command.exit_code == 0 else "✗"
        line = f"{mark} Terminó con código {command.exit_code} en {terminal_watch._duration(command.seconds)}"
        if request is not None:
            session, workspace, output = request["conversation"], request["workspace"], True
        elif target and command.context.get("tell") and terminal_watch.worth_telling(command.text):
            session, workspace, output = *target, command.context.get("output", False)
        else:
            self.cwd_label.setText(line)
            self._sync_requests()
            return
        self.cwd_label.setText(line + " · avisado al agente" + (" con la salida" if output else ""))
        self._sync_requests()

        def work():     # ISyWatch writes the receipt: never on the thread that paints
            text = terminal_watch.notice(command, request=request, with_output=output)
            try:
                self._tell(session, workspace, text, request is not None)
            except RuntimeError:
                pass    # the window closed meanwhile
        threading.Thread(target=work, daemon=True).start()

    # --- passwords ----------------------------------------------------------

    def is_busy(self) -> bool:
        """A command is running: whoever closes or switches the shell would kill it."""
        return bool(self._tracker and self._tracker.running)

    def in_use(self) -> bool:
        """The person is in the middle of something here; nobody should cover the panel."""
        return self.is_busy() or bool(self._requests) or bool(self.input.text()) or self._secret

    def _last_line(self) -> str:
        return self.output.document().lastBlock().text()[-200:]

    def _sync_input(self) -> None:
        secret = self._pty is not None and self._pty.hides_typing(self._last_line())
        if secret != self._secret:
            self._secret = secret
            if not secret:
                self.input.setText("")      # not clear(): that one can be undone back into view
            self.input.setEchoMode(QLineEdit.EchoMode.Password if secret else QLineEdit.EchoMode.Normal)
            self.input.setProperty("secret", secret)
            theme.repolish(self.input)
        busy = self.is_busy()
        self.input.setPlaceholderText(_ASK_SECRET if secret else _ASK_PROGRAM if busy else _ASK)
        if busy or secret:
            self._watch.start()
        else:
            self._watch.stop()

    def _sync_shell_buttons(self) -> None:
        running = self.is_running()
        self.start_button.setVisible(not running)
        self.restart_button.setVisible(running)
        self.interrupt_button.setEnabled(running)

    # --- state / geometry helpers --------------------------------------

    def is_running(self) -> bool:
        if self._pty is not None and self._pty.is_running():
            return True
        if self._process is not None and self._process.state() == QProcess.ProcessState.Running:
            return True
        return False

    def _terminal_dimensions(self) -> tuple[int, int]:
        fm = self.output.fontMetrics()
        char_w = max(1, fm.horizontalAdvance("M"))
        char_h = max(1, fm.lineSpacing())
        vp = self.output.viewport()
        cols = max(40, vp.width() // char_w) if vp and vp.width() > 0 else 80
        rows = max(12, vp.height() // char_h) if vp and vp.height() > 0 else 24
        return rows, cols

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._pty is not None and self._pty.is_running():
            rows, cols = self._terminal_dimensions()
            self._pty.resize(rows, cols)

    # --- lifecycle -----------------------------------------------------

    def ensure_started(self) -> None:
        self.cwd_label.setText(f"Directorio de trabajo: {self.controller.working_dir}")
        if not self.is_running():
            self.start()

    def on_workspace_changed(self) -> None:
        self.cwd_label.setText(f"Directorio de trabajo: {self.controller.working_dir}")
        if self.is_busy():
            self.cwd_label.setText("Sigue corriendo un comando de la carpeta anterior; pulsa Reiniciar para pasar a esta.")
        elif self.is_running():
            self.restart()

    def restart(self) -> None:
        self.shutdown()
        self.start()

    def shutdown(self) -> None:
        """Stop the PTY notifier/shell or fallback QProcess safely (idempotent)."""
        self._detach_notifier()
        if self._pty is not None:
            pty_shell = self._pty
            self._pty = None
            try:
                pty_shell.close(timeout=1.0)
            except Exception:
                pass
        if self._process is not None:
            proc = self._process
            self._process = None
            try:
                if proc.state() == QProcess.ProcessState.Running:
                    proc.kill()
                    proc.waitForFinished(1000)
            except RuntimeError:
                pass
        self._ansi_buffer = ""
        self._ansi_format = QTextCharFormat()
        self._shell_gone()

    def _shell_gone(self) -> None:
        """The shell closed: a running request never finished, so it goes back to waiting."""
        self._tracker = None
        self._placed = None
        self._sync_input()
        self._sync_requests()

    def _detach_notifier(self) -> None:
        notifier = self._notifier
        self._notifier = None
        if notifier is not None:
            try:
                notifier.setEnabled(False)
                notifier.activated.disconnect(self._on_pty_readable)
            except (RuntimeError, TypeError):
                pass
            notifier.deleteLater()

    def closeEvent(self, event) -> None:
        self.shutdown()
        super().closeEvent(event)

    def start(self) -> None:
        if self.is_running():
            return
        self._ansi_buffer = ""
        self._ansi_format = QTextCharFormat()
        self.cwd_label.setText(f"Directorio de trabajo: {self.controller.working_dir}")

        if pty_is_supported():
            rows, cols = self._terminal_dimensions()
            try:
                argv, env, nonce = terminal_watch.prepare_shell(default_shell(), dict(os.environ))
                shell = PtyShell(argv, cwd=self.controller.working_dir, env=env, rows=rows, cols=cols)
                shell.start()
            except PtyShellError:
                self._start_qprocess()
                return
            self._pty = shell
            self._tracker = terminal_watch.CommandTracker(nonce) if nonce else None
            notifier = QSocketNotifier(shell.fd, QSocketNotifier.Type.Read, self)
            notifier.activated.connect(self._on_pty_readable)
            notifier.setEnabled(True)
            self._notifier = notifier
            self._announce_start(shell._argv[0])
            return

        self._start_qprocess()

    def _start_qprocess(self) -> None:
        self._process = QProcess(self)
        self._process.setWorkingDirectory(str(self.controller.working_dir))
        self._process.readyReadStandardOutput.connect(self._read_output)
        self._process.readyReadStandardError.connect(self._read_error)
        self._process.finished.connect(
            lambda _code, _status: (self.output.appendPlainText("\n[la shell terminó]"), self._sync_shell_buttons()))
        shell = "powershell.exe" if sys.platform == "win32" else "bash"
        self._process.start(shell, ["-NoLogo"] if shell == "powershell.exe" else [])
        self._announce_start(shell)

    def _announce_start(self, shell_name: str) -> None:
        # The banner is its own block; the shell prompt must start on a fresh line.
        self.output.appendPlainText(f"── {Path(str(shell_name)).name} iniciada en {self.controller.working_dir} ──")
        self.output.appendPlainText("")
        self._sync_shell_buttons()

    # --- input, history & interrupt ------------------------------------

    def _record_history(self, command: str) -> None:
        text = command.strip()
        if not text:
            return
        if not self._history or self._history[-1] != text:
            self._history.append(text)
            if len(self._history) > MAX_HISTORY:
                del self._history[:-MAX_HISTORY]
        self._history_index = -1
        self._history_draft = ""

    def history_up(self) -> None:
        if not self._history:
            return
        if self._history_index == -1:
            self._history_draft = self.input.text()
            self._history_index = len(self._history) - 1
        elif self._history_index > 0:
            self._history_index -= 1
        self.input.setText(self._history[self._history_index])
        self.input.end(False)

    def history_down(self) -> None:
        if self._history_index == -1:
            return
        if self._history_index < len(self._history) - 1:
            self._history_index += 1
            self.input.setText(self._history[self._history_index])
        else:
            self._history_index = -1
            self.input.setText(self._history_draft)
        self.input.end(False)

    def clear_output(self) -> None:
        self.output.clear()

    def send_interrupt(self) -> bool:
        """Deliver SIGINT (Ctrl+C) to the foreground process group."""
        if self._pty is not None and self._pty.is_running():
            ok = self._pty.send_interrupt()
            if not ok:
                self._pty.write(b"\x03")
            return ok
        if self._process is not None and self._process.state() == QProcess.ProcessState.Running:
            self._process.write(b"\x03")
            return True
        return False

    def eventFilter(self, obj, event) -> bool:
        if event.type() == QEvent.Type.KeyPress:
            key = event.key()
            mods = event.modifiers()
            if obj is self.input:
                if key == Qt.Key.Key_Up:
                    self.history_up()
                    return True
                if key == Qt.Key.Key_Down:
                    self.history_down()
                    return True
                if key == Qt.Key.Key_C and (mods & Qt.KeyboardModifier.ControlModifier) and not self.input.hasSelectedText():
                    self.send_interrupt()
                    return True
                if key == Qt.Key.Key_L and (mods & Qt.KeyboardModifier.ControlModifier):
                    self.clear_output()
                    return True
            elif obj is self.output:
                if key == Qt.Key.Key_C and (mods & Qt.KeyboardModifier.ControlModifier) and not self.output.textCursor().hasSelection():
                    self.send_interrupt()
                    return True
                if key == Qt.Key.Key_L and (mods & Qt.KeyboardModifier.ControlModifier):
                    self.clear_output()
                    return True
        return super().eventFilter(obj, event)

    def _send(self) -> None:
        if not self.is_running():
            self.output.appendPlainText("La shell no está activa; pulsa «Iniciar shell».")
            return
        if self._pty is not None and self._pty.is_running():
            self._sync_input()
            secret, line = self._secret, self.input.text()
            self._sending = True
            self.input.setText("") if secret else self.input.clear()
            self._sending = False
            if not secret:
                is_command = True
                if self._tracker is not None:
                    is_command = self._tracker.submit(line, {
                        "request": self._placed, "target": self.conversation_provider(),
                        "tell": self.tell_check.isChecked(), "output": self.output_check.isChecked()} if line.strip() else {})
                    if is_command and line.strip():
                        self._placed = None
                if is_command:
                    self._record_history(line)
            self._pty.writeline(line)
            return
        command = self.input.text()
        self.input.clear()
        self._record_history(command)
        if self._process is not None and self._process.state() == QProcess.ProcessState.Running:
            self.output.appendPlainText(f"> {command}")
            self._process.write((command + "\n").encode("utf-8"))

    # --- PTY & QProcess output + ANSI SGR rendering --------------------

    def _on_pty_readable(self, _fd: int = 0) -> None:
        if self._pty is None:
            return
        data = self._pty.read_text()
        if data:
            done = []
            if self._tracker is not None:
                data, done = self._tracker.feed(data)
            self.append_ansi(data)
            for command in done:
                self._command_done(command)
            self._sync_input()
            if self._tracker is not None and self._tracker.running:
                self._sync_requests()
        elif data is None:
            # Flush any trailing buffered text before closing
            if self._ansi_buffer:
                leftover = self._ansi_buffer
                self._ansi_buffer = ""
                self._insert_plain(leftover)
            self._detach_notifier()
            pty_shell = self._pty
            self._pty = None
            try:
                pty_shell.close(timeout=0.2)
            except Exception:
                pass
            self.output.appendPlainText("\n[la shell terminó]")
            self._shell_gone()
            self._sync_shell_buttons()

    def append_ansi(self, text: str) -> None:
        """Parse ANSI SGR colors, clear-screen, OSC, CR/BS and render into output."""
        if not text:
            return
        combined = self._ansi_buffer + text
        self._ansi_buffer = ""

        # Hold back any incomplete ESC sequence at the tail for the next read chunk
        tail = _INCOMPLETE_ESC_RE.search(combined)
        if tail is not None:
            self._ansi_buffer = combined[tail.start():]
            combined = combined[:tail.start()]

        pos = 0
        for match in _ANSI_TOKEN_RE.finditer(combined):
            if match.start() > pos:
                self._insert_plain(combined[pos:match.start()])
            seq = match.group(0)
            self._handle_escape_sequence(seq)
            pos = match.end()
        if pos < len(combined):
            self._insert_plain(combined[pos:])

        bar = self.output.verticalScrollBar()
        if bar is not None:
            bar.setValue(bar.maximum())

    def _handle_escape_sequence(self, seq: str) -> None:
        if seq == "\x1bc":
            self.output.clear()
            self._ansi_format = QTextCharFormat()
            return
        if seq.startswith("\x1b]"):
            # OSC (e.g. window title) — ignore cleanly
            return
        if seq.startswith("\x1b["):
            final = seq[-1]
            params = seq[2:-1]
            if final == "m":
                self._ansi_format = _apply_sgr_codes(self._ansi_format, params)
            elif final == "J" and params in ("2", "3"):
                self.output.clear()
            elif final == "K" and params in ("", "0", "2"):
                # Erase to end of line / whole line
                if params == "2":
                    cursor = self.output.textCursor()
                    cursor.movePosition(QTextCursor.MoveOperation.End)
                    cursor.select(QTextCursor.SelectionType.BlockUnderCursor)
                    cursor.removeSelectedText()

    def _insert_plain(self, segment: str) -> None:
        if not segment:
            return
        # Normalize CRLF to LF, strip BEL (\x07)
        segment = segment.replace("\r\n", "\n").replace("\x07", "")
        cursor = self.output.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        buf: list[str] = []

        def flush():
            if buf:
                cursor.insertText("".join(buf), self._ansi_format)
                buf.clear()

        for ch in segment:
            if ch == "\x08":  # Backspace
                flush()
                if cursor.positionInBlock() > 0:
                    cursor.deletePreviousChar()
            elif ch == "\r":  # Carriage return without LF -> overwrite current line
                flush()
                cursor.movePosition(QTextCursor.MoveOperation.StartOfBlock, QTextCursor.MoveMode.KeepAnchor)
                cursor.removeSelectedText()
            else:
                buf.append(ch)
        flush()
        self.output.setTextCursor(cursor)

    def _read_output(self) -> None:
        if self._process is None:
            return
        data = bytes(self._process.readAllStandardOutput()).decode("utf-8", "replace")
        self.append_ansi(data)

    def _read_error(self) -> None:
        if self._process is None:
            return
        data = bytes(self._process.readAllStandardError()).decode("utf-8", "replace")
        self.append_ansi(data)
