"""Native ISyMCP Hub Control Panel: MCP servers, Skills, and ISyCo Connectors."""

from __future__ import annotations

from .. import theme
import json
import os
import shutil
import socket
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QProcess, QProcessEnvironment, QTimer, Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTabWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ui.widgets import enable_on_selection, format_command, mono_font
from ..background import ask


def _mcp_config_path() -> Path:
    from core.isymcp_hub_client import mcp_config_path
    return mcp_config_path()


def _skill_search_dirs(working_dir: Path | None) -> list[Path]:
    dirs: list[Path] = []
    if working_dir is not None:
        dirs.append(Path(working_dir) / ".agents" / "skills")
    dirs.extend([
        Path.home() / ".agents" / "skills",
        Path.home() / "Development" / "ISyCo" / ".agents" / "skills",
    ])
    seen: set[str] = set()
    unique: list[Path] = []
    for d in dirs:
        key = str(d.resolve()) if d.exists() else str(d)
        if key not in seen and d.is_dir():
            seen.add(key)
            unique.append(d)
    return unique


class AddMcpServerDialog(QDialog):
    """Dialog to add an MCP server entry to ~/.config/isycode/mcp.json."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Añadir servidor MCP")
        self.resize(480, 260)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("ej. isymcp-hub")
        self.cmd_edit = QLineEdit()
        self.cmd_edit.setPlaceholderText("ej. /home/danny/.local/bin/isymcp o npx")
        self.args_edit = QLineEdit()
        self.args_edit.setPlaceholderText('ej. ["--stdio"] (lista JSON opcional)')
        self.url_edit = QLineEdit()
        self.url_edit.setPlaceholderText("ej. http://127.0.0.1:8798/mcp (opcional si es HTTP)")
        form.addRow("Nombre:", self.name_edit)
        form.addRow("Comando:", self.cmd_edit)
        form.addRow("Argumentos:", self.args_edit)
        form.addRow("URL HTTP:", self.url_edit)
        layout.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel | QDialogButtonBox.StandardButton.Ok)
        buttons.accepted.connect(self._validate)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.entry: tuple[str, dict] | None = None

    def _validate(self) -> None:
        name = self.name_edit.text().strip()
        cmd = self.cmd_edit.text().strip()
        url = self.url_edit.text().strip()
        if not name or (not cmd and not url):
            QMessageBox.warning(self, "Datos requeridos", "Indica un nombre y al menos un comando o URL HTTP.")
            return
        spec: dict = {}
        if url:
            spec["url"] = url
        if cmd:
            spec["command"] = cmd
            raw_args = self.args_edit.text().strip()
            if raw_args:
                try:
                    parsed = json.loads(raw_args)
                    if not isinstance(parsed, list):
                        raise ValueError("Debe ser lista JSON")
                    spec["args"] = [str(a) for a in parsed]
                except Exception as exc:
                    QMessageBox.warning(self, "Argumentos inválidos", f"Formato JSON inválido: {exc}")
                    return
        self.entry = (name, spec)
        self.accept()


class AddSkillDialog(QDialog):
    """Dialog to scaffold a new SKILL.md inside <project>/.agents/skills/<name>/."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Crear nueva Skill")
        self.resize(480, 240)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("ej. code-review-isyco")
        self.desc_edit = QLineEdit()
        self.desc_edit.setPlaceholderText("Qué hace esta skill y cuándo activarla")
        form.addRow("Nombre (slug):", self.name_edit)
        form.addRow("Descripción:", self.desc_edit)
        layout.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel | QDialogButtonBox.StandardButton.Ok)
        buttons.accepted.connect(self._validate)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.result_data: tuple[str, str] | None = None

    def _validate(self) -> None:
        import re
        slug = self.name_edit.text().strip().lower().replace(" ", "-")
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", slug):
            QMessageBox.warning(self, "Nombre inválido", "Usa letras minúsculas, números, guiones o guiones bajos.")
            return
        self.result_data = (slug, self.desc_edit.text().strip() or "Skill personalizada para ISyCode IDE.")
        self.accept()


class ISyMCPControlPanel(QWidget):
    """Unified control center for ISyMCP Hub, MCP servers, Skills, and ISyCo Connectors."""

    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.controller = controller
        self._mcp_parse_error: str | None = None
        self._last_mcp_backup: Path | None = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(12)

        hdr = QHBoxLayout()
        title_box = QVBoxLayout()
        title = QLabel("ISyMCP Hub")
        title.setObjectName("pageTitle")
        title_box.addWidget(title)
        sub = QLabel("Los cambios en servidores, skills, hooks y memoria requieren tu aprobación y dejan un recibo.")
        sub.setWordWrap(True)
        sub.setObjectName("pageSubtitle")
        title_box.addWidget(sub)
        hdr.addLayout(title_box, 1)

        self.hub_badge = QLabel("Hub :8798 · sin comprobar")
        theme.set_role(self.hub_badge, "pill", "idle")
        hdr.addWidget(self.hub_badge, 0, Qt.AlignmentFlag.AlignVCenter)

        self.web_btn = QPushButton("Abrir Hub :8798")
        self.web_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl("http://127.0.0.1:8798")))
        hdr.addWidget(self.web_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        self.refresh_btn = QPushButton("Comprobar todo")
        self.refresh_btn.setProperty("variant", "primary")
        self.refresh_btn.clicked.connect(self.refresh_all)
        hdr.addWidget(self.refresh_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(hdr)

        controls = QHBoxLayout()
        self.start_panel = QPushButton("Iniciar Hub")
        self.start_tunnel = QPushButton("Conectar túnel")
        self.cli_status = QLabel()
        self.cli_status.setWordWrap(True)
        theme.set_role(self.cli_status, "muted")
        for button, target in ((self.start_panel, "panel"), (self.start_tunnel, "tunnel")):
            controls.addWidget(button)
            button.clicked.connect(lambda checked=False, name=target: self._start_cli(name))
        self.start_panel.setToolTip("isymcp panel start · panel local en 127.0.0.1:8798")
        self.start_tunnel.setToolTip("isymcp tunnel connect · usa el perfil configurado en la CLI")
        controls.addWidget(self.cli_status, 1)
        layout.addLayout(controls)
        self._cli = QProcess(self)
        self._cli.setWorkingDirectory(str(Path.home()))
        self._cli.setStandardErrorFile(QProcess.nullDevice())
        self._cli.finished.connect(self._cli_finished)
        self._cli.errorOccurred.connect(self._cli_error)
        self._deadline = QTimer(self, singleShot=True, interval=45000)
        self._deadline.timeout.connect(self._cli.kill)
        self._step = ""

        self.tabs = QTabWidget()

        # --- Tab 1: MCP Servers ---
        mcp_page = QWidget()
        m_lay = QVBoxLayout(mcp_page)
        m_lay.setContentsMargins(8, 8, 8, 8)
        m_lay.setSpacing(8)
        m_top = QHBoxLayout()
        self.mcp_path_label = QLabel("")
        theme.set_role(self.mcp_path_label, "muted")
        self.mcp_path_label.setWordWrap(True)
        self.mcp_path_label.setTextFormat(Qt.TextFormat.PlainText)
        self.mcp_path_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        m_lay.addWidget(self.mcp_path_label)
        m_top.addStretch(1)
        add_mcp_btn = QPushButton("Añadir servidor")
        add_mcp_btn.setProperty("variant", "primary")
        add_mcp_btn.clicked.connect(self._add_mcp_server)
        m_top.addWidget(add_mcp_btn)
        self.del_mcp_btn = del_mcp_btn = QPushButton("Eliminar")
        del_mcp_btn.setProperty("variant", "danger")
        del_mcp_btn.setToolTip("Quita el servidor seleccionado de mcp.json (se guarda copia .bak)")
        del_mcp_btn.clicked.connect(self._remove_mcp_server)
        m_top.insertWidget(1, del_mcp_btn)
        self.mcp_discover_btn = QPushButton("Descubrir tools")
        self.mcp_discover_btn.clicked.connect(self._discover_mcp_tools)
        m_top.addWidget(self.mcp_discover_btn)
        self.mcp_toggle_btn = QPushButton("Activar/Desactivar")
        self.mcp_toggle_btn.clicked.connect(self._toggle_mcp_server)
        m_top.addWidget(self.mcp_toggle_btn)
        self.mcp_permission_btn = QPushButton("Permiso: ask/deny")
        self.mcp_permission_btn.setToolTip("deny bloquea isymcp(usar/cadena) para este servidor en este workspace")
        self.mcp_permission_btn.clicked.connect(self._toggle_mcp_permission)
        m_top.addWidget(self.mcp_permission_btn)
        m_lay.addLayout(m_top)

        self.mcp_warning_banner = QLabel("")
        self.mcp_warning_banner.setObjectName("mcpWarningBanner")
        self.mcp_warning_banner.setWordWrap(True)
        theme.set_role(self.mcp_warning_banner, "warningBanner")
        self.mcp_warning_banner.hide()
        m_lay.addWidget(self.mcp_warning_banner)

        self.mcp_table = theme.data_table(0, 6, "Este proyecto todavía no tiene servidores MCP propios. Los de ISyMCP ya funcionan sin agregarlos aquí.")
        self.mcp_table.setHorizontalHeaderLabels(["Servidor", "Transporte", "Comando / URL", "Estado", "Permiso", "Tools"])
        self.mcp_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.mcp_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        mhdr = self.mcp_table.horizontalHeader()
        mhdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        mhdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        mhdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        mhdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        mhdr.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        mhdr.setSectionResizeMode(5, QHeaderView.ResizeMode.ResizeToContents)
        self.mcp_table.setAlternatingRowColors(True)
        self.mcp_table.setShowGrid(False)
        m_split = QSplitter(Qt.Orientation.Vertical)
        m_split.addWidget(self.mcp_table)
        self.mcp_tools_preview = QPlainTextEdit()
        self.mcp_tools_preview.setReadOnly(True)
        theme.set_role(self.mcp_tools_preview, "mono")
        self.mcp_tools_preview.setPlaceholderText("Selecciona un servidor y pulsa Descubrir tools. Pedirá aprobación: puede arrancar el servidor y consume contexto.")
        m_split.addWidget(self.mcp_tools_preview)
        m_split.setSizes([420, 180])
        m_lay.addWidget(m_split, stretch=1)
        enable_on_selection(self.mcp_table, del_mcp_btn)
        self.tabs.addTab(mcp_page, "Servidores MCP")

        # --- Tab 2: Skills ---
        skills_page = QWidget()
        sk_lay = QVBoxLayout(skills_page)
        sk_lay.setContentsMargins(8, 8, 8, 8)
        sk_lay.setSpacing(8)
        sk_top = QHBoxLayout()
        self.skill_search = QLineEdit()
        self.skill_search.setPlaceholderText("Buscar skill por nombre o descripción…")
        self.skill_search.textChanged.connect(self._filter_skills)
        sk_top.addWidget(self.skill_search, 1)
        self.skills_count = QLabel("0 skills")
        theme.set_role(self.skills_count, "muted")
        sk_top.addWidget(self.skills_count)
        add_skill_btn = QPushButton("Nueva skill")
        add_skill_btn.setProperty("variant", "primary")
        add_skill_btn.clicked.connect(self._add_skill)
        sk_top.addWidget(add_skill_btn)
        self.skill_toggle_btn = QPushButton("Activar/Desactivar")
        self.skill_toggle_btn.setToolTip("Las skills activas entran al system prompt del siguiente turno (máx. 8, sin autoridad nueva)")
        self.skill_toggle_btn.clicked.connect(self._toggle_skill)
        sk_top.addWidget(self.skill_toggle_btn)
        sk_lay.addLayout(sk_top)

        sk_split = QSplitter(Qt.Orientation.Horizontal)
        self.skills_table = theme.data_table(0, 4, "No hay skills en este proyecto. Crea una y el agente la leerá cuando la actives.")
        self.skills_table.setHorizontalHeaderLabels(["Activa", "Skill", "Origen", "Descripción"])
        self.skills_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.skills_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        shdr = self.skills_table.horizontalHeader()
        shdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        shdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        shdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        shdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.skills_table.currentCellChanged.connect(lambda r, _c, _pr, _pc: self._inspect_skill(r))
        sk_split.addWidget(self.skills_table)

        self.skill_preview = QPlainTextEdit()
        self.skill_preview.setReadOnly(True)
        theme.set_role(self.skill_preview, "mono")
        self.skill_preview.setPlaceholderText("Selecciona una skill para ver sus instrucciones SKILL.md.")
        sk_split.addWidget(self.skill_preview)
        sk_split.setSizes([560, 440])
        sk_lay.addWidget(sk_split, stretch=1)
        self.tabs.addTab(skills_page, "Skills")

        # --- Tab 3: Hooks ---
        hooks_page = QWidget(); h_lay = QVBoxLayout(hooks_page)
        h_lay.setContentsMargins(8, 8, 8, 8); h_lay.setSpacing(8)
        h_top = QHBoxLayout()
        self.hooks_count = QLabel("0 hooks · ejecución automática en IDE: no; manual con aprobación")
        self.hooks_count.setWordWrap(True)
        theme.set_role(self.hooks_count, "muted"); h_top.addWidget(self.hooks_count, 1)
        self.hook_toggle_btn = QPushButton("Activar/Desactivar")
        self.hook_toggle_btn.clicked.connect(self._toggle_hook); h_top.addWidget(self.hook_toggle_btn)
        self.hook_run_btn = QPushButton("Ejecutar con aprobación")
        self.hook_run_btn.setProperty("variant", "primary")
        self.hook_run_btn.clicked.connect(self._run_hook); h_top.addWidget(self.hook_run_btn)
        h_lay.addLayout(h_top)
        self.hooks_table = theme.data_table(0, 5, "No hay hooks. Un hook es un comando que se corre a mano desde aquí, siempre con tu aprobación.")
        self.hooks_table.setHorizontalHeaderLabels(["Estado", "Evento", "Matcher", "Comando", "Fuente"])
        self.hooks_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.hooks_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        hhdr = self.hooks_table.horizontalHeader()
        for col in (0, 1, 2): hhdr.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        hhdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        hhdr.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        h_split = QSplitter(Qt.Orientation.Vertical); h_split.addWidget(self.hooks_table)
        self.hook_preview = QPlainTextEdit(); self.hook_preview.setReadOnly(True)
        theme.set_role(self.hook_preview, "mono")
        self.hook_preview.setPlaceholderText("Hooks de .isycode/hooks.json y settings de Claude. Nunca se ejecutan solos desde este panel.")
        h_split.addWidget(self.hook_preview); h_split.setSizes([420, 180])
        h_lay.addWidget(h_split, stretch=1)
        self.tabs.addTab(hooks_page, "Hooks")

        # --- Tab 4: Memoria ---
        mem_page = QWidget(); mem_lay = QVBoxLayout(mem_page)
        mem_lay.setContentsMargins(8, 8, 8, 8); mem_lay.setSpacing(8)
        mem_top = QHBoxLayout()
        self.memory_search = QLineEdit()
        self.memory_search.setPlaceholderText("Buscar en memoria .md (docs/agent/memory)…")
        self._memory_timer = QTimer(self, singleShot=True, interval=250)
        self._memory_timer.timeout.connect(self._refresh_memory)
        self.memory_search.textChanged.connect(lambda _t: self._memory_timer.start())
        mem_top.addWidget(self.memory_search, 1)
        self.memory_count = QLabel("0 archivos"); theme.set_role(self.memory_count, "muted")
        mem_top.addWidget(self.memory_count)
        self.memory_save_btn = QPushButton("Guardar con aprobación")
        self.memory_save_btn.setProperty("variant", "primary")
        self.memory_save_btn.clicked.connect(self._save_memory); mem_top.addWidget(self.memory_save_btn)
        mem_lay.addLayout(mem_top)
        mem_split = QSplitter(Qt.Orientation.Horizontal)
        self.memory_table = theme.data_table(0, 4, "No hay archivos de memoria en este proyecto.")
        self.memory_table.setHorizontalHeaderLabels(["Archivo", "Tamaño", "Raíz", "Snippet"])
        self.memory_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.memory_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        memhdr = self.memory_table.horizontalHeader()
        memhdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        memhdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        memhdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        memhdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.memory_table.currentCellChanged.connect(lambda r, _c, _pr, _pc: self._inspect_memory(r))
        mem_split.addWidget(self.memory_table)
        self.memory_editor = QPlainTextEdit(); theme.set_role(self.memory_editor, "mono")
        self.memory_editor.setPlaceholderText("Selecciona una memoria. Edición acotada a .md permitidos, sin secretos, con control de cambios.")
        mem_split.addWidget(self.memory_editor); mem_split.setSizes([560, 440])
        mem_lay.addWidget(mem_split, stretch=1)
        self._memory_current = None
        self.tabs.addTab(mem_page, "Memoria")

        # --- Tab 5: Connectors ---
        conn_page = QWidget()
        c_lay = QVBoxLayout(conn_page)
        c_lay.setContentsMargins(8, 8, 8, 8)
        c_lay.setSpacing(8)
        self.conn_summary = QLabel("Conectores locales y herramientas públicas de ISyCo")
        theme.set_role(self.conn_summary, "muted")
        c_lay.addWidget(self.conn_summary)
        self.conn_table = theme.data_table(0, 4)
        self.conn_table.setHorizontalHeaderLabels(["Conector", "Estado", "Ubicación / Puerto", "Descripción"])
        self.conn_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.conn_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        chdr = self.conn_table.horizontalHeader()
        chdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        chdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        chdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        chdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        c_lay.addWidget(self.conn_table, stretch=1)
        self.tabs.addTab(conn_page, "Conectores")

        layout.addWidget(self.tabs, stretch=1)
        self._skills_data: list[dict] = []
        self.refresh_all()

    @staticmethod
    def _port_open(port: int) -> bool:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.25):
                return True
        except OSError:
            return False

    @staticmethod
    def _find_bin(name: str) -> str:
        found = shutil.which(name)
        if found:
            return found
        for base in (Path.home() / ".local" / "bin", Path("/home/danny/.local/bin")):
            cand = base / name
            if cand.exists():
                return str(cand)
        return ""

    def _start_cli(self, target):
        if self._step:
            return
        binary = self._find_bin("isymcp")
        if not binary:
            self.cli_status.setText("No se encontró isymcp. Revisa la instalación de la CLI.")
            return
        env = QProcessEnvironment.systemEnvironment()
        bun = str(Path.home() / ".bun" / "bin")
        env.insert("PATH", bun + os.pathsep + env.value("PATH"))
        self._cli.setProcessEnvironment(env)
        self._cli.setProgram(binary)
        self.start_tunnel.setEnabled(False)
        self.start_panel.setEnabled(False)
        self._run_step(target)

    def _run_step(self, step):
        self._step = step
        args, label = {
            "panel": (["panel", "start"], "Iniciando el panel…"),
            "tunnel": (["tunnel", "connect"], "Conectando el túnel…"),
            "status": (["tunnel", "status"], "Comprobando el túnel…"),
        }[step]
        self.cli_status.setText(label)
        self._cli.setArguments(args)
        self._deadline.start()
        self._cli.start()

    def _cli_error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self._finish_cli("No se pudo ejecutar isymcp. Revisa la ruta y los permisos.")

    def _cli_finished(self, code, status):
        output = bytes(self._cli.readAllStandardOutput()).decode(errors="replace")
        if not self._deadline.isActive():
            self._finish_cli("La CLI tardó demasiado. Comprueba el estado antes de reintentar.")
        elif code or status != QProcess.ExitStatus.NormalExit:
            hint = "panel status" if self._step == "panel" else "tunnel doctor"
            self._finish_cli(f"Falló la CLI. Revisa isymcp {hint} en la terminal.")
        elif self._step == "tunnel":
            self._run_step("status")
        elif self._step == "status":
            ready = any(line.startswith("tunel ready=true ") for line in output.splitlines())
            self._finish_cli("Túnel conectado" if ready else "Túnel sin confirmar. Revisa isymcp tunnel status.")
        else:
            self._finish_cli("Panel activo" if self._port_open(8798) else "Panel sin confirmar. Pulsa Comprobar todo.")

    def _finish_cli(self, message):
        self._deadline.stop()
        self._step = ""
        self.cli_status.setText(message)
        self.start_tunnel.setEnabled(True)
        self.refresh_all()

    def refresh_all(self) -> None:
        hub_up = self._port_open(8798)
        mon_up = self._port_open(8799)
        self.start_panel.setEnabled(not hub_up and not self._step)
        if hub_up:
            self.hub_badge.setText("● Hub :8798 ACTIVO" + (" · Monitor :8799 ON" if mon_up else ""))
            theme.set_role(self.hub_badge, "pill", "ok")
        else:
            self.hub_badge.setText("○ Hub :8798 detenido" + (" · Monitor :8799 ON" if mon_up else ""))
            theme.set_role(self.hub_badge, "pill", "idle")
        self._refresh_mcp_servers()
        self._refresh_skills()
        self._refresh_hooks()
        self._refresh_memory()
        self._refresh_connectors(hub_up, mon_up)

    @staticmethod
    def _is_corrupted_json_file(cfg: Path) -> bool:
        if not cfg.is_file():
            return False
        try:
            parsed = json.loads(cfg.read_text(encoding="utf-8"))
            return not isinstance(parsed, dict)
        except Exception:
            return True

    def _backup_corrupted_mcp(self, cfg: Path) -> Path:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        backup = cfg.with_name(f"{cfg.name}.{stamp}.bak")
        shutil.copy2(cfg, backup)
        self._last_mcp_backup = backup
        return backup

    def _load_mcp_json(self) -> tuple[Path, dict | None]:
        cfg = _mcp_config_path()
        if not cfg.is_file():
            self._mcp_parse_error = None
            return cfg, {"mcpServers": {}}
        try:
            data = json.loads(cfg.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                self._mcp_parse_error = f"JSON inválido en {cfg}: se esperaba un objeto raíz."
                return cfg, None
            self._mcp_parse_error = None
            return cfg, data
        except Exception as exc:
            self._mcp_parse_error = f"JSON corrupto en {cfg}: {exc}"
            return cfg, None

    def _write_mcp_json(self, cfg: Path, data: dict) -> Path | None:
        backup: Path | None = None
        if cfg.is_file():
            backup = self._backup_corrupted_mcp(cfg)
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        self._mcp_parse_error = None
        return backup

    def _refresh_mcp_servers(self) -> None:
        cfg, data = self._load_mcp_json()
        if self._mcp_parse_error or data is None:
            self.mcp_warning_banner.setText(
                f"⚠ {self._mcp_parse_error}\n"
                "No se sobrescribirá automáticamente. Antes de escribir se creará una copia de respaldo (.bak)."
            )
            self.mcp_warning_banner.show()
            self.mcp_path_label.setText(f"Configuración MCP: {cfg} · error de formato JSON")
            self.mcp_table.setRowCount(0)
            return
        self.mcp_warning_banner.hide()
        servers = data.get("mcpServers") or data.get("servers") or {}
        if not isinstance(servers, dict):
            servers = {}
        self.mcp_path_label.setText(f"Configuración MCP: {cfg} · {len(servers)} servidor(es)")
        self.mcp_table.setRowCount(len(servers))
        for idx, (name, spec) in enumerate(sorted(servers.items())):
            if not isinstance(spec, dict):
                spec = {}
            transport = "HTTP/SSE" if spec.get("url") else "stdio"
            from core.managers import mcp_permission, sanitized_mcp_target
            target = sanitized_mcp_target(spec)
            disabled = bool(spec.get("disabled"))
            self.mcp_table.setItem(idx, 0, QTableWidgetItem(name))
            self.mcp_table.setItem(idx, 1, QTableWidgetItem(transport))
            target_item = QTableWidgetItem(target)
            target_item.setFont(mono_font(10))
            target_item.setToolTip(target)
            self.mcp_table.setItem(idx, 2, target_item)
            state_item = QTableWidgetItem("○ Desactivado" if disabled else "● Registrado")
            state_item.setForeground(QColor(theme.TEXT_FAINT if disabled else theme.OK))
            self.mcp_table.setItem(idx, 3, state_item)
            perm = mcp_permission(self.controller.working_dir, name)
            perm_item = QTableWidgetItem("[!] deny" if perm == "deny" else "[?] ask")
            perm_item.setForeground(QColor(theme.ERR if perm == "deny" else theme.OK))
            self.mcp_table.setItem(idx, 4, perm_item)
            tools_item = QTableWidgetItem(str(getattr(self, "_mcp_tool_counts", {}).get(name, "sin descubrir")))
            self.mcp_table.setItem(idx, 5, tools_item)
            self.mcp_table.item(idx, 0).setData(Qt.ItemDataRole.UserRole, {"name": name, "disabled": disabled, "permission": perm})

    def _add_mcp_server(self) -> None:
        dlg = AddMcpServerDialog(self)
        if dlg.exec() != QDialog.DialogCode.Accepted or not dlg.entry:
            return
        name, spec = dlg.entry
        cfg, data = self._load_mcp_json()
        if data is None:
            data = {"mcpServers": {}}
        servers = data.setdefault("mcpServers", {})
        if not isinstance(servers, dict):
            servers = {}
            data["mcpServers"] = servers
        servers[name] = spec
        self._write_mcp_json(cfg, data)
        self._refresh_mcp_servers()

    def _remove_mcp_server(self) -> None:
        row = self.mcp_table.currentRow()
        if row < 0:
            return
        name = self.mcp_table.item(row, 0).text()
        if not self._approve("Eliminar servidor MCP", f"Quitar '{name}' de mcp.json. Se guarda copia .bak y recibo."):
            return
        cfg, data = self._load_mcp_json()
        if data is None:
            return
        servers = data.get("mcpServers") or data.get("servers")
        if isinstance(servers, dict) and name in servers:
            del servers[name]
            self._write_mcp_json(cfg, data)
            self._receipt("mcp", "remove-server", name)
            self._refresh_mcp_servers()

    def _refresh_skills(self) -> None:
        from core.managers import list_skills
        try:
            self._skills_data = list_skills(self.controller.working_dir)
        except Exception:
            self._skills_data = []
        self._filter_skills(self.skill_search.text())

    def _filter_skills(self, query: str) -> None:
        q = query.strip().casefold()
        filtered = [s for s in self._skills_data if not q or q in s["name"].casefold() or q in s["desc"].casefold()]
        active = sum(1 for s in self._skills_data if s.get("active"))
        self.skills_count.setText(f"{len(filtered)} / {len(self._skills_data)} skills · {active} activas")
        self.skills_table.setRowCount(len(filtered))
        for idx, s in enumerate(filtered):
            state = QTableWidgetItem("[x] activa" if s.get("active") else "[ ]")
            state.setForeground(QColor(theme.OK if s.get("active") else theme.TEXT_FAINT))
            self.skills_table.setItem(idx, 0, state)
            item = QTableWidgetItem(s["name"]); item.setData(Qt.ItemDataRole.UserRole, s)
            self.skills_table.setItem(idx, 1, item)
            self.skills_table.setItem(idx, 2, QTableWidgetItem(Path(s["origin"]).parent.parent.name or s["origin"]))
            self.skills_table.setItem(idx, 3, QTableWidgetItem(s["desc"]))

    def _inspect_skill(self, row: int) -> None:
        if row < 0:
            return
        item = self.skills_table.item(row, 1)
        if item is None:
            return
        data = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(data, dict):
            self.skill_preview.setPlainText(f"# {data['path']}\n\n{data['content']}")

    def _add_skill(self) -> None:
        dlg = AddSkillDialog(self)
        if dlg.exec() != QDialog.DialogCode.Accepted or not dlg.result_data:
            return
        slug, desc = dlg.result_data
        target = self.controller.working_dir / ".agents" / "skills" / slug / "SKILL.md"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            f"---\nname: {slug}\ndescription: {desc}\n---\n\n# {slug}\n\n{desc}\n",
            encoding="utf-8",
        )
        self._receipt("skills", "create", slug)
        self._refresh_skills()

    # ---------------------------------------------------------- managers
    def select_tab(self, name: str) -> None:
        wanted = {"mcp": 0, "skills": 1, "hooks": 2, "memoria": 3, "memory": 3}.get(name, 0)
        self.tabs.setCurrentIndex(wanted)
        self.refresh_all()

    def _approve(self, title, body) -> bool:
        return QMessageBox.question(self, title, body, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel, QMessageBox.StandardButton.Cancel) == QMessageBox.StandardButton.Yes

    def _receipt(self, manager, action, target, result="approved"):
        from core.managers import append_receipt
        try:
            return append_receipt(self.controller.working_dir, manager=manager, action=action, target=target, result=result)
        except Exception as exc:
            QMessageBox.warning(self, "Recibo", f"La acción quedó sin recibo: {exc}")
            return None

    def _selected_mcp(self):
        row = self.mcp_table.currentRow()
        item = self.mcp_table.item(row, 0) if row >= 0 else None
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def _toggle_mcp_server(self):
        selected = self._selected_mcp()
        if not selected:
            return
        name, disabled = selected["name"], bool(selected["disabled"])
        verb = "Activar" if disabled else "Desactivar"
        if not self._approve(f"{verb} servidor MCP", f"{verb} '{name}' en mcp.json. Se guarda copia .bak y recibo; no se arranca nada."):
            return
        cfg, data = self._load_mcp_json()
        servers = (data or {}).get("mcpServers") or (data or {}).get("servers") or {}
        if name not in servers or not isinstance(servers[name], dict):
            return
        servers[name]["disabled"] = not disabled
        self._write_mcp_json(cfg, data)
        self._receipt("mcp", "enable-server" if disabled else "disable-server", name)
        self._refresh_mcp_servers()

    def _toggle_mcp_permission(self):
        selected = self._selected_mcp()
        if not selected:
            return
        from core.managers import set_mcp_permission
        name = selected["name"]
        new_perm = "ask" if selected.get("permission") == "deny" else "deny"
        body = (f"Permiso de '{name}' -> {new_perm} en este workspace. " + ("deny bloquea isymcp(usar/cadena) para ese servidor." if new_perm == "deny" else "ask vuelve a pedir aprobación por llamada mutante."))
        if not self._approve("Permiso MCP", body):
            return
        try:
            set_mcp_permission(self.controller.working_dir, name, new_perm)
        except Exception as exc:
            QMessageBox.warning(self, "Permiso MCP", str(exc)); return
        self._refresh_mcp_servers()

    def _discover_mcp_tools(self):
        selected = self._selected_mcp()
        if not selected:
            self.mcp_tools_preview.setPlainText("Selecciona primero un servidor MCP."); return
        name = selected["name"]
        if selected.get("disabled"):
            self.mcp_tools_preview.setPlainText(f"'{name}' está desactivado; actívalo antes de descubrir tools."); return
        if not self._approve("Descubrir tools MCP", f"Consultar tools de '{name}' vía ISyMCP Hub. Puede arrancar el servidor y consume contexto; no ejecuta ninguna tool."):
            return
        self.mcp_discover_btn.setEnabled(False)
        self.mcp_tools_preview.setPlainText(f"Descubriendo tools de {name}…")
        def work():
            import asyncio
            from core.isymcp_hub_client import ISyMCPHubClient
            return asyncio.run(ISyMCPHubClient().discover(server=name, limit=100))
        def done(result, error=None):
            self.mcp_discover_btn.setEnabled(True)
            if error is not None or not result or not result.get("ok"):
                detail = str(error or (result or {}).get("error") or "sin respuesta")
                self.mcp_tools_preview.setPlainText(f"No se pudo descubrir '{name}': {detail}")
                self._receipt("mcp", "discover-tools", name, result="failed")
                return
            text = str(result.get("text") or "")
            tools = []
            try:
                parsed = json.loads(text)
                raw = parsed.get("tools") or parsed.get("matches") or []
                tools = [t for t in raw if isinstance(t, dict)]
            except Exception:
                pass
            if not hasattr(self, "_mcp_tool_counts"):
                self._mcp_tool_counts = {}
            self._mcp_tool_counts[name] = len(tools) if tools else "ver preview"
            lines = [f"{name}: {len(tools)} tool(s) descubiertas (sin ejecutar ninguna)"]
            for tool in tools[:100]:
                lines.append(f"- {tool.get('tool') or tool.get('name') or '?'} · {str(tool.get('description') or '')[:160]}")
            if not tools:
                from core.managers import redact
                lines.append(redact(text, 6000))
            self.mcp_tools_preview.setPlainText("\n".join(lines))
            self._receipt("mcp", "discover-tools", name, result="ok")
            self._refresh_mcp_servers()
        ask(self, work, done)

    def _toggle_skill(self):
        row = self.skills_table.currentRow()
        item = self.skills_table.item(row, 1) if row >= 0 else None
        data = item.data(Qt.ItemDataRole.UserRole) if item else None
        if not isinstance(data, dict):
            return
        from core.managers import set_skill_active
        active = not bool(data.get("active"))
        verb = "Activar" if active else "Desactivar"
        if not self._approve(f"{verb} skill", f"{verb} '{data['slug']}'. " + ("Entrará al system prompt del siguiente turno; no otorga autoridad nueva." if active else "Saldrá del system prompt del siguiente turno.")):
            return
        try:
            set_skill_active(self.controller.working_dir, data["slug"], active)
        except Exception as exc:
            QMessageBox.warning(self, "Skills", str(exc)); return
        self._refresh_skills()

    def _refresh_hooks(self):
        from core.managers import list_hooks
        try:
            self._hooks_data = list_hooks(self.controller.working_dir)
        except Exception:
            self._hooks_data = []
        enabled = sum(1 for h in self._hooks_data if h.get("enabled"))
        self.hooks_count.setText(f"{enabled}/{len(self._hooks_data)} hooks activos · automática en IDE: no; manual con aprobación")
        self.hooks_table.setRowCount(len(self._hooks_data))
        for idx, hook in enumerate(self._hooks_data):
            state = QTableWidgetItem("[x] activo" if hook.get("enabled") else "[ ] inactivo")
            state.setData(Qt.ItemDataRole.UserRole, hook)
            self.hooks_table.setItem(idx, 0, state)
            self.hooks_table.setItem(idx, 1, QTableWidgetItem(hook.get("event", "")))
            self.hooks_table.setItem(idx, 2, QTableWidgetItem(hook.get("matcher", "")))
            cmd = QTableWidgetItem(hook.get("error") or hook.get("command", "")); cmd.setToolTip(cmd.text())
            self.hooks_table.setItem(idx, 3, cmd)
            self.hooks_table.setItem(idx, 4, QTableWidgetItem(hook.get("source", "")))

    def _selected_hook(self):
        row = self.hooks_table.currentRow()
        item = self.hooks_table.item(row, 0) if row >= 0 else None
        data = item.data(Qt.ItemDataRole.UserRole) if item else None
        return data if isinstance(data, dict) else None

    def _toggle_hook(self):
        hook = self._selected_hook()
        if not hook or hook.get("error"):
            return
        from core.managers import set_hook_enabled
        enabled = not bool(hook.get("enabled"))
        if not self._approve("Hook", f"{'Activar' if enabled else 'Desactivar'} hook {hook['event']} ({hook['matcher']}) en el estado de la IDE. No edita el archivo fuente ni lo ejecuta."):
            return
        try:
            set_hook_enabled(self.controller.working_dir, hook["id"], enabled)
        except Exception as exc:
            QMessageBox.warning(self, "Hooks", str(exc)); return
        self._refresh_hooks()

    def _run_hook(self):
        hook = self._selected_hook()
        if not hook or hook.get("error"):
            return
        if not hook.get("enabled"):
            self.hook_preview.setPlainText("Hook desactivado; actívalo antes de ejecutarlo."); return
        raw = str(hook.get("raw_command") or "")
        shown = str(hook.get("command") or "")
        if not raw or raw != shown:
            self.hook_preview.setPlainText("Hook no ejecutable: el comando contiene datos redactados o supera 500 caracteres. Edítalo en su archivo fuente y vuelve a cargar.")
            return
        dialog = QMessageBox(self)
        dialog.setWindowTitle("Ejecutar hook")
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        dialog.setText(f"Evento {hook['event']} · matcher {hook['matcher']}\nComando exacto:\n{raw}\n\nSe ejecuta una vez en el workspace, timeout 30 s, entorno mínimo y recibo. ¿Aprobar?")
        dialog.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
        dialog.setDefaultButton(QMessageBox.StandardButton.Cancel)
        if dialog.exec() != QMessageBox.StandardButton.Yes:
            return
        self.hook_run_btn.setEnabled(False)
        self.hook_preview.setPlainText("Ejecutando hook aprobado…")
        def work():
            from core.managers import run_hook
            return run_hook(self.controller.working_dir, hook["id"])
        def done(result, error=None):
            self.hook_run_btn.setEnabled(True)
            if error is not None or not result:
                self.hook_preview.setPlainText(f"Hook no ejecutado: {error or 'sin respuesta'}"); return
            self.hook_preview.setPlainText(f"returncode={result.get('returncode')} · {result.get('seconds')} s\n\nSTDOUT\n{result.get('stdout') or '(vacío)'}\n\nSTDERR\n{result.get('stderr') or '(vacío)'}")
        ask(self, work, done)

    def _refresh_memory(self):
        from core.managers import list_memory
        try:
            self._memory_data = list_memory(self.controller.working_dir, self.memory_search.text())
        except Exception:
            self._memory_data = []
        self.memory_count.setText(f"{len(self._memory_data)} archivos")
        self.memory_table.setRowCount(len(self._memory_data))
        for idx, row in enumerate(self._memory_data):
            item = QTableWidgetItem(row["name"]); item.setData(Qt.ItemDataRole.UserRole, row)
            self.memory_table.setItem(idx, 0, item)
            self.memory_table.setItem(idx, 1, QTableWidgetItem(f"{row['size']} B"))
            self.memory_table.setItem(idx, 2, QTableWidgetItem(row["root"]))
            self.memory_table.setItem(idx, 3, QTableWidgetItem(row["snippet"]))

    def _inspect_memory(self, row):
        item = self.memory_table.item(row, 0) if row >= 0 else None
        data = item.data(Qt.ItemDataRole.UserRole) if item else None
        if not isinstance(data, dict):
            return
        from core.managers import read_memory
        try:
            loaded = read_memory(self.controller.working_dir, data["path"])
        except Exception as exc:
            QMessageBox.warning(self, "Memoria", str(exc)); return
        self._memory_current = loaded
        self.memory_editor.setPlainText(loaded["text"])

    def _save_memory(self):
        current = getattr(self, "_memory_current", None)
        if not current:
            QMessageBox.information(self, "Memoria", "Selecciona primero un archivo de memoria."); return
        if not self._approve("Guardar memoria", f"Guardar cambios en {current['path']}. Solo .md permitido, sin secretos, con control de cambios y recibo."):
            return
        from core.managers import save_memory
        try:
            saved = save_memory(self.controller.working_dir, current["path"], self.memory_editor.toPlainText(), current["sha256"])
        except Exception as exc:
            QMessageBox.warning(self, "Memoria", str(exc)); return
        self._memory_current = {**current, "sha256": saved["sha256"]}
        QMessageBox.information(self, "Memoria", f"Guardado · recibo {saved['receipt']['hash'][:16]}…")
        self._refresh_memory()

    def _refresh_connectors(self, hub_up: bool, mon_up: bool) -> None:
        rows = [
            ("ISyMCP Hub", "ACTIVO" if hub_up else ("Instalado" if self._find_bin("isymcp") else "No encontrado"),
             "http://127.0.0.1:8798" if hub_up else (self._find_bin("isymcp") or "—"),
             "Gateway MCP local + puente ChatGPT↔MCP"),
            ("ISyMCP Monitor", "ACTIVO" if mon_up else "Detenido", "http://127.0.0.1:8799",
             "Demonio de tareas y leases SQLite WAL"),
            ("isymem", "Disponible" if self._find_bin("isymem") else "No encontrado",
             self._find_bin("isymem") or "—", "Memoria compartida multi-harness (grafo en Sistema → Memoria local)"),
            ("ziggrep", "Disponible" if self._find_bin("ziggrep") else "No encontrado",
             self._find_bin("ziggrep") or "—", "Búsqueda de código ultra-rápida en Zig"),
            ("isycode CLI", "Disponible" if self._find_bin("isycode") else "No encontrado",
             self._find_bin("isycode") or "—", "CLI/TUI oficial de DannyBaanks/ISyCode"),
            ("GitHub CLI (gh)", "Disponible" if self._find_bin("gh") else "No encontrado",
             self._find_bin("gh") or "—", "Catálogo, PRs, Issues y sync de repos públicos ISyCo"),
            ("Codex CLI", "Disponible" if self._find_bin("codex") else "No encontrado",
             self._find_bin("codex") or "—", "Conector de agente / suscripción OpenAI Codex"),
            ("Claude Code", "Disponible" if self._find_bin("claude") else "No encontrado",
             self._find_bin("claude") or "—", "Conector de agente / suscripción Anthropic Claude"),
        ]
        self.conn_table.setRowCount(len(rows))
        for idx, (name, st, loc, desc) in enumerate(rows):
            self.conn_table.setItem(idx, 0, QTableWidgetItem(name))
            self.conn_table.setItem(idx, 1, QTableWidgetItem(st))
            self.conn_table.setItem(idx, 2, QTableWidgetItem(loc))
            self.conn_table.setItem(idx, 3, QTableWidgetItem(desc))
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.conn_summary.setText(f"Conectores ISyCo · comprobado {stamp}")
