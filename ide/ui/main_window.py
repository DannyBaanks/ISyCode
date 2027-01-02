"""Main window: workspace | chat + collapsible bottom panels, native Qt layout."""

from __future__ import annotations

from functools import partial
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QSize, QRectF, QProcess, QProcessEnvironment
from PySide6.QtGui import QKeySequence, QShortcut, QPixmap, QPainter, QPen, QColor
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QFileDialog, QFrame, QHBoxLayout, QLabel,
                                QInputDialog, QMainWindow, QMenu, QMessageBox,
                                QPushButton, QSizePolicy, QToolBar,
                                QToolButton, QVBoxLayout, QWidget)

from . import theme
from .app import AppController
from .context_menus import ContextMenus
from .thread import AgentWorker
from .panels.chat import ChatPanel
from .token_meter import TokenMeter
from .turn_trail import TurnTrail
from .mobile_desk import MobileDesk
from .panels.config import ConfigPanel
from .panels.conversations import ConversationsPanel
from .panels.github import GitHubPanel
from .panels.editor import EditorPanel
from .panels.evidence import EvidencePanel
from .panels.policy import PolicyPanel
from .panels.resident import ResidentPanel
from .panels.status import StatusPanel
from .panels.terminal import TerminalPanel
from .panels.tests import TestsPanel
from .panels.tools import ToolsPanel
from .panels.changes import ChangesPanel
from .panels.checkpoints import CheckpointsPanel
from .panels.isymcp import ISyMCPControlPanel
from .panels.workspace import WorkspacePanel
from .side_panel import SHORTCUTS as SIDE_SHORTCUTS, TOGGLE_SHORTCUT
from .shell import DesktopShell
from .shortcuts_dialog import ShortcutsDialog
from .effects import BeamWipe, LandingLines
from .effort import EffortChip
from .widgets import NameCombo
from .icons import icon, model_icon, provider_icon
from .motion import motion
from .panels.settings import SettingsPanel
from .panels.modelo import ModeloPanel
from .panels.systems import SystemsPanel
from .panels.processes import ProcessesPanel
from .panels.navegador import NavegadorPanel
from .panels.iphone import IPhonePanel
from .panels.subagentes import SubagentesPanel
from .panels.plan_cola import PlanColaPanel
from .panels.isyco_systems import CasesAuditPanel, GusPanel, HivePanel, IshypPanel
import os
from core.desktop_tools import talks_to_github
from core import checkpoints as checkpoint_core
from core import pr_review
from core.provider_service import ModelPingStore, PingResult, ProviderService
from core.terminal_watch import NOTICE_HEAD
from core.ui_preferences import UiPreferences
from core.composer_commands import (
    MAX_MENTIONS, CommandRegistry, MentionNotAFile, append_receipt as append_composer_receipt,
    bash2_wrapped, find_mentions, load_custom_commands, parse_prompt,
    render_custom, resolve_mention, scan_workspace_files, search_files)
from .diff import render_diff

MAX_TURNS = 20



_STATUS_ES = {"completed": "completo", "complete": "completo", "applied": "aplicado", "approved": "aprobado",
              "blocked": "bloqueado", "stale": "desactualizado", "rejected": "rechazado", "denied": "denegado", "pending": "pendiente", "cancelled": "cancelado",
              "interrupted": "interrumpido", "failed": "fallido", "partial": "parcial", "allowed": "permitido"}


def _draw_all(steps) -> None:
    for step in steps:
        step()


def _status_es(status: str) -> str:
    return _STATUS_ES.get(str(status).lower(), str(status))


_BASH_RISK = ("Bash corre con tus permisos normales: puede cambiar archivos, acceder a la red y leer "
              "lo que tu cuenta pueda leer. ")
BASH_WARNING = {
    False: _BASH_RISK + "Antes de mandar la salida al modelo te la muestro.",
    True: _BASH_RISK + "En esta conversación ya no preguntaré, y la salida se mandará directo al modelo.",
}


class ConversationBashSwitch(QCheckBox):
    """Accessible, keyboard-operable iOS-style switch for a conversation-only grant."""

    def __init__(self, label: str, parent=None):
        super().__init__(label, parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(34)
        self.setMinimumWidth(self.fontMetrics().horizontalAdvance(label) + 54)

    def sizeHint(self):
        return QSize(self.fontMetrics().horizontalAdvance(self.text()) + 54, 34)

    def paintEvent(self, _event) -> None:  # noqa: N802 (Qt API)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        track = QRectF(1, (self.height() - 22) / 2, 38, 22)
        track_color = QColor(theme.ACCENT if self.isChecked() else "#39434d")
        border = QColor(theme.ACCENT if self.isChecked() else "#687684")
        painter.setPen(QPen(border, 1))
        painter.setBrush(track_color)
        painter.drawRoundedRect(track, 11, 11)
        knob_x = track.right() - 19 if self.isChecked() else track.left() + 2
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(theme.BG))
        painter.drawEllipse(QRectF(knob_x, track.top() + 2, 18, 18))
        painter.setPen(QColor(theme.TEXT))
        painter.drawText(
            QRectF(48, 0, max(0, self.width() - 48), self.height()),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            self.text(),
        )


class MainWindow(QMainWindow):
    def __init__(self, controller: AppController | None = None):
        super().__init__()
        self.controller = controller or AppController()
        self._worker: AgentWorker | None = None
        self._workers: dict[tuple[str, str], AgentWorker] = {}
        self._known_folders = [str(self.controller.working_dir.resolve())]
        self._flight = None     # an approved diff whose change has not been applied yet
        self._stream_active = False
        self._tool_cards: dict[str, object] = {}
        self.panel_windows: dict[str, QDialog] = {}
        self._total_tokens_estimated: int = 0
        self._last_prompt: str = ""
        self._discovered_models: dict[str, list[str]] = {}
        self._session_id: str | None = None
        self._mobile_dialog = None
        self._bash_allow_session: tuple[str, str] | None = None
        # Permiso Bash por (sesión, carpeta): en paralelo no se pisan.
        self._bash_allow_sessions: set[tuple[str, str]] = set()
        # Change approvals nobody has answered yet, with the turn that waits on each:
        # clearing the transcript drops the card, never the question.
        self._waiting_approvals: dict[str, tuple] = {}
        # Questions that open their own window instead of a card: same tuple, with the dialog at the end.
        self._asking: dict[str, tuple] = {}
        self.mobile = MobileDesk(self)
        self._provider_replacement_required = False
        self._pending_new_session = False
        self._close_retries = 0
        self._restart_requested = False
        self._quick_open_dialog = None
        self._command_registry = None
        self._composer_files_cache = None
        self._terminal_steers: dict = {}    # notices of the terminal inside a running turn
        self._terminal_waiting: dict[str, list[str]] = {}   # and for conversations not on screen
        self._shell_process = None
        self._shell_state = None
        self.ui_preferences = UiPreferences()
        self.controller.ui_state_bus.connect("workspace_changed", self._on_workspace_changed)
        self.controller.ui_state_bus.connect("provider_changed", lambda **_: self._refresh_provider_models())

        self.setWindowTitle(f"ISyCode IDE — {self.controller.working_dir}")
        self.resize(1360, 840)

        self._build_central()
        self._build_toolbar()
        self._build_statusbar()
        self._refresh_command_registry()
        self.chat.input.set_suggestion_provider(self._composer_suggestions)
        self.context_menus = ContextMenus(self)
        self._populate_panels_menu()
        self._setup_shortcuts()
        self._refresh_project_selector()
        self._refresh_provider_models()
        self._load_appearance()
        self._restore_side()
        self._refresh_local_git_indicator()
        saved = self.controller.conversations.list()
        if saved:
            self._resume_session(saved[0]["id"], reveal=True)
        else:
            self.conversations_panel.refresh()
        if self.controller.working_dir.resolve() in {Path.home().resolve(), Path("/")}:
            self.chat.add_recovery_card(
                "Workspace activo en carpeta personal",
                f"El workspace actual es {self.controller.working_dir}. Selecciona un proyecto vinculado o abre una carpeta de proyecto para habilitar el agente y evitar errores de alcance.",
                [("Abrir proyecto…", self._open_workspace), ("Ir a GitHub", lambda: self.panel_bar.show_title("GitHub"))],
            )
        QTimer.singleShot(800, self.mobile, self.mobile.resume)

    def showEvent(self, event):
        super().showEvent(event)
        self.context_menus.watch(self)

    # --- construction -------------------------------------------------

    def _build_toolbar(self) -> None:
        toolbar = QToolBar("ISyCode IDE")
        toolbar.setObjectName("ideToolbar")
        toolbar.setMovable(False)
        self.addToolBar(toolbar)
        self.menu_button = QToolButton()
        self.menu_button.setObjectName("menuButton")
        self.menu_button.setIcon(icon("menu"))
        self.menu_button.setToolTip("Mostrar u ocultar la barra lateral · mantén pulsado para el menú")
        self.menu_button.setPopupMode(QToolButton.ToolButtonPopupMode.DelayedPopup)
        self.menu = self._build_menu()
        self.menu_button.setMenu(self.menu)
        self.menu_button.clicked.connect(self._toggle_drawer)
        toolbar.addWidget(self.menu_button)
        logo = QLabel()
        logo.setPixmap(QPixmap(str(Path(__file__).parent / "assets" / "isycode_64x64.png")).scaled(
            24, 24, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
        logo.setToolTip("ISyCode IDE")
        toolbar.addWidget(logo)
        self._logo = logo
        brand = QLabel("ISyCode")
        brand.setObjectName("ideBrand")
        toolbar.addWidget(brand)
        self.workspace_label = QLabel()
        self.workspace_label.setCursor(Qt.CursorShape.PointingHandCursor)
        self.workspace_label.setToolTip("Proyecto · Ctrl+O abrir · Ctrl+B archivos")
        self.workspace_label.mousePressEvent = lambda e: e.button() == Qt.MouseButton.LeftButton and self._toggle_workspace()
        self.workspace_label.hide()
        self.project_combo = QComboBox()
        self.project_combo.setObjectName("projectSelector")
        self.project_combo.setMinimumWidth(150)
        self.project_combo.setMaximumWidth(240)
        self.project_combo.setToolTip("Proyecto activo · cambia entre repos vinculados o abre otra carpeta (Ctrl+O)")
        self.project_combo.activated.connect(self._on_project_selected)
        toolbar.addWidget(self.project_combo)
        self.workspace_toggle_button = QToolButton()
        self.workspace_toggle_button.setIcon(icon("folder"))
        self.workspace_toggle_button.setText("Árbol")
        self.workspace_toggle_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.workspace_toggle_button.setToolTip("Mostrar u ocultar archivos del proyecto · Ctrl+B")
        self.workspace_toggle_button.setAccessibleName("Mostrar u ocultar árbol del proyecto")
        self.workspace_toggle_button.clicked.connect(self._toggle_workspace)
        self.workspace_toggle_action = toolbar.addWidget(self.workspace_toggle_button)
        # The toolbar keeps only the project and the search; Ctrl+B still shows the tree.
        self.workspace_toggle_action.setVisible(False)
        composer_controls = self.chat.composer_controls
        self.provider_combo = QComboBox()
        self.provider_combo.setObjectName("composerCombo")
        self.provider_combo.setMinimumWidth(110)
        self.provider_combo.setMaximumWidth(155)
        self.provider_combo.setIconSize(QSize(16, 16))
        self.provider_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.provider_combo.setToolTip("Conexión del siguiente turno · Ctrl+Shift+P para configurarlas")
        self.provider_combo.currentTextChanged.connect(self._on_provider_changed)
        self.model_combo = NameCombo()
        self.model_combo.setObjectName("composerCombo")
        self.model_combo.setMinimumWidth(96)
        self.model_combo.setMaximumWidth(260)
        self.model_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.model_combo.setMaxVisibleItems(20)
        self.model_combo.setEditable(False)
        self.model_combo.setIconSize(QSize(16, 16))
        self.model_combo.setPlaceholderText("Modelo…")
        self.model_combo.setToolTip("Modelo del siguiente turno")
        self.model_combo.currentTextChanged.connect(self._on_model_changed)
        self.effort_chip = EffortChip(self.controller.provider_registry,
                                      ask_alone=os.environ.get("QT_QPA_PLATFORM") != "offscreen")
        self.effort_chip.changed.connect(self._on_effort_changed)
        self.effort_chip.announced.connect(lambda text: self.statusBar().showMessage(text, 12000))
        self.model_ping_button = QPushButton()  # only the icon: the model's name needs the room
        self.model_ping_button.setIcon(icon("play"))
        self.model_ping_button.setIconSize(QSize(14, 14))
        self.model_ping_button.setAccessibleName("Probar el modelo")
        self.model_ping_button.setObjectName("composerChipButton")
        self.model_ping_button.setToolTip("Probar el modelo: envía un mensaje corto y guarda cuánto tarda o el error")
        self.model_ping_button.clicked.connect(self._ping_current_model)
        self.model_ping_badge = QPushButton("")
        self.model_ping_badge.setObjectName("modelPingBadge")
        self.model_ping_badge.setFixedHeight(26)
        self.model_ping_badge.setCursor(Qt.CursorShape.PointingHandCursor)
        self.model_ping_badge.clicked.connect(self._show_last_ping_popup)
        self.model_ping_badge_action = toolbar.addWidget(self.model_ping_badge)
        self.model_ping_badge_action.setVisible(False)
        self.model_ping_badge.setVisible(False)
        self._ping_store = ModelPingStore()
        self._ping_worker = None
        self._ping_popup = None
        self._auto_discovered_providers: set[str] = set()
        self.connection_menu_button = QToolButton()
        self.connection_menu_button.setObjectName("connectionMenuButton")
        self.connection_menu_button.setIcon(icon("provider"))
        self.connection_menu_button.setText("Modelo")
        self.connection_menu_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.connection_menu_button.setToolTip("Conexiones y prueba del modelo")
        connection_menu = QMenu(self)
        connection_menu.addAction("Configurar conexiones y modelos…", self.open_providers)
        connection_menu.addAction("Probar el modelo", self._ping_current_model)
        connection_menu.addAction("Ver la última prueba", self._show_last_ping_popup)
        self.connection_menu_button.setMenu(connection_menu)
        self.connection_menu_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.connection_menu_action = toolbar.addWidget(self.connection_menu_button)
        self.connection_menu_action.setVisible(False)
        self.more_menu_button = QToolButton()
        self.more_menu_button.setObjectName("moreMenuButton")
        self.more_menu_button.setIcon(icon("menu"))
        self.more_menu_button.setText("Más")
        self.more_menu_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.more_menu_button.setToolTip("Más acciones del workspace")
        more_menu = QMenu(self)
        more_menu.addAction("Nueva conversación", self._new_session)
        more_menu.addAction("Mostrar u ocultar árbol", self._toggle_workspace)
        more_menu.addAction("Mostrar u ocultar navegación", self._toggle_drawer)
        more_menu.addAction("Abrir archivo rápido…", self.open_quick_open)
        self.more_menu_button.setMenu(more_menu)
        self.more_menu_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        # Their actions now live in the hamburger menu, the composer and Ctrl+K.
        self.more_menu_action = toolbar.addWidget(self.more_menu_button)
        self.more_menu_action.setVisible(False)
        self.connection_menu_button.hide()
        self.more_menu_button.hide()
        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        toolbar.addWidget(spacer)
        self.command_search = QPushButton("Buscar o ejecutar…")
        self.command_search.setObjectName("commandSearch")
        self.command_search.setIcon(icon("search"))
        self.command_search.setIconSize(QSize(16, 16))
        self.command_search.setMinimumWidth(260)
        self.command_search.setToolTip("Abrir la paleta de comandos")
        self.command_search.clicked.connect(self.open_command_palette)
        self.command_search_action = toolbar.addWidget(self.command_search)
        self.mode_buttons = {}
        mode_segment = QWidget()
        mode_segment.setObjectName("modeSegment")
        mode_segment.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        segment_layout = QHBoxLayout(mode_segment)
        segment_layout.setContentsMargins(2, 2, 2, 2)
        segment_layout.setSpacing(2)
        for mode in ("plan", "coder"):
            button = QPushButton("Plan" if mode == "plan" else "Coder")
            button.setObjectName("modeSwitch")
            button.setCheckable(True)
            button.setToolTip(
                "Plan: lee y analiza el proyecto sin cambiar archivos · Shift+Tab"
                if mode == "plan" else
                "Coder: propone cambios y comandos, y te pide permiso antes de aplicarlos · Shift+Tab"
            )
            button.setAccessibleName(button.text())
            button.setAccessibleDescription(button.toolTip())
            button.clicked.connect(lambda checked=False, m=mode: self._set_mode(m))
            segment_layout.addWidget(button)
            self.mode_buttons[mode] = button
        self.mode_segment = mode_segment
        # Mode, connection and model live in the composer, like Claude or ChatGPT.
        composer_controls.addWidget(mode_segment)
        self.gus_switch = QPushButton("GUS")
        self.gus_switch.setObjectName("modeSwitch")
        self.gus_switch.setCheckable(True)
        self.gus_switch.setChecked(self.ui_preferences.load().get("gus", False))
        self.gus_switch.setToolTip("El modelo del chat coordina. Tú eliges el modelo de cada encargo antes de enviarlo.")
        self.gus_switch.clicked.connect(self._choose_gus)
        composer_controls.addWidget(self.gus_switch)
        self.permissions = QToolButton()
        self.permissions.setObjectName("composerChip")
        self.permissions.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.permissions.setIcon(icon("advanced"))
        self.permissions.setIconSize(QSize(15, 15))
        self.permissions.setCursor(Qt.CursorShape.PointingHandCursor)
        self.permissions.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.permissions.setAccessibleName("Aprobaciones del agente")
        menu = QMenu(self.permissions)
        self.permissions.setMenu(menu)
        self._permission_labels = {
            "ask": ("Preguntar", "Preguntar siempre"),
            "normal": ("Normal", "Respetar permisos guardados"),
            "discover": ("Catálogo", "Permitir consultas al catálogo MCP"),
            "auto": ("⚠ Auto", "Permitir siempre en esta conversación"),
        }
        for key, (_, label) in self._permission_labels.items():
            action = menu.addAction(label)
            action.setCheckable(True)
            action.setData(key)
            action.triggered.connect(lambda checked=False, mode=key: self._choose_permissions(mode))
        self._set_permissions("normal")
        composer_controls.addWidget(self.permissions)
        composer_controls.addWidget(self.provider_combo)
        composer_controls.addWidget(self.model_combo)
        composer_controls.addWidget(self.effort_chip)
        composer_controls.addWidget(self.model_ping_button)
        # Next to the editor the chat is narrow: keep mode and model, the rest is one click away.
        self.provider_combo.setProperty("hideWhenCompact", True)
        self.model_ping_button.setProperty("hideWhenCompact", True)
        self.mode_badge = QLabel()
        self.mode_badge.hide()
        self.mode_button = QPushButton()
        self.mode_button.hide()

    def _gus_session_id(self):
        provider = self.provider_combo.currentData() or "" if hasattr(self, "provider_combo") else ""
        model = self.model_combo.currentText().strip() if hasattr(self, "model_combo") else ""
        return self.controller.conversations.gus_session(provider=provider, model=model)

    def _open_gus_home(self):
        """GUS principal: su conversación persistente + ventana de Tareas a la derecha.

        Danny le dice qué hacer en ese chat; GUS coordina y, antes de lanzar cada
        subagente, la tarjeta existente le pide elegir proveedor/modelo. Sin ampliar
        permisos: mismo gate de subagentes y misma aprobación por encargo."""
        session = self._gus_session_id()
        if session != self._session_id:
            self._resume_session(session, reveal=True)
        if self._session_id != session:
            return
        switch = getattr(self, "gus_switch", None)
        if switch is not None:
            switch.setChecked(True)
        self.ui_preferences.save(gus=True)
        self.panel_bar.show_title("Conversaciones")
        self.panel_bar.open_side("Tareas")
        self.panel_bar.nav_buttons["GUS"].setChecked(True)
        self.panel_bar.conversation_title.setText("GUS")
        self.chat.input.setFocus()

    def _choose_gus(self, enabled):
        self.ui_preferences.save(gus=enabled)
        if enabled:
            self.panel_bar.show_title("Conversaciones")
            self.panel_bar.open_side("Tareas")
            self.chat.input.setFocus()

    def _set_permissions(self, mode):
        self._permissions = mode
        short, label = self._permission_labels[mode]
        self.permissions.setText(short + " ▾")
        self.permissions.setToolTip("Aprobaciones · " + label)
        for action in self.permissions.menu().actions():
            action.setChecked(action.data() == mode)
        self.permissions.setStyleSheet(f"color: {theme.WARN}; font-weight: 600;" if mode == "auto" else "")

    def _sync_permissions(self) -> None:
        """The switch belongs to the conversation on screen: locked only while its own turn runs."""
        running = self._running_worker(self.controller.working_dir, self._session_id)
        if running is not None:
            self._set_permissions(getattr(running, "approval_mode", self._permissions))
        self.permissions.setEnabled(running is None)

    def _choose_permissions(self, mode):
        self._set_permissions(self._permissions)
        if mode == self._permissions:
            return
        if mode == "auto":
            answer = QMessageBox.warning(
                self, "¿Permitir siempre en esta conversación?",
                f"Proyecto: {self.controller.working_dir}\n\n"
                "El agente podrá modificar y borrar archivos, ejecutar comandos permitidos, "
                "consultar MCP y compartir memoria con el proveedor sin pedirte confirmación. "
                "Puede haber pérdida de datos o consumo de tokens. Bash se activa aparte con un interruptor en su "
                "aviso y solo para esta conversación. Con ese interruptor, lo que impriman Bash y Actions también "
                "se manda al modelo sin mostrártelo antes. Siguen vigentes las políticas del proyecto.\n\n"
                "Se desactiva al cambiar de conversación, de proyecto o al cerrar el IDE. ¿Continuar?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel)
            if answer != QMessageBox.StandardButton.Yes:
                return
        self._set_permissions(mode)

    def _build_menu(self) -> QMenu:
        menu = QMenu(self)

        new_sess_act = menu.addAction("Nueva conversación", self._new_session)
        new_sess_act.setShortcut(QKeySequence("Ctrl+N"))
        providers_action = menu.addAction("Conexiones y modelos…", self.open_providers)
        providers_action.setShortcut(QKeySequence("Ctrl+Shift+P"))
        # The window already owns both QShortcuts. Scope the menu copies to
        # the menu itself or Qt rejects the keystroke as ambiguous.
        for action in (new_sess_act, providers_action):
            action.setShortcutContext(Qt.ShortcutContext.WidgetShortcut)
        providers_action.setToolTip("Abrir conexiones y modelos")
        menu.addAction("Administrador de espacios", lambda: self.panel_bar.show_title("Espacios"))
        menu.addAction("GitHub y carpetas", lambda: self.panel_bar.show_title("GitHub"))
        menu.addAction("Vista Conversación", lambda: self.panel_bar.set_view("conversation"))
        menu.addAction("Vista Código + chat", lambda: self.panel_bar.set_view("code"))
        menu.addAction("Conectar iPhone…", self._command_mobile)
        menu.addAction("Compartir chat con iPhone…", self._share_mobile_chat)
        menu.addAction("Abrir proyecto…", self._open_workspace)
        menu.addAction("Paleta de comandos…", self.open_command_palette)
        menu.addAction("Abrir archivo rápido…", self.open_quick_open)
        self.mode_action = menu.addAction("Alternar PLAN / CODER", self._toggle_mode)
        menu.addAction("Limpiar chat", self._clear_chat)
        menu.addSeparator()

        self.panels_menu = menu.addMenu("Paneles")
        menu.addSeparator()
        menu.addAction("Cerrar ventanas de panel", self.close_all_panel_windows)
        return menu

    def _command_mobile(self, arg="") -> None:
        """/movil: this conversation. /movil todo: everything. /movil apagar: disconnect every phone."""
        from .mobile_dialog import MobileDialog
        word = (arg or "").strip().casefold()
        if word in {"apagar", "off", "quitar"}:
            self.mobile.shut()
            self.chat.add_system_message("El iPhone ya no está conectado. Con /movil lo vuelves a conectar.")
            return
        if word not in {"", "todo", "completo", "all"}:
            self.chat.add_system_message("Uso: /movil para este chat, /movil todo para todo ISyCode, /movil apagar para desconectar.")
            return
        # A draft has no id yet. Give it one without sending it or widening the phone's scope.
        if not word and not self._session_id:
            folder = self.controller.working_dir.resolve()
            if folder in {Path.home().resolve(), Path("/")}:
                self.chat.add_system_message("Abre una carpeta de proyecto antes de conectar este chat.")
                return
            self._session_id = self.controller.conversations.create(
                provider=self.provider_combo.currentData() or "", model=self.model_combo.currentText().strip())
            self.conversations_panel.set_current(self._session_id, str(folder), reveal=True)
            self.controller.ui_state_bus.emit("session_changed", session=self._session_id)
        MobileDialog(self, self.mobile, everything=bool(word), folder=str(self.controller.working_dir.resolve()),
                     session=self._session_id or "", title=self.panel_bar.conversation_title.text()).show()

    def _share_mobile_chat(self) -> None:
        if self._mobile_dialog is not None:
            self._mobile_dialog.showNormal()
            self._mobile_dialog.raise_()
            self._mobile_dialog.activateWindow()
            return
        if not self._session_id:
            self.chat.add_system_message("Abre una conversación guardada antes de compartirla con el iPhone.")
            return
        from .mobile_share_dialog import MobileShareDialog
        try:
            dialog = MobileShareDialog(self, self._session_id, self.panel_bar.conversation_title.text())
        except (OSError, ValueError, RuntimeError):
            self.chat.add_system_message(
                "No se pudo compartir el chat. Revisa la conversación y si otro IDE usa el puerto 8766.")
            return
        self._mobile_dialog = dialog
        dialog.finished.connect(self._mobile_share_finished)
        dialog.show()

    def _mobile_share_finished(self) -> None:
        if self.sender() is self._mobile_dialog:
            self._mobile_dialog = None

    def _stop_mobile_share(self) -> None:
        if self._mobile_dialog is not None:
            self._mobile_dialog.reject()

    def _populate_panels_menu(self) -> None:
        """One entry per panel; each opens its own window."""
        self.panels_menu.clear()
        for panel in self.panel_bar.panels():
            title = panel.title()
            self.panels_menu.addAction(
                title, lambda t=title: self.open_panel_window(t))

    def panel_menu_labels(self) -> list[str]:
        return [a.text() for a in self.panels_menu.actions()]

    def toolbar_buttons(self) -> list:
        """Push/tool buttons actually shown on the toolbar."""
        bar = self.findChild(QToolBar)
        if bar is None:
            return []
        # findChildren takes one type at a time in PySide6; a tuple raises.
        found = bar.findChildren(QPushButton) + bar.findChildren(QToolButton)
        return [w for w in found if w.isVisible() or w is self.menu_button]

    # --- panels in their own windows -----------------------------------

    def open_panel_window(self, title: str) -> QDialog | None:
        """Show one panel in a separate, non-modal window.

        The live widget is reparented rather than copied, so the window shows
        the same panel the app is driving. Closing it hands the widget back to
        the tab it came from, which is why the drawer keeps working afterwards.
        """
        existing = self.panel_windows.get(title)
        if existing is not None:
            existing.show()
            existing.raise_()
            existing.activateWindow()
            return existing

        panel = next((p for p in self.panel_bar.panels() if p.title() == title), None)
        if panel is None:
            return None

        dialog = QDialog(self)
        dialog.setWindowTitle(f"{title} — ISyCode IDE")
        dialog.setModal(False)
        dialog.resize(1280 if title == "GitHub" else 1080 if title == "Config" else 880,
                      800 if title == "GitHub" else 740 if title == "Config" else 520)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(8, 8, 8, 8)

        widget = panel.content()
        self.panel_bar.detach(panel)
        layout.addWidget(widget)
        widget.setVisible(True)
        widget.show()

        dialog.finished.connect(lambda _=0, t=title: self._return_panel(t))
        self.panel_windows[title] = dialog
        dialog.show()
        return dialog

    def _return_panel(self, title: str) -> None:
        dialog = self.panel_windows.pop(title, None)
        if dialog is None:
            return
        panel = next((p for p in self.panel_bar.panels() if p.title() == title), None)
        if panel is not None:
            self.panel_bar.reattach(panel)
        dialog.deleteLater()

    def close_all_panel_windows(self) -> None:
        for dialog in list(self.panel_windows.values()):
            dialog.close()
        self.panel_windows.clear()

    def open_providers(self) -> None:
        """Open the connections/models panel; kept as the public compatibility API."""
        self.panel_bar.show_title("Config")

    # --- registro único de comandos: paleta Ctrl+K = slash = botones ---
    def _show_panel_command(self, title):
        return lambda _arg="": self._show_destination(title)

    def _command_help(self, arg=""):
        registry = self._refresh_command_registry()
        rows = registry.search(arg, limit=80) if arg else registry.all()
        lines = ["[ / ] Escribe /comando, @archivo para adjuntarlo o !comando para correrlo tú con bash2."]
        category = None
        for spec in rows:
            if spec.category != category:
                category = spec.category
                lines.append(f"— {category}")
            hint = f" {spec.args_hint}" if spec.args_hint else ""
            live = " · en vivo" if spec.live else ""
            lines.append(f"{spec.icon} /{spec.slash}{hint} · {spec.title}{live}")
        lines.append("Los tuyos van en .isycode/commands/<nombre>.md y no dan permisos extra.")
        self.chat.add_system_message("\n".join(lines))

    def _command_status(self, arg=""):
        running = self._running_worker(self.controller.working_dir, self._session_id)
        self.chat.add_system_message(
            f"[=] Sesión · workspace {self.controller.working_dir} · modo {self.controller.mode()} · "
            f"conexión {self.provider_combo.currentData() or '—'} · modelo {self.model_combo.currentText() or '—'} · "
            f"permisos {self._permissions} · turno {'corriendo' if running else 'listo'} · "
            f"tokens estimados {self._total_tokens_estimated}")

    def _command_doctor(self, arg=""):
        import sys
        self._show_destination("Status")
        self.chat.add_system_message(
            f"[+] Doctor local (sin red) · Python {sys.version.split()[0]} · "
            f"workspace {self.controller.working_dir} · paneles {len(self.panel_bar.panels())} · "
            f"comandos {len(self._refresh_command_registry().all())} · "
            f"navegador {'sí' if getattr(self.controller, 'browser_host', None) else 'no'} · "
            f"iPhone {'sí' if getattr(self.controller, 'iphone_host', None) else 'no'}")

    def _command_permissions(self, arg=""):
        mode = (arg or "").strip().lower()
        aliases = {"preguntar": "ask", "normal": "normal", "catalogo": "discover",
                   "catálogo": "discover", "auto": "auto", "ask": "ask",
                   "discover": "discover"}
        if not mode:
            self.chat.add_system_message(
                f"[!] Permisos: {self._permissions}. Uso: /permissions ask|normal|discover|auto")
            return
        if mode not in aliases:
            self.chat.add_system_message("Uso: /permissions ask|normal|discover|auto")
            return
        self._choose_permissions(aliases[mode])

    def _command_models(self, arg=""):
        wanted = (arg or "").strip()
        if wanted and self.model_combo.findText(wanted) >= 0:
            self.model_combo.setCurrentText(wanted)
            self.chat.add_system_message(f"[=] Modelo: {wanted}")
            return
        self._show_destination("Modelo")
        if wanted:
            self.chat.add_system_message(f"Modelo «{wanted}» no está en la conexión actual; elige en Modelo/Conexiones.")

    def _command_sessions(self, arg=""):
        self._show_destination("Conversaciones")
        if (arg or "").strip():
            self.conversations_panel.search.setText(arg.strip())
            self.conversations_panel.search.setFocus()

    def _stage_pending_attachments(self):
        """Foto pegada/archivos del composer -> staged en disco (0600).

        Devuelve (rutas, error). Si algo falla, el borrador conserva sus
        adjuntos: nada se pierde ni se manda a medias.
        """
        pending = list(getattr(self.chat, "_pending_attachments", []) or [])
        if not pending:
            return [], ""
        from core.attachment_router import stage_attachment
        staged = []
        try:
            for att in pending:
                if att.get("kind") == "bytes":
                    staged.append(str(stage_attachment(
                        self.controller.working_dir, raw_bytes=att["raw"],
                        filename=att.get("name"))))
                else:
                    staged.append(str(stage_attachment(
                        self.controller.working_dir, source_path=att["path"],
                        filename=att.get("name"))))
        except (OSError, ValueError, KeyError) as exc:
            return [], str(exc)
        self.chat.take_pending_attachments()
        return staged, ""

    def _command_steer(self, arg=""):
        text = (arg or "").strip()
        if not text and not self.chat._pending_attachments:
            self.chat.add_system_message("Uso: /steer <instrucción para el siguiente paso>")
            return
        text = text or "Revisa los archivos adjuntos."
        running = self._running_worker(self.controller.working_dir, self._session_id)
        if running is None:
            self._handle_prompt_submitted(text)
            return
        staged, error = self._stage_pending_attachments()
        if error:
            self._restore_draft("/steer " + text)
            self.chat.add_system_message(f"[!] Adjunto no válido: {error}. Quedó en el borrador.")
            return
        if running.queue_steer(text, attachments=staged or None):
            self._sync_plan_queue_ui()
        else:
            self._restore_draft("/steer " + text)
            if staged:
                self.chat.attach_files(staged)
            self.chat.add_system_message("Cola de steer llena (8); tu texto y adjuntos quedaron en la caja.")

    def _command_queue(self, arg=""):
        """/queue <texto>: prompt del siguiente turno. Sin texto: panel."""
        text = (arg or "").strip()
        if not text:
            self._show_destination("Plan y cola")
            return
        if not self._session_id:
            self.chat.add_system_message(
                "[>>] /queue necesita una conversación guardada; envía un mensaje primero. Tu texto quedó en la caja.")
            self._restore_draft("/queue " + text)
            return
        staged, error = self._stage_pending_attachments()
        if error:
            self._restore_draft("/queue " + text)
            self.chat.add_system_message(f"[>>] Adjunto no válido: {error}. Quedó en el borrador.")
            return
        try:
            self.controller.plan_queue_store.enqueue(
                self._session_id, text, kind="queue", attachments=staged or None)
        except ValueError as exc:
            self._restore_draft("/queue " + text)
            if staged:
                self.chat.attach_files(staged)
            self.chat.add_system_message(f"[>>] {exc}; tu texto y adjuntos quedaron en la caja.")
            return
        self._sync_plan_queue_ui()
        running = self._running_worker(self.controller.working_dir, self._session_id)
        self.chat.add_system_message(
            "[>>] Encolado para el siguiente turno: " + text
            + (" · se enviará solo al terminar este." if running
               else " · envíalo desde Plan y cola o espera al próximo turno."))

    def _tell_plan_approved(self, title: str) -> None:
        """Approving is worth nothing if the agent does not hear about it."""
        text = f"Aprobé el plan «{title}». Empieza por la primera tarea pendiente y marca cada avance en el plan."
        running = self._running_worker(self.controller.working_dir, self._session_id)
        if running is not None and running.queue_steer(text):
            # El agente ya lo oyó: el banner no debe resucitar al terminar.
            try:
                self.controller.plan_queue_store.dismiss_plan_banner(self._session_id)
            except (ValueError, AttributeError):
                pass
            self._sync_plan_queue_ui()
            self.plan_cola_panel.notice.setText("[x] Aprobado. El agente lo sabrá en su siguiente paso.")
            return
        self.plan_cola_panel.notice.setText("[x] Aprobado. En la conversación tienes el botón para empezar.")
        self._sync_plan_approved_banner()

    def _sync_plan_approved_banner(self) -> None:
        """Banner 'Aprobaste el plan' solo en la conversación que lanzó el plan.

        Se deriva del store de la conversación abierta: al cambiar de chat o
        de repo desaparece, al volver reaparece, y [x]/Empezar lo cierran de
        forma persistente para ese plan. Mientras el turno corre no se muestra.
        """
        if not hasattr(self, "chat"):
            return
        session = self._session_id
        folder = str(self.controller.working_dir.resolve())
        plan = {}
        if session:
            try:
                plan = self.controller.plan_queue_store.snapshot(session).get("plan") or {}
            except (ValueError, AttributeError):
                plan = {}
        if (plan.get("status") != "approved" or plan.get("banner_dismissed_at")
                or self._running_worker(self.controller.working_dir, session)):
            self.chat.clear_composer_notice("plan_approved")
            return
        title = str(plan.get("title") or "")
        scope = (folder, session, title, plan.get("approved_at"))
        current = self.chat._composer_notices.get("plan_approved")
        if current is not None and getattr(current, "plan_scope", None) == scope:
            return
        text = (f"Aprobé el plan «{title}». Empieza por la primera tarea pendiente "
                "y marca cada avance en el plan.")

        def _still_here():
            return (self._session_id == session
                    and str(self.controller.working_dir.resolve()) == folder)

        def _dismiss():
            if _still_here():
                try:
                    self.controller.plan_queue_store.dismiss_plan_banner(session)
                except (ValueError, AttributeError):
                    pass

        def _start():
            if not _still_here():
                self._sync_plan_approved_banner()
                return
            _dismiss()
            self.chat.clear_composer_notice("plan_approved")
            self._handle_prompt_submitted(text, expanded=True)

        notice = self.chat.set_composer_notice(
            "plan_approved",
            f"Aprobaste el plan «{title}». El agente empieza cuando tú digas.",
            "Empezar", _start, dismissible=True, on_dismiss=_dismiss)
        notice.plan_scope = scope

    def _sync_plan_queue_ui(self):
        """Panel, aviso del composer y badge del rail leen la misma cola."""
        if not hasattr(self, "plan_cola_panel"):
            return
        self.plan_cola_panel.refresh(force=True)
        pending = []
        if self._session_id:
            try:
                pending = self.controller.plan_queue_store.pending(self._session_id)
            except ValueError:
                pending = []
        self.panel_bar.set_nav_badge("Plan y cola", len(pending))
        self.chat.set_steer_queue([
            q["text"] + (" [adjunto: " + ", ".join(
                a.get("name", "archivo") for a in q.get("attachments") or []) + "]"
                if q.get("attachments") else "")
            for q in pending if q["kind"] == "steer"])
        self._sync_plan_approved_banner()

    def _dispatch_queued_prompt(self, item_id=""):
        """Reclama un queue y lo arranca; si no arranca, vuelve a la cola."""
        if not self._session_id:
            return False
        if self._running_worker(self.controller.working_dir, self._session_id):
            self.chat.add_system_message("[>>] Ya hay un turno corriendo; el encolado se enviará al terminar.")
            return False
        item = self.controller.plan_queue_store.claim_next_queue(
            self._session_id, item_id or None)
        if item is None:
            self._sync_plan_queue_ui()
            return False
        self._sync_plan_queue_ui()
        self._start_agent(item["text"], attachments=[
            a["path"] for a in item.get("attachments") or []] or None)
        if not self._running_worker(self.controller.working_dir, self._session_id):
            # No arrancó (sin modelo, Git ocupado…): no se pierde el prompt.
            self.controller.plan_queue_store.restore_queue(self._session_id, item["id"])
            self._sync_plan_queue_ui()
            self.chat.add_system_message("[>>] El prompt encolado no arrancó y volvió al frente de la cola.")
            return False
        if item["text"].startswith(NOTICE_HEAD):
            self.chat.add_system_message("[>2] Le avisé al agente cómo terminó tu comando.")
        else:
            self.chat.add_system_message("[>>] Prompt encolado enviado: " + item["text"][:160])
        return True

    def _command_plan(self, arg=""):
        self._set_mode("plan")
        if (arg or "").strip():
            self._handle_prompt_submitted(arg.strip())

    def _command_open_file(self, arg=""):
        wanted = (arg or "").strip().lstrip("@")
        if not wanted:
            self.open_quick_open()
            return
        try:
            path = resolve_mention(self.controller.working_dir, wanted)
        except ValueError as exc:
            self.chat.add_system_message(str(exc))
            return
        self._open_file(str(path.relative_to(Path(self.controller.working_dir).resolve())))

    def _command_search(self, arg=""):
        self.focus_transcript_search()
        if (arg or "").strip():
            self.conversations_panel.search.setText(arg.strip())

    def _command_compact(self, arg=""):
        """/compact [foco]: isycompact ahora, con cápsula y recibo.

        No reintenta ningún prompt (eso sigue en la tarjeta de recuperación
        y en compact_first): pliega el historial guardado de esta
        conversación, deja el original intacto y el siguiente turno envía
        la cápsula + lo reciente. Fail-closed: el error dice la razón.
        """
        if not self._session_id:
            self.chat.add_system_message(
                "[~] /compact necesita una conversación guardada: envía un mensaje o abre una en Conversaciones. No se compactó nada.")
            return
        if self._running_worker(self.controller.working_dir, self._session_id):
            self.chat.add_system_message(
                "[~] /compact espera a que termine el turno de esta conversación; tu historial quedó intacto.")
            return
        from core.conversations import ConversationService
        try:
            result = ConversationService(self.controller.conversations).compact_now(
                self._session_id, focus=(arg or "").strip())
        except ValueError as exc:
            self.chat.add_system_message(f"[~] {exc}")
            return
        except Exception as exc:
            self.chat.add_system_message(
                f"[~] /compact falló: {type(exc).__name__}: {exc} · Historial intacto, no se compactó nada.")
            return
        self._draw_compaction(result, live=True)
        self._total_tokens_estimated = result["tokens_after_est"]
        self._update_context_meter(self._total_tokens_estimated)
        try:
            self.conversations_panel.refresh()
        except Exception:
            pass

    def _draw_compaction(self, payload: dict, *, live: bool = False) -> None:
        """One capsule card, same live and on replay after a restart."""
        before, after = payload.get("tokens_before_est", 0), payload.get("tokens_after_est", 0)
        saved = round(100 * (before - after) / before) if before else 0
        lines = [f"~{before:,} → ~{after:,} tokens estimados (−{saved}%) · "
                 f"{payload.get('messages_before', '?')} → {payload.get('messages_after', '?')} mensajes en el wire",
                 "Historial original intacto en esta conversación; el siguiente turno envía la cápsula + lo reciente."]
        if payload.get("checkpoint_path"):
            lines.append(f"Texto completo numerado (citable por línea): {payload['checkpoint_path']}")
        if payload.get("focus"):
            lines.append(f"Foco guardado en la cápsula para el modelo: {payload['focus']} "
                         "(isycompact es determinista: no selecciona por el foco)")
        if live and payload.get("receipt_hash"):
            lines.append(f"Recibo hash-chain: {payload['receipt_hash'][:16]}… en {payload.get('receipt_path', 'compact-receipts.jsonl')}")
        elif live and payload.get("receipt_error"):
            lines.append(f"Ojo: compactó, pero el recibo no se pudo escribir: {payload['receipt_error']}")
        elif not live:
            lines.append("Recibo en .isycode-ide/compact-receipts.jsonl (hash-chain).")
        body = "\n".join(lines)
        if payload.get("capsule"):
            body += "\n\n" + str(payload["capsule"])
        self.chat.add_compact_capsule(
            "[~] Compactado con isycompact (sin IA) · cápsula", body)

    def _refresh_command_registry(self):
        registry = CommandRegistry()
        add = registry.add
        panel = self._show_panel_command
        add("help", "Ayuda de comandos", self._command_help, icon="[?]", category="Composer",
            aliases=("ayuda", "commands"), args_hint="[filtro]", live=True)
        add("new", "Nueva sesión", lambda _a="": self._new_session(), icon="[+]",
            category="Sesión", aliases=("nueva",), live=True)
        add("clear", "Limpiar historial de chat", lambda _a="": self._clear_chat(),
            icon="[x]", category="Sesión", aliases=("limpiar",), live=True)
        add("sessions", "Conversaciones", self._command_sessions, icon="[=]",
            category="Sesión", aliases=("conversaciones", "resume-list"),
            args_hint="[buscar]", live=True)
        add("session", "Estado de la sesión", self._command_status, icon="[=]",
            category="Sesión", aliases=("status", "usage", "quota", "estado"), live=True)
        add("movil", "Conectar el iPhone: te da el código", self._command_mobile, icon="[>]",
            category="Sesión", aliases=("iphone-conectar", "mobile"), args_hint="[todo|apagar]", live=True)
        add("steer", "Decirle algo al agente mientras trabaja", self._command_steer, icon="[->]",
            category="Sesión", args_hint="<texto>", needs_args=True, live=True)
        add("queue", "Dejar un mensaje para el siguiente turno, o ver la cola", self._command_queue, icon="[>]",
            category="Sesión", aliases=("cola",), args_hint="[texto]", live=True)
        add("tareas", "Plan y cola", panel("Plan y cola"), icon="[=]", category="Agente",
            aliases=("tasks", "plan-cola"), live=True)
        add("stop", "Detener agente en ejecución", lambda _a="": self._stop_agent(),
            icon="[#]", category="Sesión", aliases=("detener",), live=True)
        add("compact", "Resumir la conversación para liberar espacio", self._command_compact,
            icon="[~]", category="Sesión", aliases=("compactar",), args_hint="[foco]")
        add("retry", "Reintentar último mensaje", lambda _a="": self._retry_last_prompt(self._last_prompt),
            icon="[>]", category="Sesión", aliases=("reintentar",))
        add("resume", "Continuar turno cortado", lambda _a="": self._retry_last_prompt(self._last_prompt, resume=True),
            icon="[>]", category="Sesión", aliases=("continuar",))
        add("models", "Modelos", self._command_models, icon="[=]", category="Modelo",
            aliases=("model", "modelo", "modelos"), args_hint="[modelo]", live=True)
        add("providers", "Configurar conexiones y modelos…", lambda _a="": self.open_providers(),
            icon="[*]", category="Modelo", aliases=("keys", "accounts", "conexiones"), live=True)
        add("effort", "Cambiar el effort del modelo…",
            lambda _a="": self.effort_chip.open() if hasattr(self, "effort_chip") else None,
            icon="[~]", category="Modelo", live=True)
        add("plan", "Modo PLAN", self._command_plan, icon="[=]", category="Agente",
            args_hint="[tarea]", live=True)
        add("coder", "Modo CODER", lambda _a="": self._set_mode("coder"), icon="[>]",
            category="Agente", live=True)
        add("mode", "Alternar modo PLAN / CODER", lambda _a="": self._toggle_mode(),
            icon="[~]", category="Agente", aliases=("modo",), live=True)
        add("permissions", "Permisos de aprobación", self._command_permissions, icon="[!]",
            category="Agente", aliases=("permisos",), args_hint="[ask|normal|discover|auto]", live=True)
        add("subagent", "Subagentes", panel("Subagentes"), icon="[*]", category="Agente",
            aliases=("subagentes", "subagents"), live=True)
        add("review", "Pedir revisión al agente", lambda a="": self._handle_prompt_submitted(
            "Revisa con evidencia y sin cambiar archivos: " + (a or "el cambio actual")),
            icon="[?]", category="Agente", aliases=("revisar",), args_hint="[qué]")
        add("idea", "Expandir una idea", lambda a="": self._handle_prompt_submitted(
            "Expande esta idea con opciones y riesgos: " + a) if a.strip() else
            self.chat.add_system_message("Uso: /idea <idea>"),
            icon="[*]", category="Agente", args_hint="<idea>", needs_args=True)
        add("checkpoints", "Checkpoints: deshacer o rehacer un turno",
            lambda _a="": self._command_checkpoints(), icon="[<<]",
            category="Workspace", aliases=("checkpoint",), live=True)
        add("undo", "Deshacer el último turno (primero te enseña los cambios)",
            lambda _a="": self._command_checkpoints("undo"), icon="[<<]",
            category="Workspace", aliases=("deshacer",), live=True)
        add("redo", "Rehacer el último turno deshecho",
            lambda _a="": self._command_checkpoints("redo"), icon="[>>]",
            category="Workspace", aliases=("rehacer",), live=True)
        for slash, title, tab in (("skills", "Skills", "skills"), ("hooks", "Hooks", "hooks"),
                                  ("memoria", "Memoria", "memoria")):
            if slash not in registry.names():
                add(slash, title, lambda _a="", t=tab: (self._show_destination("ISyMCP"), self.isymcp_panel.select_tab(t)),
                    icon="[*]", category="Managers", aliases=("memory",) if slash == "memoria" else (), live=True)
        if "mcp" not in registry.names():
            add("mcp", "Managers MCP", lambda _a="": (self._show_destination("ISyMCP"), self.isymcp_panel.select_tab("mcp")),
                icon="[*]", category="Managers", aliases=("isymcp", "managers"), live=True)
        for slash, title, dest, icon, aliases in (
            ("navegador", "Navegador", "Navegador", "[o]", ("browser",)),
            ("iphone", "iPhone", "iPhone", "[#]", ()),
            ("sistemas", "Sistemas", "Sistemas", "[*]", ("systems", "isyco")),
            ("ishyp", "ishyp", "ishyp", "[>]", ()),
            ("cases", "Casos/Audit", "Casos/Audit", "[=]", ("casos",)),
            ("audit", "Casos/Audit", "Casos/Audit", "[=]", ("auditoria",)),
            ("hive", "Hive/isymem", "Hive/isymem", "[*]", ()),
            ("isymem", "Hive/isymem", "Hive/isymem", "[*]", ()),
            ("gus", "GUS", "GUS", "[*]", ()),
            ("git", "GitHub y Git", "GitHub", "[+]", ("github",)),
            ("diff", "Diff", "Diff", "[+/-]", ()),
            ("cambios", "Cambios", "Cambios", "[+/-]", ("changes",)),
            ("procesos", "Procesos", "Procesos", "[>]", ("processes",)),
            ("terminal", "Terminal", "Terminal", "[>2]", ()),
            ("tools", "Herramientas", "Tool calls", "[*]", ("rtk", "herramientas")),
            ("evidence", "Evidencia", "Evidence", "[=]", ("evidencia",)),
            ("workspace", "Espacios", "Espacios", "[#]", ("context", "espacios")),
            ("settings", "Ajustes", "Ajustes", "[~]", ("ajustes", "config")),
            ("editor", "Editor", "Editor", "[=]", ()),
            ("tests", "Tests", "Tests", "[>]", ()),
        ):
            if slash not in registry.names():
                add(slash, title, panel(dest), icon=icon, category="Paneles",
                    aliases=tuple(a for a in aliases if a not in registry.names()), live=True)
        # Paneles restantes como slash generado (mismo destino que el rail).
        import re as _re, unicodedata as _ud
        for item in self.panel_bar.panels():
            title = item.title()
            slug = _re.sub(r"[^a-z0-9]+", "-", _ud.normalize("NFKD", title)
                           .encode("ascii", "ignore").decode().lower()).strip("-")
            if slug and slug not in registry.names():
                add(slug, self.panel_bar.display_name(title), panel(title), icon="[#]",
                    category="Paneles", live=True)
        add("open", "Abrir archivo del workspace", self._command_open_file, icon="[=]",
            category="Workspace", aliases=("abrir", "readme"), args_hint="[@archivo]", live=True)
        add("search", "Buscar en transcripts", self._command_search, icon="[?]",
            category="Workspace", aliases=("buscar",), args_hint="[texto]", live=True)
        add("open-workspace", "Abrir workspace…", lambda _a="": self._open_workspace(),
            icon="[#]", category="Workspace", aliases=("open-folder",), live=True)
        add("tree", "Mostrar/Ocultar Workspace (árbol)", lambda _a="": self._toggle_workspace(),
            icon="[#]", category="Workspace", aliases=("arbol",), live=True)
        add("drawer", "Mostrar/Ocultar navegación", lambda _a="": self._toggle_drawer(),
            icon="[#]", category="Workspace", live=True)
        add("commit", "Revisar y commitear en GitHub", lambda _a="": (
            self._show_destination("GitHub"),
            self.chat.add_system_message("[+/-] Commit: revisa el diff en GitHub/Cambios y confirma ahí; /commit no commitea a ciegas.")),
            icon="[+/-]", category="Workspace", live=True)
        add("doctor", "Diagnóstico local", self._command_doctor, icon="[+]",
            category="Sistema", aliases=("check",), live=True)
        add("shortcuts", "Atajos de teclado", lambda _a="": self.open_shortcuts(),
            icon="[?]", category="Sistema", aliases=("atajos",), live=True)
        add("close-panels", "Cerrar ventanas de panel", lambda _a="": self.close_all_panel_windows(),
            icon="[x]", category="Sistema", live=True)
        add("exit", "Salir de ISyCode IDE", lambda _a="": self.close(), icon="[x]",
            category="Sistema", aliases=("quit", "salir"), live=True)
        for spec in load_custom_commands(self.controller.working_dir, registry.names()):
            registry.register(spec)
        self._command_registry = registry
        return registry

    def _command_checkpoints(self, action="") -> None:
        self._show_destination("Checkpoints")
        if action == "undo":
            record = self.checkpoints_panel.select_latest(state="applied")
        elif action == "redo":
            record = self.checkpoints_panel.select_latest(state="undone")
        else:
            record = self.checkpoints_panel.select_latest()
        if action and record is None:
            self.chat.add_system_message(
                "[<<] No hay ningún turno que " + ("deshacer" if action == "undo" else "rehacer") + " en este proyecto.")
        elif action:
            self.chat.add_system_message(
                "[<<] Ya está elegido en Checkpoints: revisa los cambios y pulsa "
                + ("Deshacer." if action == "undo" else "Rehacer.")
                + " Solo regresan archivos del proyecto; lo que ya salió a internet o a GitHub, no.")

    def _note_person_edit(self, path: str) -> None:
        """What the person saves while an agent works is theirs: undoing the turn leaves it."""
        for worker in list(self._workers.values()):
            checkpoint_core.note_person_edit(getattr(worker, "checkpoint_turn", None), path)

    def _finish_checkpoint(self, worker) -> None:
        """Cierra el checkpoint del turno (tambien error/cancelado)."""
        turn = getattr(worker, "checkpoint_turn", None) if worker else None
        if turn is None:
            return
        worker.checkpoint_turn = None
        try:
            record = checkpoint_core.finish_turn(turn)
        except Exception as exc:  # el checkpoint jamas tumba el cierre
            record = None
            if self._is_current_worker(worker):
                self.chat.add_system_message(
                    f"[<<] No se pudo guardar el checkpoint de este turno ({type(exc).__name__}). "
                    "Los cambios quedaron hechos, pero no se podrán deshacer desde aquí.")
        if hasattr(self, "checkpoints_panel"):
            self.checkpoints_panel.refresh()
        if record is not None and self._is_current_worker(worker):
            if record.get("completeness") != "complete":
                self.chat.add_system_message(
                    "[<<] Este turno no se podrá deshacer: "
                    + checkpoint_core.explain(record.get("reasons")) + ".")
            else:
                self.chat.add_system_message(
                    f"[<<] Cambiaron {len(record.get('files', []))} archivo(s). Con /undo puedes deshacer este turno.")

    def _restore_draft(self, text: str) -> None:
        self.chat.input.setPlainText(text)
        self.chat.input.moveCursor(self.chat.input.textCursor().MoveOperation.End)
        self.chat.input.setFocus()

    def _keep_unsent(self, prompt: str, reason: str, *, send_anyway: bool = False) -> None:
        """Nothing was sent: the text stays in the box and the reason right above it."""
        self._restore_draft(prompt)

        def _send():
            self.chat.input.clear()
            self._handle_prompt_submitted(prompt, expanded=True)
        self.chat.set_composer_notice("unsent", reason, "Enviar como mensaje" if send_anyway else None,
                                      _send if send_anyway else None)

    def _dispatch_command(self, spec, args="", *, source="slash") -> bool:
        running = self._running_worker(self.controller.working_dir, self._session_id)
        if running is not None and not spec.live:
            self._restore_draft(f"/{spec.slash}" + (f" {args}" if args else ""))
            self.chat.add_system_message(
                f"/{spec.slash} espera a que termine el turno (no interrumpe el streaming); "
                "tu comando quedó en la caja. Los de vista/estado sí corren en vivo.")
            return False
        try:
            if spec.custom:
                append_composer_receipt(self.controller.working_dir, action="custom",
                                        name=spec.slash, approval="user", result="expanded",
                                        detail=source)
                self._handle_prompt_submitted(render_custom(spec, args), expanded=True)
            elif spec.handler is not None:
                spec.handler(args or "")
                append_composer_receipt(self.controller.working_dir, action="slash",
                                        name=spec.slash, approval="user", result="ok",
                                        detail=source)
            return True
        except Exception as exc:
            append_composer_receipt(self.controller.working_dir, action="slash",
                                    name=spec.slash, approval="user", result="error",
                                    detail=type(exc).__name__)
            self.chat.add_system_message(f"/{spec.slash} falló: {type(exc).__name__}: {exc}")
            return False

    def _insert_slash(self, spec) -> None:
        self.panel_bar.show_title("Conversaciones")
        self._restore_draft(f"/{spec.slash} ")

    def _composer_suggestions(self, text: str, cursor: int) -> list[dict]:
        before = (text or "")[:cursor]
        registry = self._command_registry or self._refresh_command_registry()
        import re as _re
        slash = _re.match(r"^/([a-z0-9_-]*)$", before, _re.IGNORECASE)
        if slash:
            return [{"label": f"{s.icon} /{s.slash}" + (f" {s.args_hint}" if s.args_hint else ""),
                     "detail": s.title + (" · en vivo" if s.live else "") +
                     (f" · {s.description}" if s.description else ""),
                     "insert": f"/{s.slash} ", "start": 0, "end": cursor}
                    for s in registry.search(slash.group(1), limit=12)]
        if before.startswith("!") and " " not in before:
            return [{"label": "[>2] !shell", "detail": "bash2 con aprobación y recibo",
                     "insert": "!", "start": 0, "end": cursor}]
        mention = _re.search(r"(?<![\w@/])@([A-Za-z0-9_.\-/]*)$", before)
        if mention:
            root = str(Path(self.controller.working_dir).resolve())
            if not self._composer_files_cache or self._composer_files_cache[0] != root:
                self._composer_files_cache = (root, scan_workspace_files(root))
            start = mention.start()
            return [{"label": f"[=] @{path}", "detail": "adjuntar archivo del workspace",
                     "insert": f"@{path} ", "start": start, "end": cursor}
                    for path in search_files(self._composer_files_cache[1], mention.group(1))]
        return []

    def _handle_prompt_submitted(self, prompt: str, *, expanded: bool = False) -> None:
        registry = self._refresh_command_registry() if not expanded else self._command_registry
        parsed = parse_prompt(prompt, registry.names() if registry else ())
        if not expanded and parsed.kind == "shell":
            self._run_shell_command(parsed.command)
            return
        if not expanded and parsed.kind == "unknown_slash":
            from difflib import get_close_matches
            near = get_close_matches(parsed.name, sorted(registry.names()), n=1, cutoff=0.6)
            self._keep_unsent(prompt, f"/{parsed.name} no es un comando"
                              + (f"; ¿querías /{near[0]}?" if near else " (con /help los ves todos)."),
                              send_anyway=True)
            return
        if not expanded and parsed.kind == "slash":
            spec = registry.get(parsed.name)
            if spec is not None:
                self._dispatch_command(spec, parsed.args, source="slash")
                return
        # Prompt normal o custom expandido: @archivo adjunta de forma segura.
        # Un @nombre que no es archivo (@pytest.fixture, @alguien) es texto normal.
        mentions, paths = [], []
        try:
            for mention in find_mentions(prompt, limit=200):
                try:
                    paths.append(str(resolve_mention(self.controller.working_dir, mention)))
                except MentionNotAFile:
                    continue
                mentions.append(mention)
        except ValueError as exc:
            self._keep_unsent(prompt, f"{exc}. No se envió nada.")
            return
        if len(mentions) > MAX_MENTIONS:
            self._keep_unsent(prompt, f"Son {len(mentions)} archivos con @ y caben {MAX_MENTIONS} por mensaje. "
                              "Quita algunos o mándalos en dos mensajes.")
            return
        if mentions:
            pending = {str(Path(a.get("path", "")).resolve())
                       for a in self.chat._pending_attachments if a.get("path")}
            fresh = [p for p in paths if p not in pending]
            if fresh:
                self.chat.attach_files(fresh)
            append_composer_receipt(self.controller.working_dir, action="mention",
                                    name=",".join(mentions)[:60], approval="user",
                                    result="attached", detail=f"{len(paths)} archivo(s)")
        self._start_agent(prompt)

    def _run_shell_command(self, command: str) -> None:
        command = (command or "").strip()
        if not command:
            self.chat.add_system_message("Uso: !<comando> · corre con bash2, aprobación y recibo.")
            return
        if self._running_worker(self.controller.working_dir, self._session_id) is not None:
            self._restore_draft("!" + command)
            self.chat.add_system_message("!shell espera a que termine el turno; tu comando quedó en la caja.")
            return
        if self._shell_process is not None:
            self._restore_draft("!" + command)
            self.chat.add_system_message("Ya hay un !shell corriendo; espera a que termine.")
            return
        answer = QMessageBox.warning(
            self, "¿Ejecutar !shell con bash2?",
            f"Workspace: {self.controller.working_dir}\n\n!{command}\n\n"
            "Corre con tus permisos normales vía bash2 --stream. La salida se te "
            "muestra aquí y no se manda al modelo. Queda recibo hash-chain sin "
            "guardar comando ni salida en claro. El modo auto no aprueba esto.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel)
        if answer != QMessageBox.StandardButton.Yes:
            append_composer_receipt(self.controller.working_dir, action="shell",
                                    approval="denied", result="denied", command=command)
            self._restore_draft("!" + command)      # it may have been a message, not a command
            return
        process = QProcess(self)
        from core.bash2 import agent_env as _agent_env
        _qenv = QProcessEnvironment()
        for _k, _v in _agent_env().items():
            _qenv.insert(_k, _v)
        process.setProcessEnvironment(_qenv)
        process.setWorkingDirectory(str(self.controller.working_dir))
        process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        state = {"command": command, "output": bytearray(), "truncated": False}
        self._shell_process, self._shell_state = process, state
        timer = QTimer(self); timer.setSingleShot(True); timer.setInterval(120_000)
        state["timer"] = timer
        def _read():
            chunk = bytes(process.readAllStandardOutput())
            room = 256_000 - len(state["output"])
            if room > 0:
                state["output"].extend(chunk[:room])
            if len(chunk) > room:
                state["truncated"] = True
        def _timeout():
            state["timeout"] = True
            process.kill()
        def _finished(exit_code, _status):
            timer.stop(); _read()
            output = bytes(state["output"])
            append_composer_receipt(
                self.controller.working_dir, action="shell", approval="approved",
                result="timeout" if state.get("timeout") else "ok" if exit_code == 0 else "error",
                exit_code=int(exit_code), command=command, output=output,
                detail="bash2 --stream")
            self.chat.add_user_message("!" + command)
            text = output.decode("utf-8", "replace")
            shown = text[:12_000] + ("\n…[salida recortada en pantalla]" if len(text) > 12_000 or state["truncated"] else "")
            self.chat.add_system_message(
                f"[>2] !shell · exit {exit_code}" + (" · timeout 120s" if state.get("timeout") else "") +
                (f"\n{shown}" if shown.strip() else "\n(sin salida)"))
            self._shell_process = self._shell_state = None
            process.deleteLater()
        process.readyReadStandardOutput.connect(_read)
        process.finished.connect(_finished)
        timer.timeout.connect(_timeout)
        append_composer_receipt(self.controller.working_dir, action="shell",
                                approval="approved", result="started", command=command,
                                detail="bash2 --stream")
        process.start("/bin/bash", ["-lc", bash2_wrapped(command)])
        timer.start()
        if not process.waitForStarted(3000):
            timer.stop(); self._shell_process = self._shell_state = None
            append_composer_receipt(self.controller.working_dir, action="shell",
                                    approval="approved", result="error", command=command,
                                    detail="no arrancó")
            self.chat.add_system_message("[>2] !shell no pudo arrancar; no se usó bash directo.")

    def open_quick_open(self, *, include_commands=False):
        """Paleta Ctrl+K/Ctrl+P: comandos del registro único + archivos."""
        from .palette import Command, QuickOpenDialog
        registry = self._refresh_command_registry()
        commands = []
        for panel in self.panel_bar.panels():
            t = panel.title()
            label = self.panel_bar.display_name(t)
            commands.append(Command(f"panel:{t}", label,
                                    lambda title=t: self._show_destination(title), t, (label, t)))
        for spec in registry.all():
            if spec.category == "Paneles":
                continue            # the page itself is already in the list
            def _run(_checked=False, spec=spec):
                if spec.custom or spec.needs_args:
                    self._insert_slash(spec)
                else:
                    self._dispatch_command(spec, "", source="palette")
            commands.append(Command(
                spec.id, f"{spec.title}  /{spec.slash}", _run,
                spec.match_text, (spec.slash, *spec.aliases, spec.title)))
        for panel in self.panel_bar.panels():
            t = panel.title()
            label = self.panel_bar.display_name(t)
            commands.append(Command(f"float:{t}", f"{label} · ventana aparte",
                                    lambda title=t: self.open_panel_window(title), t, (label, t)))
        dialog = QuickOpenDialog(
            self.controller.working_dir,
            on_open_file=self._open_file,
            actions=commands, include_commands=include_commands,
            parent=self,
        )
        if self._quick_open_dialog is not None:
            self._quick_open_dialog.deleteLater()
        self._quick_open_dialog = dialog
        dialog.show()
        return dialog

    def _build_central(self) -> None:
        self.panel_bar = DesktopShell()
        self._setup_panels()
        self.chat = ChatPanel()
        self.chat.provider_setup_requested.connect(self.open_providers)
        self.chat.change_requested.connect(self._inspect_change)
        self.chat.prompt_submitted.connect(self._handle_prompt_submitted)
        self.chat.input.textChanged.connect(lambda: self.chat.clear_composer_notice("unsent"))
        self.chat.grammar_requested.connect(self.open_command_palette)
        self.chat.message_retry_requested.connect(self._retry_from_message)
        self.chat.message_branch_requested.connect(self._branch_from_message)
        self.chat.stop_button.clicked.connect(self._stop_agent)
        self.chat.retry_now_requested.connect(self._retry_now)
        self.chat.input.escape_pressed.connect(self._escape_in_composer)
        self.chat.transcript_cleared.connect(self._tool_cards.clear)
        self.workspace = WorkspacePanel()
        self.workspace.set_root(self.controller.working_dir)
        self.chat.bay.set_project(self.controller.working_dir)
        self.workspace.file_open.connect(self._open_file)
        self.workspace.hide_requested.connect(self._toggle_workspace)
        self.panel_bar.build_workspace(self.chat, self.workspace, self.conversations_panel,
                                       self.editor_panel, self.changes_panel, self.diff_view)
        # Worktrees panel is optional until ui/panels/worktrees.py lands; wire it defensively
        # so the Status group shows it the moment the module exists.
        group = [("Status", "Estado"), ("Policy", "Políticas"), ("Resident", "Memoria local")]
        self.worktrees_panel = None
        try:
            from .panels.worktrees import WorktreesPanel  # type: ignore[attr-defined]
        except ImportError:
            WorktreesPanel = None  # type: ignore[assignment,misc]
        if WorktreesPanel is not None:
            try:
                self.worktrees_panel = WorktreesPanel(self.controller)
                if hasattr(self.worktrees_panel, "worktree_open_requested"):
                    self.worktrees_panel.worktree_open_requested.connect(self._switch_workspace)
                self.worktrees_panel.set_repo(self.controller.working_dir)
                self.panel_bar.add_panel("Worktrees", self.worktrees_panel, status="")
                group.append(("Worktrees", "Worktrees"))
            except Exception:  # pragma: no cover - a broken optional panel must not kill the UI
                self.worktrees_panel = None
        self.panel_bar.group_pages(group)
        self.panel_bar.finish_pages()
        if hasattr(self.workspace, "git_state_changed"):
            self.workspace.git_state_changed.connect(self._refresh_local_git_indicator)
        self.panel_bar.gus_requested.connect(self._open_gus_home)
        self.panel_bar.view_changed.connect(self._remember_view)
        self.panel_bar.side_changed.connect(self._remember_side)
        self.main_split = self.panel_bar.columns
        self.setCentralWidget(self.panel_bar)

    def _setup_panels(self) -> None:
        """Create all technical panels and add them as collapsible drawers."""

        self.conversations_panel = ConversationsPanel(self.controller)
        self.conversations_panel.new_requested.connect(self._new_session)
        self.conversations_panel.session_selected_in.connect(self._select_sidebar_session)
        self.conversations_panel.pr_requested.connect(self._open_pr_from_branch)
        self.conversations_panel.add_folder_requested.connect(self._add_folder_from_sidebar)
        self.conversations_panel.folder_open_requested.connect(self._open_folder_from_sidebar)
        self.conversations_panel.folder_remove_requested.connect(self._remove_folder_from_sidebar)
        self.conversations_panel.new_in_folder.connect(self._new_session_in_folder)
        self.conversations_panel.rename_requested.connect(self._rename_conversation)
        self.conversations_panel.duplicate_requested.connect(self._duplicate_conversation)
        self.conversations_panel.delete_requested.connect(self._delete_conversation)
        self.conversations_panel.groups_provider = self._conversation_groups
        self.panel_bar.add_panel("Conversaciones", self.conversations_panel, status="")

        self.github_panel = GitHubPanel(self.controller, busy_guard=self._agent_busy_for)
        self.github_panel.model_selection = lambda: (self.provider_combo.currentData(), self.model_combo.currentText())
        self.github_panel.folder_open_requested.connect(self._switch_workspace)
        self.github_panel.project_status_changed.connect(self._project_git_status)
        self.github_panel.project_state_changed.connect(self._project_git_state)
        self.github_panel.prompt_requested.connect(self._take_github_prompt)
        self.panel_bar.add_panel("GitHub", self.github_panel, status="")

        self.systems_panel = SystemsPanel(self.controller)
        self.panel_bar.add_panel("Sistemas", self.systems_panel, status="")

        # Paneles propios ISyCo: lectura honesta, sin revivir nada.
        self.ishyp_panel = IshypPanel(self.controller)
        self.panel_bar.add_panel("ishyp", self.ishyp_panel, status="")
        self.cases_audit_panel = CasesAuditPanel(self.controller)
        self.panel_bar.add_panel("Casos/Audit", self.cases_audit_panel, status="")
        self.hive_panel = HivePanel(self.controller)
        self.panel_bar.add_panel("Hive/isymem", self.hive_panel, status="")
        self.gus_panel = GusPanel(self.controller)
        from .gus_tasks import GusTasks
        from PySide6.QtWidgets import QTabWidget
        tabs = QTabWidget()
        tabs.addTab(GusTasks(self), "Tareas de GUS")
        tabs.addTab(self.gus_panel, "Mantenimiento")
        self.panel_bar.add_panel("GUS", tabs, status="")
        self.gus_tasks = GusTasks(self)
        self.panel_bar.add_panel("Tareas", self.gus_tasks, status="")

        self.processes_panel = ProcessesPanel(self.controller)
        self.panel_bar.add_panel("Procesos", self.processes_panel, status="")
        from .panels.spaces import SpacesPanel
        self.spaces_panel = SpacesPanel(self.controller, lambda path:
            self._agent_busy_for(path) or self.github_panel._writing(str(path)))
        self.spaces_panel.changed.connect(self._refresh_spaces)
        self.panel_bar.add_panel("Espacios", self.spaces_panel, status="")
        self.github_panel.processes_requested.connect(lambda: self.panel_bar.show_title("Procesos"))
        self._process_badge = QTimer(self)
        self._process_badge.setInterval(1000)
        self._process_badge.timeout.connect(
            lambda: self.panel_bar.set_nav_badge("Procesos", self.processes_panel.registry.active_count()))
        self._process_badge.start()

        # Editor panel
        self.editor_panel = EditorPanel(self.controller)
        self.editor_panel.content_changed.connect(self._refresh_diff)
        self.editor_panel.saved.connect(self._note_person_edit)
        self.editor_collapsible = self.panel_bar.add_panel(
            "Editor", self.editor_panel, status="")
        self.editor_collapsible.toggled.connect(
            lambda expanded: self.editor_collapsible.set_status(
                self.editor_panel.current_path.name if self.editor_panel.current_path else "") if expanded else "")

        # Tool calls panel
        self.tools_panel = ToolsPanel(controller=self.controller)
        self.tools_panel.model_selection = lambda: (self.provider_combo.currentData(), self.model_combo.currentText())
        self.tools_collapsible = self.panel_bar.add_panel(
            "Tool calls", self.tools_panel, status="")

        self.changes_panel = ChangesPanel(self.controller)
        self.changes_collapsible = self.panel_bar.add_panel("Cambios", self.changes_panel, status="")

        self.checkpoints_panel = CheckpointsPanel(self.controller)
        self.checkpoints_panel.busy_guard = lambda: self._agent_busy_for(
            self.controller.working_dir)
        self.checkpoints_collapsible = self.panel_bar.add_panel(
            "Checkpoints", self.checkpoints_panel, status="")
        self.checkpoints_panel.count_changed.connect(
            lambda n: self.panel_bar.set_nav_badge("Checkpoints", n))

        self.isymcp_panel = ISyMCPControlPanel(self.controller)
        self.isymcp_collapsible = self.panel_bar.add_panel("ISyMCP", self.isymcp_panel, status="")

        # Diff panel
        self.diff_view = QWidget()
        self.diff_browser = self._build_diff_browser()
        self.diff_collapsible = self.panel_bar.add_panel(
            "Diff", self.diff_view, status="")

        # Tests panel
        self.tests_panel = TestsPanel(self.controller)
        self.tests_panel.busy_guard = lambda: (
            self._agent_busy_for(self.controller.working_dir) or self._github_busy())
        self.tests_panel.result_ready.connect(self._host_tool_finished)
        self.changes_panel.busy_guard = lambda: (
            self._agent_busy_for(self.controller.working_dir)
            or self._github_busy() or self._host_tool_busy())
        self.tests_collapsible = self.panel_bar.add_panel(
            "Tests", self.tests_panel, status="")

        # Evidence panel
        self.evidence_panel = EvidencePanel(self.controller)
        self.evidence_collapsible = self.panel_bar.add_panel(
            "Evidence", self.evidence_panel, status="")

        # Policy panel
        self.policy_panel = PolicyPanel(self.controller)
        self.policy_collapsible = self.panel_bar.add_panel(
            "Policy", self.policy_panel, status="")

        # Resident panel
        self.resident_panel = ResidentPanel(self.controller)
        self.resident_collapsible = self.panel_bar.add_panel(
            "Resident", self.resident_panel, status="")

        # Config panel
        self.config_panel = ConfigPanel(self.controller)
        self.config_panel.subscriptions.busy_guard = self._agent_busy
        self.config_panel.providers_changed.connect(self._refresh_provider_models)
        if hasattr(self.config_panel, "models_discovered"):
            self.config_panel.models_discovered.connect(self._on_models_discovered)
        if os.environ.get("QT_QPA_PLATFORM") != "offscreen":
            QTimer.singleShot(250, self._trigger_active_provider_discovery)
        self.config_collapsible = self.panel_bar.add_panel(
            "Config", self.config_panel, status="")

        self.modelo_panel = ModeloPanel(self.controller)
        self.panel_bar.add_panel("Modelo", self.modelo_panel, status="")
        self.config_panel.providers_changed.connect(self.modelo_panel.refresh_providers)
        self.modelo_panel.saved.connect(lambda _provider, _model: self.effort_chip.refresh())

        # Terminal panel
        self.terminal_panel = TerminalPanel(self.controller)
        self.terminal_collapsible = self.panel_bar.add_panel(
            "Terminal", self.terminal_panel, status="")
        self.terminal_panel.conversation_provider = lambda: (
            (self._session_id, str(self.controller.working_dir)) if self._session_id else None)
        self.terminal_panel.agent_notice.connect(self._tell_agent_command)
        self.terminal_panel.request_arrived.connect(self._terminal_request_arrived)
        self.terminal_panel.options_changed.connect(self._remember_side)
        # The agent can leave a request in the person's terminal; it never writes there.
        self.controller.terminal_host = self.terminal_panel

        self.navegador_panel = NavegadorPanel(self.controller)
        self.navegador_collapsible = self.panel_bar.add_panel(
            "Navegador", self.navegador_panel, status="")
        self.navegador_panel.agent_activity.connect(lambda text: self.panel_bar.reveal_side("Navegador", text))
        # «Dar permisos» se ata a la conversacion actual, no a todas.
        self.navegador_panel.session_provider = lambda: self._session_id
        # Host gráfico del navegador: solo si WebEngine está presente.
        self.controller.browser_host = (
            self.navegador_panel if self.navegador_panel.available else None)

        self.iphone_panel = IPhonePanel(self.controller)
        self.iphone_collapsible = self.panel_bar.add_panel(
            "iPhone", self.iphone_panel, status="")
        self.iphone_panel.agent_activity.connect(lambda text: self.panel_bar.reveal_side("iPhone", text))
        # Host del iPhone: solo si el hub ISyMCP está presente; la sesión
        # de espejo la inicia el humano en el panel derecho.
        self.controller.iphone_host = (
            self.iphone_panel.host if self.iphone_panel.available else None)

        self.subagentes_panel = SubagentesPanel(self.controller)
        self.subagentes_collapsible = self.panel_bar.add_panel(
            "Subagentes", self.subagentes_panel, status="")
        self.config_panel.providers_changed.connect(
            self.subagentes_panel.refresh_providers)

        self.plan_cola_panel = PlanColaPanel(self.controller)
        self.plan_cola_panel.session_provider = lambda: self._session_id
        self.plan_cola_panel.running_provider = lambda: bool(
            self._running_worker(self.controller.working_dir, self._session_id))
        self.plan_cola_panel.groups_provider = self._conversation_groups
        self.plan_cola_panel.dispatch_requested.connect(self._dispatch_queued_prompt)
        self.plan_cola_panel.queue_changed.connect(self._sync_plan_queue_ui)
        self.plan_cola_panel.plan_approved.connect(self._tell_plan_approved)
        self.panel_bar.add_panel("Plan y cola", self.plan_cola_panel, status="")

        self.settings_panel = SettingsPanel(self.controller)
        self.settings_panel.appearance_changed.connect(self._apply_appearance)
        self.settings_panel.migration_done.connect(self._migration_finished)
        self.settings_panel.workspace_change_requested.connect(self._open_workspace)
        self.settings_panel.restart_requested.connect(self._restart)
        self.settings_panel.busy_guard = lambda: self._agent_busy() or self._github_busy() or self._host_tool_busy()
        self.panel_bar.add_panel("Ajustes", self.settings_panel, status="")

        # Status panel
        self.status_panel = StatusPanel(self.controller)
        self.status_collapsible = self.panel_bar.add_panel(
            "Status", self.status_panel, status="")

    def _build_diff_browser(self):
        from PySide6.QtWidgets import QHBoxLayout, QPushButton, QTextBrowser, QVBoxLayout
        widget = self.diff_view
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        hdr_row = QHBoxLayout()
        label = QLabel("DIFF EN TIEMPO REAL (VS ÚLTIMO ESTADO GUARDADO)")
        theme.set_role(label, "sectionLabel")
        hdr_row.addWidget(label)
        hdr_row.addStretch(1)

        help_btn = QPushButton("?")
        help_btn.setObjectName("helpButton")
        help_btn.setToolTip(
            "Diff: Compara las modificaciones actuales en el editor contra la versión guardada en disco\n"
            "mostrando adiciones en verde y eliminaciones en rojo."
        )
        hdr_row.addWidget(help_btn)
        layout.addLayout(hdr_row)

        browser = QTextBrowser()
        layout.addWidget(browser)
        return browser

    def _build_statusbar(self) -> None:
        self.status_label = QLabel()
        self.statusBar().addWidget(self.status_label, stretch=1)
        self.context_meter = TokenMeter()
        self._model_window: tuple = ("", "", None)
        self.chat.set_meter(self.context_meter)
        self.context_meter.setVisible(False)
        self.git_notice = QLabel("Git")
        theme.set_role(self.git_notice, "muted")
        self.git_notice.setCursor(Qt.CursorShape.PointingHandCursor)
        self.git_notice.mousePressEvent = lambda e: e.button() == Qt.MouseButton.LeftButton and self.panel_bar.show_title("GitHub")
        self.statusBar().addPermanentWidget(self.git_notice)
        self._update_statusbar()

    def _update_context_meter(self, tokens: int) -> None:
        """Estimated context until a provider reports real input usage."""
        from core.token_usage import context_limit
        provider = self.provider_combo.currentData() or ""
        model = self.model_combo.currentText()
        book = self.context_meter.book
        reported = book.conversation.last_input_tokens
        # This runs for every fragment of a stream: the window is looked up once per model.
        if self._model_window[:2] != (provider, model):
            self._model_window = (provider, model, context_limit(provider, model))
        limit = self._model_window[2]
        if reported is not None:
            self.context_meter.set_context(reported, limit, False)
        else:
            self.context_meter.set_context(tokens, limit, True)

    def _refresh_model_window(self) -> None:
        self._model_window = ("", "", None)
        self._update_context_meter(self._total_tokens_estimated)

    def _on_usage_reported(self, event: dict) -> None:
        self.context_meter.answered(event)
        self._update_context_meter(self._total_tokens_estimated)

    def _on_meter_progress(self, event: dict) -> None:
        if event.get("phase") in {"retrying", "compacting"} and event.get("note"):
            self.context_meter.pause(event["note"])
        elif event.get("phase") in {"provider_wait", "tool"}:
            self.context_meter.pause("")
        self.systems_panel.set_activity(event.get("phase", ""), event.get("tool", ""))

    def _project_git_status(self, status) -> None:
        if status is None:
            self.git_notice.setText("Git sin comprobar")
            self.git_notice.setToolTip("La última consulta falló o se canceló. Comprueba el remoto otra vez.")
            self.workspace.git_label.setText("Git · sin comprobar")
            return
        self.git_notice.setText(f"{status.branch or 'Git'} · {status.behind} por bajar · {status.ahead} por subir" if status.behind is not None else "Git sin comprobar")
        self.git_notice.setToolTip(f"{status.folder} · {status.branch}\nComprobado: {status.checked or 'sin consulta reciente'}\nCambios locales: {status.local_changes}")
        self.workspace.git_label.setText(status.branch or "HEAD separado")
        self.workspace.git_label.setToolTip(f"{status.local_changes} cambios locales · {status.upstream}\n{self.git_notice.text()}")

    def _project_git_state(self, state) -> None:
        """What the folder says by itself. It counts a push made from Bash or a terminal."""
        words = [state.branch or "HEAD separado"]
        if state.behind is not None:
            words.append(f"{state.behind} por bajar")
        if state.ahead is not None:
            words.append(f"{state.ahead} por subir")
        self.git_notice.setText(" · ".join(words))
        self.git_notice.setToolTip(f"{state.folder}\nCambios que caben en un commit: {state.pending}" + (f" · excluidos: {state.excluded}" if state.excluded else ""))
        self.workspace.git_label.setText(state.branch or "HEAD separado")
        self.workspace.git_label.setToolTip(f"{state.pending} cambios locales\n{self.git_notice.text()}")

    def _load_appearance(self) -> None:
        try:
            self._apply_appearance(self.ui_preferences.load())
        except (OSError, ValueError):
            self.chat.add_system_message("No se pudieron leer los ajustes de interfaz; se conserva el archivo existente.")

    def _apply_appearance(self, values) -> None:
        motion().set_level(values.get("animations", "auto"))
        font = self.editor_panel.editor.font()
        font.setPointSize(values["editor_font_size"])
        self.editor_panel.editor.setFont(font)
        self.panel_bar.set_view(values["view"], notify=False)

    def _restore_side(self) -> None:
        """The right panel comes back as it was left."""
        try:
            values = self.ui_preferences.load()
        except (OSError, ValueError):
            return
        self.terminal_panel.set_options(values["terminal_tell"], values["terminal_output"])
        self.panel_bar.set_side_width(values["side_width"])
        if values["side_open"]:
            self.panel_bar.open_side(values["side_tab"], remember=False)

    def _remember_side(self, values: dict) -> None:
        self._side_pending = {**getattr(self, "_side_pending", {}), **values}
        if not hasattr(self, "_side_timer"):
            self._side_timer = QTimer(self)
            self._side_timer.setSingleShot(True)
            self._side_timer.setInterval(400)       # dragging the edge saves once, at the end
            self._side_timer.timeout.connect(self._save_side)
        self._side_timer.start()

    def _save_side(self) -> None:
        pending, self._side_pending = getattr(self, "_side_pending", {}), {}
        try:
            if pending:
                self.ui_preferences.save(**pending)
        except (OSError, ValueError):
            pass    # the panel works the same; only the memory of its place is lost

    # --- the person's terminal tells the agent -------------------------------

    def _terminal_request_arrived(self, request: dict) -> None:
        self.panel_bar.reveal_side("Terminal", "te pide correr un comando")
        if request["conversation"] == self._session_id:
            self.chat.add_system_message(
                f"[>2] El agente te dejó un comando en la Terminal, a la derecha: {request['command']}\n"
                "Si lo corres, sabrá cómo terminó.")
        else:
            self.statusBar().showMessage("Otra conversación te dejó un comando en la Terminal.", 12000)

    def _tell_agent_command(self, notice: dict) -> None:
        """Working: it enters as a steer. Idle: it opens a turn. Elsewhere: it waits for that conversation."""
        session, folder, text = notice["session"], Path(notice["workspace"]), notice["text"]
        from core.plan_queue import PlanQueueStore
        store = PlanQueueStore(folder)
        running = self._running_worker(folder, session)
        try:
            item = store.enqueue(session, text, kind="steer" if running is not None else "queue")
        except ValueError as exc:
            self.chat.add_system_message(f"[>2] No se pudo avisar al agente: {exc}.")
            return
        here = session == self._session_id and folder.resolve() == self.controller.working_dir.resolve()
        if running is not None:
            self._terminal_steers.setdefault(self._worker_key(folder, session), []).append(item["id"])
            if here:
                self._sync_plan_queue_ui()
        elif here:
            self._dispatch_queued_prompt(item["id"])
        else:
            self._terminal_waiting.setdefault(session, []).append(item["id"])
            self.statusBar().showMessage("El aviso de la terminal espera en su conversación; se manda al abrirla.", 12000)

    def _terminal_steers_left(self, worker) -> None:
        """The turn ended before reading them: they become the next turn instead of staying behind."""
        from core.plan_queue import PlanQueueStore
        for item_id in self._terminal_steers.pop(self._worker_key(worker.working_dir, worker.session_id), []):
            try:
                PlanQueueStore(Path(worker.working_dir)).update_queue(worker.session_id, item_id, kind="queue")
            except ValueError:
                continue    # the agent did read it
            if not self._is_current_worker(worker):
                self._terminal_waiting.setdefault(worker.session_id, []).append(item_id)

    def _send_waiting_notices(self) -> None:
        if self._running_worker(self.controller.working_dir, self._session_id):
            return      # its own turn end sends them
        for item_id in self._terminal_waiting.pop(self._session_id, []):
            if not self._dispatch_queued_prompt(item_id):
                break

    def _remember_view(self, view) -> None:
        try:
            prefs = self.ui_preferences.load()
            if prefs["remember_view"] and prefs.get("view") != view:
                self.ui_preferences.save(view=view)
                self.settings_panel.refresh()
        except (OSError, ValueError):
            self.chat.add_system_message("La vista cambió; no se pudo guardar la preferencia.")

    def _migration_finished(self) -> None:
        self._refresh_provider_models()
        self.config_panel.refresh()
        self.conversations_panel.refresh()
        self.changes_panel.refresh()
        self.tools_panel.refresh_settings()
        self._update_statusbar()

    def _switch_draft(self, session, previous_folder=None) -> None:
        folder = self.controller.working_dir
        self.chat.switch_draft(self._worker_key(previous_folder or folder, self._session_id),
                               self._worker_key(folder, session))
        self._last_prompt = ""

    def _new_session(self) -> None:
        self._switch_draft(None)
        # A running turn keeps going in its own branch; this only opens a new one.
        self._worker = None
        self.chat.set_status_ready()
        self.chat.clear_steer_queue()
        self._set_permissions("normal")
        self._bash_allow_session = None
        self._session_id = None
        self.conversations_panel.set_current(None, str(self.controller.working_dir.resolve()),
                                             draft=True, reveal=True)
        self.panel_bar.show_title("Conversaciones")
        self.chat.input.setFocus()
        self._provider_replacement_required = False
        self.panel_bar.conversation_title.setText("Nueva conversación")
        self.chat.clear_log()
        self._total_tokens_estimated = 0
        self.context_meter.reset()
        self._update_context_meter(0)
        self.chat.add_system_message("Nueva sesión iniciada.")
        self._sync_permissions()
        self._restore_approvals()
        self.controller.ui_state_bus.emit("session_changed", session=None)
        self._sync_plan_queue_ui()
        self._update_statusbar()

    @staticmethod
    def _reasoning_status(event: dict) -> str:
        return "guardado · " + _status_es(event.get("status", "parcial")) + (" · vista limitada" if event.get("truncated") else "")

    def _inspect_change(self, identifier: str) -> None:
        self.open_panel_window("Cambios")
        self.changes_panel.select_change(identifier)

    def _replay_turn_events(self, events: list[dict]) -> None:
        paths = {e.get("proposal_id"): e.get("paths") for e in events if e["type"] == "proposal_prepared"}
        decisions = []
        for item in events:
            if item["type"] == "user_attachments":
                continue  # shown on the user's bubble
            if item["type"] == "proposal_decided":
                identifier = item.get("proposal_id", "")
                decisions.append((identifier, _status_es(item.get("status", "desconocido")),
                                  paths.get(identifier) or item.get("paths") or []))
            elif item["type"] == "provider_reasoning":
                self.chat.start_assistant_stream()
                self.chat.append_reasoning(item.get("text", ""))
                self.chat.end_assistant_stream(self._reasoning_status(item))
            elif item["type"] == "agent_failed":
                self.chat.add_system_message(item.get("code", "AGENT_INTERNAL_ERROR") + " · " + item.get("message", "") + " · paso " + str(item.get("step", "?")))
            elif item["type"] == "compaction":
                self._draw_compaction(item)
            elif item["type"] == "command_decided":
                self.chat.add_system_message("Comando · " + _status_es(item.get("status", "desconocido")) + " · permiso " + item.get("scope", "sin permiso"))
        if decisions:
            self.chat.add_change_summary(decisions)

    def _select_sidebar_session(self, folder: str, session_id: str) -> None:
        if session_id == self._session_id and Path(folder).resolve() == self.controller.working_dir.resolve():
            self.panel_bar.show_title("Conversaciones")
            self.chat.input.setFocus()
            return
        self._resume_session(session_id, folder=folder)

    def _resume_session(self, session_id: str, folder: str | None = None, *, reveal=False) -> None:
        if folder and Path(folder).resolve() != self.controller.working_dir.resolve():
            self._switch_workspace(folder, animate=False)
            if Path(folder).resolve() != self.controller.working_dir.resolve():
                return  # switch refused (dirty editor / Git writing); said why there
        selected = next((item for item in self.controller.conversations.list()
                         if item["id"] == session_id), None)
        if selected is None:
            return
        self._set_permissions("normal")
        self._bash_allow_session = None
        self._bash_allow_sessions.discard(
            (session_id, str(self.controller.working_dir.resolve())))
        self._switch_draft(session_id)
        self._session_id = session_id
        self._worker = self._running_worker(self.controller.working_dir, session_id)
        trail = getattr(self._worker, "trail", None)
        if trail is not None and trail.closed:
            self._worker = trail = None  # it said its last word: the store already has all of it
        self.conversations_panel.set_current(session_id, str(self.controller.working_dir.resolve()),
                                             reveal=reveal)
        self.panel_bar.conversation_title.setText(selected["title"])
        self.chat.clear_steer_queue()
        self.chat.clear_log()
        self._provider_replacement_required = True
        self.provider_combo.blockSignals(True)
        self.provider_combo.setCurrentIndex(-1)
        self.provider_combo.blockSignals(False)
        self.model_combo.clear()
        try:
            saved_config = self.controller.provider_registry.get_config(selected["provider"], selected["model"])
            if selected["protocol"] and saved_config.provider_type != selected["protocol"]:
                raise ValueError("El protocolo guardado cambió.")
            index = self.provider_combo.findData(selected["provider"])
            if index < 0:
                raise ValueError("El provider guardado no está disponible.")
            self.provider_combo.setCurrentIndex(index)
            if self.model_combo.findText(selected["model"]) < 0:
                self.model_combo.addItem(model_icon(selected["model"]), selected["model"])
            self.model_combo.setCurrentText(selected["model"])
        except ValueError:
            self.chat.add_system_message("La conexión o el modelo guardados ya no están disponibles. Elige otros junto a la caja de texto antes de enviar; la conversación seguirá con los que elijas.")
        transcript = self.controller.conversations.transcript(session_id)
        self.context_meter.reset()
        events = self.controller.conversations.events(session_id)
        for event in events:
            payload = event.get("payload") or {}
            if payload.get("type") == "usage":
                self.context_meter.book.record(payload.get("provider", ""),
                                               payload.get("model", ""),
                                               payload.get("usage"))
        counted = {event.get("turn") for event in events
                   if (event.get("payload") or {}).get("type") == "usage"}
        for turn in {item.get("turn") for item in transcript if item["role"] == "assistant"} - counted:
            self.context_meter.book.missing()
        self.context_meter.book.begin_turn()
        status = self.controller.conversations.turn_status(session_id)
        # Events (saved reasoning, decisions, failures) belong to a turn: replay them inside
        # that turn instead of piling them up after the whole transcript.
        events_by_turn: dict[str, list[dict]] = {}
        for event in events:
            events_by_turn.setdefault(event.get("turn") or "", []).append(event)
        wires = self.controller.conversations.turn_wires(session_id)
        answered = {item.get("turn") for item in transcript if item["role"] == "assistant"}
        tokens = 0
        last_user_prompt = ""
        from core.conversations import replay_segments
        from core.recommendations import split_recommendations

        def replay(segments, entries, fallback=""):
            reasoning = [e["payload"] for e in entries if e["payload"]["type"] == "provider_reasoning"]
            if segments or reasoning or fallback:
                self.chat.start_assistant_stream()
                for event in reasoning:
                    self.chat.append_reasoning(event.get("text", ""))
                shown_text = False
                for segment in segments:
                    if segment["kind"] == "tool":
                        self.chat.add_replayed_tool(segment)
                    elif segment["kind"] == "steer":
                        self.chat.end_assistant_stream()
                        self.chat.add_user_message(segment["text"])
                        self.chat.start_assistant_stream()
                    elif segment["text"].strip():
                        self.chat.append_chunk(segment["text"])
                        shown_text = True
                if not shown_text and fallback:
                    self.chat.append_chunk(fallback)
                self.chat.end_assistant_stream(self._reasoning_status(reasoning[-1]) if reasoning else
                                               "turno cerrado · puede ser parcial")
            self._replay_turn_events([e["payload"] for e in entries
                                      if e["payload"]["type"] not in {"provider_reasoning", "tool_started",
                                                                       "tool_finished", "usage"}])

        # What is drawn, turn by turn: the records retry and branch count, and how to draw it.
        turns: list[tuple[list[dict], list]] = []

        def add(record, draw, *, opens=False):
            if opens or not turns:
                turns.append(([], []))
            if record is not None:
                turns[-1][0].append(record)
            turns[-1][1].append(draw)

        # A turn has one merged assistant row. When the wire has the exact
        # interleaving, render it once after the prompt instead of duplicating
        # steers before or after that merged row.
        replayed = set()
        # A /compact turn has no messages: its capsule draws where it
        # happened (through_seq), not piled after the whole transcript,
        # and its folded wire is never replayed as if it were new text.
        compactions = []
        for turn_id, entries in list(events_by_turn.items()):
            found = [e["payload"] for e in entries
                     if e["payload"].get("type") == "compaction"]
            if found:
                compactions.append((found[0].get("through_seq") or 0, found[0]))
                events_by_turn.pop(turn_id, None)
        compactions.sort(key=lambda item: item[0])
        all_compactions = list(compactions)
        def flush_compactions(before_seq=None):
            while compactions and (before_seq is None or compactions[0][0] < before_seq):
                _through, payload = compactions.pop(0)
                add(None, partial(self._draw_compaction, payload))
        running = getattr(self._worker, "saved_turn_id", "") if trail is not None else ""
        if trail is not None and not running and status == "running" and transcript:
            running = transcript[-1].get("turn") or ""  # begun this very instant
        running_drawn = False
        for item in transcript:
            flush_compactions(item.get("seq") or 0)
            content = item.get("content") or ""
            turn = item.get("turn") or ""
            tokens += max(1, len(content) // 4) if content else 0
            if turn in replayed:
                continue
            record = {"role": item["role"], "content": split_recommendations(content)[0]}
            if item["role"] == "user":
                last_user_prompt = content
                entries = events_by_turn.get(turn, [])
                attached = [path for event in entries if event["payload"]["type"] == "user_attachments"
                            for path in event["payload"].get("paths", [])]
                add(record, partial(self.chat.add_user_message, content, attachments=attached or None), opens=True)
                if turn and turn == running:
                    # Its text and calls come from the trail; the store only has part of them.
                    replayed.add(turn)
                    events_by_turn.pop(turn, None)
                    running_drawn = True
                elif turn and (turn not in answered or any(e["payload"]["type"] == "user_steer" for e in entries)):
                    segments = replay_segments(wires.get(turn, []), entries)
                    if any(s["kind"] == "steer" for s in segments) and (
                            turn not in answered or any(s["kind"] == "text" for s in segments)):
                        replayed.add(turn)
                        add(None, partial(replay, segments, events_by_turn.pop(turn, [])))
                    elif turn not in answered:
                        add(None, partial(replay, segments, events_by_turn.pop(turn, [])))
            elif item["role"] == "assistant":
                entries = events_by_turn.pop(turn, []) if turn else []
                add(record, partial(replay, replay_segments(wires.get(turn, []), entries), entries, content))
        flush_compactions()
        for turn, entries in events_by_turn.items():
            if turn != running:
                add(None, partial(replay, replay_segments(wires.get(turn, []), entries), entries))
        if trail is not None and not running_drawn:  # so new that the store has not begun it yet
            last_user_prompt = self._worker.prompt
            add({"role": "user", "content": last_user_prompt},
                partial(self.chat.add_user_message, last_user_prompt, attachments=getattr(self._worker, "attachments", None) or None),
                opens=True)
        if all_compactions:
            # The meter estimates what the next turn sends: the capsule plus
            # whatever was said after it, not the whole original transcript.
            through, payload = all_compactions[-1]
            tokens = payload.get("tokens_after_est") or tokens
            tokens += sum(max(1, len(item.get("content") or "") // 4)
                          for item in transcript if (item.get("seq") or 0) > through)
        self.chat.show_saved_turns([(records, partial(_draw_all, steps)) for records, steps in turns])
        self._last_prompt = last_user_prompt
        self.controller.ui_state_bus.emit("session_changed", session=session_id)
        self._total_tokens_estimated = tokens
        self._update_context_meter(tokens)
        if self._worker is not None:
            self.chat.live = True
            self.chat.set_status_working()
            self.context_meter.begin_turn()  # reset above left it at rest: the wave and tok/s go on
            self._sync_plan_queue_ui()
            self.chat.add_system_message("Este turno sigue corriendo en esta conversación; puedes escribir un steer o cambiar de branch sin detenerlo.")
            if trail is not None:
                self._redraw_running_turn(trail)
                if trail.progress:
                    self.chat.set_agent_progress(trail.progress)
        elif status in {"interrupted", "cancelled", "failed"}:
            actions = []
            if last_user_prompt:
                actions.append(("Reintentar último turno", lambda p=last_user_prompt: self._retry_last_prompt(p)))
            actions.append(("Abrir proyecto…", self._open_workspace))
            self.chat.add_recovery_card(
                f"El último turno quedó {status}",
                "Puedes reintentar el último mensaje en el proyecto activo o abrir una carpeta de proyecto concreta antes de continuar.",
                actions,
            )
        self._sync_plan_queue_ui()
        if self._worker is None:
            self.chat.set_status_ready()
        self.chat.input.setFocus()
        self._sync_permissions()
        self._restore_approvals()
        self.chat._scroll_to_bottom_forced()
        # Entering a chat from the sidebar must land on that chat, whatever
        # page/view was in front: resuming into a hidden chat looked like
        # the IDE wanted to open yet another conversation.
        self.panel_bar.show_title("Conversaciones")
        # A terminal notice that waited for this chat goes out now, once it is fully on screen.
        QTimer.singleShot(0, self, self._send_waiting_notices)

    # --- provider / model selection ------------------------------------

    def _refresh_provider_models(self) -> None:
        current_provider = self.provider_combo.currentData()
        current_model = self.model_combo.currentText()
        self.provider_combo.blockSignals(True)
        self.provider_combo.clear()
        configured = self.controller.providers()
        self.chat.empty_state.configure_button.setVisible(not configured)
        if configured:
            for name, values in configured.items():
                kind = values.get("provider", "")
                category = "suscripción" if values.get("auth") == "subscription" else "local" if kind == "ollama" or values.get("auth") == "none" else "API"
                self.provider_combo.addItem(provider_icon(name, values), name + " · " + category, name)
        else:
            self.provider_combo.setPlaceholderText("Conexión…")
        if current_provider:
            index = self.provider_combo.findData(current_provider)
            if index >= 0:
                self.provider_combo.setCurrentIndex(index)
            else:
                self._provider_replacement_required = True
                self.chat.add_system_message("La conexión seleccionada se eliminó. Elige otra antes de enviar.")
        if self._provider_replacement_required:
            self.provider_combo.setCurrentIndex(-1)
        self.provider_combo.blockSignals(False)
        self._on_provider_changed(self.provider_combo.currentText())
        if current_provider and current_provider == self.provider_combo.currentData() and current_model:
            if self.model_combo.findText(current_model) < 0:
                self.model_combo.addItem(model_icon(current_model), current_model)
            self.model_combo.setCurrentText(current_model)
        self._sync_empty_state()

    def _on_provider_changed(self, provider: str) -> None:
        provider = self.provider_combo.currentData() or ""
        if provider:
            self._provider_replacement_required = False
        models = self.controller.default_models()
        candidates = []
        configured = self.controller.providers().get(provider)
        configured_model = (configured.get("default_model") or configured.get("model")) if configured else None
        if configured_model:
            candidates.append(configured_model)
        ptype = configured.get("provider_type", provider) if configured else provider
        default = models.get(provider) or models.get(ptype)
        if default and default not in candidates:
            candidates.append(default)
        for m in self._discovered_models.get(provider, []):
            if m not in candidates:
                candidates.append(m)
        self.model_combo.clear()
        for candidate in candidates:
            self.model_combo.addItem(model_icon(candidate), candidate)
        if candidates:
            self.model_combo.setCurrentIndex(0)
            self._leave_missing_model(provider)
        self._refresh_ping_badge()
        self._trigger_active_provider_discovery()

    def _trigger_active_provider_discovery(self) -> None:
        provider = self.provider_combo.currentData() or ""
        if (
            provider
            and provider not in self._auto_discovered_providers
            and provider not in self._discovered_models
            and os.environ.get("QT_QPA_PLATFORM") != "offscreen"
            and hasattr(self, "config_panel")
        ):
            self._auto_discovered_providers.add(provider)
            self.config_panel.discover_models_silent(provider)

    def _on_model_changed(self, txt: str) -> None:
        self.model_combo.setToolTip(f"Modelo: {txt}" if txt else "Modelo del siguiente turno")
        self._refresh_ping_badge()
        if hasattr(self, "context_meter"):
            self._refresh_model_window()
        if hasattr(self, "modelo_panel"):
            self.modelo_panel.show_model(self.provider_combo.currentData() or "", txt.strip())
        self.effort_chip.set_model(self.provider_combo.currentData() or "", txt.strip())

    def _on_effort_changed(self, provider: str, model: str) -> None:
        if hasattr(self, "modelo_panel"):
            self.modelo_panel.refresh_model(provider, model)

    def _set_ping_badge_visible(self, visible: bool) -> None:
        # Danny: los ms de la prueba de modelo solo salen en Conexiones
        # (pill de salud / navegador de modelos del panel Config), nunca
        # como pill en el header general de la IDE.
        self._ping_badge_requested = False
        if hasattr(self, "model_ping_badge_action") and self.model_ping_badge_action is not None:
            self.model_ping_badge_action.setVisible(False)
        if hasattr(self, "model_ping_badge"):
            self.model_ping_badge.setVisible(False)

    def _refresh_ping_badge(self) -> None:
        if not hasattr(self, "model_ping_badge"):
            return
        provider = self.provider_combo.currentData() or ""
        model = self.model_combo.currentText().strip()
        entry = self._ping_store.get(provider, model)
        if not entry:
            self._set_ping_badge_visible(False)
            self.model_ping_badge.setText("")
            self.model_ping_badge.setToolTip("")
            return
        self._apply_ping_badge(
            ok=bool(entry.get("ok")),
            latency_ms=int(entry.get("latency_ms", 0)),
            reply=str(entry.get("reply", "")),
            error=str(entry.get("error", "")),
            checked_at=str(entry.get("checked_at", "")),
        )

    def _apply_ping_badge(self, *, ok: bool, latency_ms: int, reply: str = "", error: str = "", checked_at: str = "") -> None:
        self._set_ping_badge_visible(True)
        if ok:
            self.model_ping_badge.setText(f"✓ {latency_ms} ms")
            theme.set_role(self.model_ping_badge, "pill", "ok")
            tip = f"Responde · {latency_ms} ms"
            if reply:
                tip += f"\nRespuesta: {reply}"
            if checked_at:
                tip += f"\nComprobado: {checked_at}"
            self.model_ping_badge.setToolTip(tip)
        else:
            short_err = (error.splitlines()[0] if error else "sin respuesta")[:22]
            self.model_ping_badge.setText(f"✗ {latency_ms} ms · {short_err}")
            theme.set_role(self.model_ping_badge, "pill", "err")
            tip = f"No responde ({latency_ms} ms)\n{error or 'Error desconocido'}"
            if checked_at:
                tip += f"\nComprobado: {checked_at}"
            self.model_ping_badge.setToolTip(tip)

    def _show_ping_popup(self, *, provider: str, model: str, ok: bool, latency_ms: int, reply: str = "", error: str = "", checked_at: str = "") -> None:
        """Show a non-blocking floating popup right below the Ping button (never clutters chat)."""
        if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
            return
        if self._ping_popup is not None:
            try:
                self._ping_popup.close()
                self._ping_popup.deleteLater()
            except RuntimeError:
                pass
            self._ping_popup = None

        popup = QFrame(self, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        theme.set_role(popup, "popover")
        box = QVBoxLayout(popup)
        box.setContentsMargins(14, 12, 14, 12)
        box.setSpacing(6)

        hdr = QLabel(f"{'✓ Modelo responde' if ok else '✗ Modelo no responde'} · {latency_ms} ms")
        theme.set_role(hdr, "pill", "ok" if ok else "err")
        box.addWidget(hdr)

        meta = QLabel(f"{provider} / {model}")
        theme.set_role(meta, "muted")
        meta.setWordWrap(True)
        box.addWidget(meta)

        detail_text = f"Respuesta: {reply or 'ok'}" if ok else (error or "Sin detalle de error")
        detail = QLabel(detail_text[:360])
        detail.setTextFormat(Qt.TextFormat.PlainText)
        detail.setWordWrap(True)
        theme.set_role(detail, "muted")
        box.addWidget(detail)

        if checked_at:
            ts = QLabel(f"Guardado · {checked_at}")
            theme.set_role(ts, "muted")
            box.addWidget(ts)

        popup.setMinimumWidth(280)
        popup.setMaximumWidth(420)
        popup.adjustSize()
        anchor = self.model_ping_button.mapToGlobal(self.model_ping_button.rect().bottomLeft())
        popup.move(anchor.x(), anchor.y() + 6)
        popup.show()
        self._ping_popup = popup
        QTimer.singleShot(6000, lambda p=popup: p.close() if p.isVisible() else None)

    def _show_last_ping_popup(self) -> None:
        provider = self.provider_combo.currentData() or ""
        model = self.model_combo.currentText().strip()
        entry = self._ping_store.get(provider, model)
        if not entry:
            return
        self._show_ping_popup(
            provider=provider,
            model=model,
            ok=bool(entry.get("ok")),
            latency_ms=int(entry.get("latency_ms", 0)),
            reply=str(entry.get("reply", "")),
            error=str(entry.get("error", "")),
            checked_at=str(entry.get("checked_at", "")),
        )

    def _ping_current_model(self) -> None:
        provider = self.provider_combo.currentData() or ""
        model = self.model_combo.currentText().strip()
        if not provider or not model:
            return
        if self._ping_worker is not None and self._ping_worker.isRunning():
            return
        self.model_ping_button.setEnabled(False)
        self._set_ping_badge_visible(True)
        self.model_ping_badge.setText("Probando…")
        theme.set_role(self.model_ping_badge, "pill", "info")
        self.model_ping_badge.setToolTip(f"Probando {provider} / {model}…")

        from PySide6.QtCore import QThread, Signal

        class _ModelPingWorker(QThread):
            done = Signal(object)

            def __init__(self, registry, prov_name, mod_name, store, parent=None):
                super().__init__(parent)
                self._registry = registry
                self._prov = prov_name
                self._mod = mod_name
                self._store = store

            def cancel(self):
                self.requestInterruption()

            def run(self):
                import asyncio
                svc = ProviderService(self._registry)
                res = asyncio.run(svc.ping_model(self._prov, self._mod, store=self._store))
                self.done.emit(res)

        worker = _ModelPingWorker(self.controller.provider_registry, provider, model, self._ping_store, self)
        self._ping_worker = worker

        def _on_done(res: PingResult):
            self.model_ping_button.setEnabled(True)
            if self.provider_combo.currentData() == res.provider and self.model_combo.currentText().strip() == res.model:
                self._apply_ping_badge(
                    ok=res.ok, latency_ms=res.latency_ms, reply=res.reply, error=res.error, checked_at=res.checked_at
                )
            self._show_ping_popup(
                provider=res.provider,
                model=res.model,
                ok=res.ok,
                latency_ms=res.latency_ms,
                reply=res.reply,
                error=res.error,
                checked_at=res.checked_at,
            )
            if hasattr(self, "config_panel") and hasattr(self.config_panel, "refresh_ping_badges"):
                self.config_panel.refresh_ping_badges()

        def _forget():
            # The object is deleted next: a reference kept here would fail on the second "Probar".
            if self._ping_worker is worker:
                self._ping_worker = None
            self.model_ping_button.setEnabled(True)

        worker.done.connect(_on_done)
        worker.finished.connect(_forget)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _on_models_discovered(self, provider: str, models: list) -> None:
        if not provider or not models:
            return
        self._discovered_models[provider] = list(models)
        if self.provider_combo.currentData() == provider:
            current = self.model_combo.currentText()
            existing = {self.model_combo.itemText(i) for i in range(self.model_combo.count())}
            for m in models:
                if m not in existing:
                    self.model_combo.addItem(model_icon(m), m)
            if current:
                self.model_combo.setCurrentText(current)
            self._leave_missing_model(provider)
            self._refresh_model_window()  # the list also brought the size of its context
            self.effort_chip.refresh()    # and how hard each model can think

    def _leave_missing_model(self, provider: str) -> None:
        """A connection saved with another provider's model answers 404 to every turn.

        Only the saved default is replaced, never what the person picked, and never one
        that has answered here: some lists leave out models that do work.
        """
        models = self._discovered_models.get(provider) or []
        configured = self.controller.providers().get(provider) or {}
        saved, current = configured.get("model"), self.model_combo.currentText().strip()
        if not models or current != saved or current in models or self._agent_busy():
            return
        if (self._ping_store.get(provider, current) or {}).get("ok"):
            return
        from core.key_import import default_model
        self.model_combo.setCurrentText(default_model([], models))
        self.statusBar().showMessage(f"{provider} no tiene {saved}. Elegí {self.model_combo.currentText()}; puedes cambiarlo.", 15000)

    def _set_mode(self, mode) -> None:
        # El modo vive en un archivo por carpeta y cada turno captura el
        # suyo al arrancar: solo un turno en ESTA carpeta conserva su modo.
        if self._running_in_folder(self.controller.working_dir):
            self.chat.add_system_message("El modo del turno activo se conserva hasta que termine.")
        else:
            self.controller.set_mode(mode)
        self._update_statusbar()

    def _toggle_mode(self) -> None:
        self._set_mode("coder" if self.controller.mode() == "plan" else "plan")

    def _agent_busy(self, folder=None, session_id=None) -> bool:
        """Sin argumentos: ¿corre algún turno? Con sesión: solo esa."""
        if folder is None and session_id is None:
            return any(w.isRunning() for w in getattr(self, "_workers", {}).values())
        return self._running_worker(folder, session_id) is not None

    def _running_in_folder(self, folder) -> list:
        """Turnos corriendo en esa carpeta exacta, cualquier conversación."""
        try:
            target = Path(folder).resolve()
        except (OSError, TypeError):
            return []
        return [w for w in getattr(self, "_workers", {}).values()
                if w.isRunning() and Path(w.working_dir).resolve() == target]

    def _agent_busy_for(self, folder=None) -> bool:
        """True only when a running turn or host tool works in that same folder.

        The agent's tool calls run in its own isolated process inside the open
        workspace; another repository's Git panel does not share those files.
        """
        if folder is None:
            return self._agent_busy() or self._host_tool_busy()
        try:
            target = Path(folder).resolve()
        except (OSError, TypeError):
            return True
        for worker in getattr(self, "_workers", {}).values():
            if not worker.isRunning():
                continue
            working = Path(worker.working_dir).resolve()
            if target == working or working in target.parents or target in working.parents:
                return True
        if not getattr(self, "_workers", None) and self._agent_busy():
            working = self.controller.working_dir.resolve()
            return target == working or working in target.parents or target in working.parents
        return self._host_tool_busy() and target == self.controller.working_dir.resolve()

    def _worker_key(self, folder, session_id) -> tuple[str, str]:
        return (str(Path(folder).resolve()), str(session_id or ""))

    def _running_worker(self, folder=None, session_id=None):
        """El turno de ESA conversación, o None.

        Sin sesión (conversación nueva, aún sin id) no hay turno propio:
        devolver «cualquier worker corriendo» hacía que el primer mensaje
        de una conversación nueva en otra carpeta entrara como steer en
        el turno ajeno en vez de arrancar el suyo (reporte 24 dic 2026).
        """
        if not session_id:
            return None
        worker = self._workers.get(
            self._worker_key(folder or self.controller.working_dir, session_id))
        return worker if worker is not None and worker.isRunning() else None

    def _worker_origin(self, worker) -> str:
        """«Carpeta · título» del turno dueño, para aprobaciones."""
        folder = Path(getattr(worker, "working_dir", None) or self.controller.working_dir)
        session = str(getattr(worker, "session_id", "") or "")
        title = ""
        if session:
            try:
                from core.conversations import ConversationStore
                title = next((str(item.get("title") or "")
                              for item in ConversationStore(folder).list()
                              if item.get("id") == session), "")
            except Exception:
                title = ""
        label = folder.name or str(folder)
        if title and title != "Nueva conversación":
            return f"{label} · {title[:60]}"
        return label

    def _is_current_worker(self, worker) -> bool:
        return worker is not None and worker is self._worker and \
            self._worker_key(worker.working_dir, worker.session_id) == \
            self._worker_key(self.controller.working_dir, self._session_id)

    def _conversation_groups(self) -> list[dict]:
        """Folders as repos, conversations as their branch nodes."""
        from core.conversations import ConversationStore
        from core.github_cache import load_overview
        current = str(self.controller.working_dir.resolve())
        repos: dict[str, str] = {}
        try:
            for link in self.github_panel.service.links.list():
                folder = str(link.get("folder", "")).strip()
                if folder and Path(folder).expanduser().is_dir():
                    resolved = str(Path(folder).expanduser().resolve())
                    if resolved not in self._known_folders:
                        self._known_folders.append(resolved)
                    if link.get("repo"):
                        repos[resolved] = str(link["repo"])
        except Exception:
            pass
        if current not in self._known_folders:
            self._known_folders.append(current)
        # Every folder seen this session stays listed: switching away must not
        # make the previous folder vanish from the sidebar.
        folders = [(f, repos.get(f, "")) for f in self._known_folders if Path(f).is_dir()]
        # A folder with a turn running stays visible even if it was never
        # opened/linked this session, so its "N corriendo" is never hidden.
        for (folder, _session), worker in list(self._workers.items()):
            if (worker.isRunning() and folder not in {f for f, _ in folders}
                    and Path(folder).is_dir()):
                folders.append((folder, repos.get(folder, "")))
        groups = []
        for folder, repo in folders:
            sessions = ConversationStore(folder).list(creation_order=True)
            if repo:
                pulls = (load_overview(repo) or {}).get("pulls") or []
                by_head = {str(pull.get("head", "")): pull for pull in pulls if isinstance(pull, dict)}
                for session in sessions:
                    if not session.get("pr_number") and session.get("branch") in by_head:
                        pull = by_head[session["branch"]]
                        session["pr_number"] = pull.get("number")
                        session["pr_state"] = pull.get("state", "")
            running = {sid for (f, sid), w in self._workers.items()
                       if f == folder and w.isRunning()}
            # The worker may not have written the first prompt to SQLite yet.
            for session in sessions:
                if session["id"] in running and session["title"] == "Nueva conversación":
                    worker = self._workers[(folder, session["id"])]
                    session["title"] = getattr(worker, "prompt", "")[:100] or session["title"]
            groups.append({"folder": folder, "label": Path(folder).name or folder,
                           "repo": repo, "sessions": sessions,
                           "current": folder == current, "running": running})
        # Keep discovery order even when a background turn updates another repo.
        return groups

    # --- sidebar context menu / add folder ------------------------------

    @staticmethod
    def _store_for(folder: str):
        from core.conversations import ConversationStore
        return ConversationStore(folder)

    def _add_folder_from_sidebar(self) -> None:
        # Same existing flow as Ctrl+O. No parallel registry.
        self._open_workspace()
        self.panel_bar.show_title("Conversaciones")
        self.conversations_panel.refresh()

    def _open_folder_from_sidebar(self, folder: str) -> None:
        if folder and Path(folder).resolve() != self.controller.working_dir.resolve():
            self._switch_workspace(folder, animate=False)
        self.panel_bar.show_title("Conversaciones")

    def _new_session_in_folder(self, folder: str) -> None:
        if folder and Path(folder).resolve() != self.controller.working_dir.resolve():
            self._switch_workspace(folder, animate=False)
            if Path(folder).resolve() != self.controller.working_dir.resolve():
                return
        self._new_session()

    def _remove_folder_from_sidebar(self, folder: str) -> None:
        if not folder:
            return
        if Path(folder).resolve() == self.controller.working_dir.resolve():
            self.chat.add_system_message("Esa es la carpeta abierta ahora; abre otra antes de quitar esta del sidebar.")
            return
        if self._running_in_folder(folder):
            self.chat.add_system_message("Hay un turno corriendo en esa carpeta; espera a que termine o detenlo antes de quitarla del sidebar.")
            return
        answer = QMessageBox.question(
            self, "Quitar carpeta del sidebar",
            f"¿Quitar {folder} del sidebar?\n\n"
            "Solo sale del registro de la IDE: la carpeta real, su contenido "
            "y sus conversaciones guardadas NO se borran del disco.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel)
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.github_panel.service.links.unlink(folder)
        except Exception as exc:
            self.chat.add_system_message(f"No pude quitar la carpeta del sidebar: {exc}")
            return
        gone = str(Path(folder).resolve())
        self._known_folders = [known for known in self._known_folders if known != gone]
        self._refresh_project_selector()
        self.conversations_panel.refresh()
        self.chat.add_system_message(f"{folder} salió del sidebar. La carpeta y su contenido siguen en el disco.")

    def _rename_conversation(self, folder: str, session_id: str) -> None:
        store = self._store_for(folder)
        row = next((x for x in store.list() if x["id"] == session_id), None)
        if row is None:
            self.chat.add_system_message("Esa conversación ya no existe.")
            self.conversations_panel.refresh()
            return
        title, accepted = QInputDialog.getText(
            self, "Renombrar conversación", "Título:", text=row["title"])
        if not accepted:
            return
        try:
            self._set_conversation_title(folder, session_id, title)
        except ValueError as exc:
            self.chat.add_system_message(str(exc))

    def _set_conversation_title(self, folder: str, session_id: str, title: str) -> None:
        clean = self._store_for(folder).rename(session_id, title)
        if session_id == self._session_id and Path(folder).resolve() == self.controller.working_dir.resolve():
            self.panel_bar.conversation_title.setText(clean)
        self.conversations_panel.refresh()

    def _duplicate_conversation(self, folder: str, session_id: str) -> None:
        store = self._store_for(folder)
        row = next((x for x in store.list() if x["id"] == session_id), None)
        if row is None:
            self.chat.add_system_message("Esa conversación ya no existe.")
            self.conversations_panel.refresh()
            return
        try:
            forked = store.fork(session_id, title=f"{row['title']} (copia)")
        except ValueError as exc:
            self.chat.add_system_message(str(exc))
            return
        self._resume_session(forked, folder=folder, reveal=True)

    def _delete_conversation(self, folder: str, session_id: str) -> None:
        if self._running_worker(Path(folder), session_id):
            self.chat.add_system_message("Esa conversación tiene un turno corriendo; espera a que termine o cancélalo antes de eliminarla.")
            return
        store = self._store_for(folder)
        row = next((x for x in store.list() if x["id"] == session_id), None)
        if row is None:
            self.chat.add_system_message("Esa conversación ya no existe.")
            self.conversations_panel.refresh()
            return
        answer = QMessageBox.question(
            self, "Eliminar conversación",
            f"¿Eliminar «{row['title']}»?\n\n"
            "Se borra solo del historial de conversaciones de esta carpeta. "
            "No se toca ningún archivo del proyecto. No se puede deshacer.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel)
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self._forget_conversation(folder, session_id)
        except ValueError as exc:
            self.chat.add_system_message(str(exc))
            return
        self.chat.add_system_message(f"Conversación «{row['title']}» eliminada del historial.")

    def _forget_conversation(self, folder: str, session_id: str) -> None:
        was_active = (session_id == self._session_id
                      and Path(folder).resolve() == self.controller.working_dir.resolve())
        self._store_for(folder).delete(session_id)
        if (self._mobile_dialog is not None and self._mobile_dialog.session == session_id
                and Path(folder).resolve() == self.controller.working_dir.resolve()):
            self._stop_mobile_share()
        if was_active:
            self._new_session()
        self.chat.forget_draft(self._worker_key(folder, session_id))
        self.conversations_panel.refresh()

    def _open_pr_from_branch(self, folder: str, number: int) -> None:
        if Path(folder).resolve() != self.controller.working_dir.resolve():
            self._switch_workspace(folder, animate=False)
            if Path(folder).resolve() != self.controller.working_dir.resolve():
                return
        self.panel_bar.show_title("GitHub")
        opener = getattr(self.github_panel, "open_pull", None)
        if callable(opener):
            opener(number)
        else:
            self.chat.add_system_message(f"PR #{number}: ábrelo en la vista GitHub de este repo.")

    def _host_tool_busy(self) -> bool:
        panel = getattr(self, "tests_panel", None)
        return panel is not None and panel._worker is not None and panel._worker.isRunning()

    def _host_tool_finished(self, result) -> None:
        self.changes_panel.refresh()
        self.settings_panel.refresh_grants()
        self.workspace.refresh_git_status()
        if hasattr(self.evidence_panel, "refresh_receipts"):
            self.evidence_panel.refresh_receipts()
        if self.editor_panel.current_path and not self.editor_panel.dirty():
            self.editor_panel.reload_current_file()

    def _github_busy(self) -> bool:
        """Only what writes holds the agent; the queries of the GitHub view run next to it."""
        return self.github_panel._writing(str(self.controller.working_dir))

    def _take_github_prompt(self, text: str, folder: str) -> None:
        """Leave a request in the composer. It was made with text from GitHub, so the user reads it and sends it."""
        if folder and Path(folder).resolve() != self.controller.working_dir.resolve():
            self._switch_workspace(folder)
            if Path(folder).resolve() != self.controller.working_dir.resolve():
                self.chat.add_system_message("Abre la carpeta del repositorio y vuelve a pedir el informe de GitHub.")
                return
        draft = self.chat.input.toPlainText().strip()
        self.chat.input.setPlainText(draft + "\n\n" + text if draft else text)
        self.panel_bar.show_title("Conversaciones")
        self.chat.input.setFocus()
        if pr_review.MARKER in text:
            self.chat.add_system_message("Revisión aislada del PR. Puedes añadir instrucciones antes o después del bloque. "
                                         "Solo este turno usa el diff de GitHub sin herramientas locales.")
        elif folder and Path(folder).resolve() == self.controller.working_dir.resolve():
            self.chat.add_system_message("Te dejé el texto listo abajo. Revísalo y envíalo cuando quieras.")
        else:
            self.chat.add_system_message("Te dejé el texto listo abajo, pero este proyecto no es la carpeta de ese repositorio. Ábrela antes de enviarlo.")

    def _refresh_project_selector(self) -> None:
        if not hasattr(self, "project_combo"):
            return
        self.project_combo.blockSignals(True)
        self.project_combo.clear()
        current = str(self.controller.working_dir.resolve())
        seen: set[str] = set()
        self.project_combo.addItem(icon("folder"), self.controller.working_dir.name or current, current)
        seen.add(current)
        try:
            for link in self.github_panel.service.links.list():
                folder = str(link.get("folder", "")).strip()
                if not folder:
                    continue
                resolved = str(Path(folder).expanduser().resolve())
                if resolved not in seen and Path(resolved).is_dir():
                    label = Path(resolved).name
                    repo = link.get("repo", "")
                    self.project_combo.addItem(icon("github"), f"{label} ({repo.split('/')[-1]})" if repo else label, resolved)
                    seen.add(resolved)
        except Exception:
            pass
        for known in self._known_folders:
            if known not in seen and Path(known).is_dir():
                self.project_combo.addItem(icon("folder"), Path(known).name or known, known)
                seen.add(known)
        self.project_combo.addItem(icon("folder"), "Abrir otra carpeta…", "__OPEN__")
        self.project_combo.setCurrentIndex(0)
        self.project_combo.setToolTip(f"Proyecto activo: {current}\nCtrl+O para abrir otro")
        self.project_combo.blockSignals(False)

    def _on_project_selected(self, index: int) -> None:
        data = self.project_combo.itemData(index)
        if data == "__OPEN__":
            self._refresh_project_selector()
            self._open_workspace()
        elif isinstance(data, str) and data:
            self._switch_workspace(data, animate=False)
            if Path(data).resolve() != self.controller.working_dir.resolve():
                self._refresh_project_selector()

    def _refresh_local_git_indicator(self) -> None:
        """Populate local Git branch & status in statusbar/workspace immediately without network."""
        import subprocess
        wd = self.controller.working_dir
        try:
            branch = subprocess.run(
                ["git", "-C", str(wd), "rev-parse", "--abbrev-ref", "HEAD"],
                capture_output=True, text=True, timeout=2,
            )
            if branch.returncode != 0:
                self.workspace.git_label.setText("sin repo Git")
                self.git_notice.setText("Sin Git")
                return
            branch_name = branch.stdout.strip() or "HEAD"
            porcelain = subprocess.run(
                ["git", "-C", str(wd), "status", "--porcelain"],
                capture_output=True, text=True, timeout=2,
            )
            changed = len([ln for ln in porcelain.stdout.splitlines() if ln.strip()]) if porcelain.returncode == 0 else 0
            self.workspace.git_label.setText(f"{branch_name}" + (f" · {changed}Δ" if changed else ""))
            self.workspace.git_label.setToolTip(f"Rama local: {branch_name}\nCambios sin commitear: {changed}")
            self.git_notice.setText(f"Git · {branch_name}" + (f" ({changed}Δ)" if changed else " · limpio"))
            self.git_notice.setToolTip(f"{wd}\nRama: {branch_name}\nPulsa para abrir el panel GitHub y comprobar el remoto")
        except Exception:
            pass

    def _fork_conversation(self, count: int) -> str | None:
        """Branch the current conversation keeping its first ``count`` messages."""
        # Seed from the visible records: streaming segments do not map 1:1
        # to stored messages, and the marker must not leak into the fork.
        records = self.chat.message_records()
        provider = self.provider_combo.currentData() or ""
        model = self.model_combo.currentText()
        protocol = ""
        title = "Nueva conversación"
        if self._session_id is not None:
            selected = next((item for item in self.controller.conversations.list()
                             if item["id"] == self._session_id), None)
            if selected:
                provider = selected["provider"] or provider
                model = selected["model"] or model
                protocol = selected["protocol"] or ""
                title = selected["title"]
        return self.controller.conversations.create_seeded(
            records[:count], title=title, provider=provider, model=model,
            protocol=protocol)

    def _branch_from_message(self, index: int) -> None:
        """Seguir desde aquí en un chat nuevo, sin tocar esta conversación."""
        if self._running_worker(self.controller.working_dir, self._session_id):
            self.chat.add_system_message("Detén el turno de esta conversación antes de ramificarla.")
            return
        records = self.chat.message_records()
        if not 0 <= index < len(records):
            return
        try:
            forked = self._fork_conversation(index + 1)
        except ValueError as exc:
            self.chat.add_system_message(str(exc))
            return
        self._resume_session(forked, reveal=True)
        self.chat.add_system_message("Conversación ramificada desde ese mensaje; la original quedó intacta.")

    def _retry_from_message(self, index: int) -> None:
        """Reenviar el mensaje en ESTA conversación, debajo del fallo.

        Danny's rule: Reintentar never creates a conversation/branch and
        never duplicates the user bubble; Ramificar is the separate action
        for a new chat. Provider/model of this conversation are restored.
        """
        if self._running_worker(self.controller.working_dir, self._session_id):
            self.chat.add_system_message("Detén el turno de esta conversación antes de reintentar.")
            return
        records = self.chat.message_records()
        if not 0 <= index < len(records):
            return
        prompt_index = index
        while prompt_index >= 0 and records[prompt_index]["role"] != "user":
            prompt_index -= 1
        if prompt_index < 0:
            self.chat.add_system_message("No hay un mensaje tuyo desde el que reintentar.")
            return
        prompt = records[prompt_index]["content"]
        if self._session_id is not None:
            selected = next((item for item in self.controller.conversations.list()
                             if item["id"] == self._session_id), None)
            if selected:
                provider_index = self.provider_combo.findData(selected["provider"])
                if provider_index >= 0:
                    self.provider_combo.setCurrentIndex(provider_index)
                if selected["model"]:
                    if self.model_combo.findText(selected["model"]) < 0:
                        self.model_combo.addItem(model_icon(selected["model"]), selected["model"])
                    self.model_combo.setCurrentText(selected["model"])
        self._start_agent(prompt, resent=True)

    #: Resuming sends this instead of the original prompt: the failed turn's
    #: wire (tools already done included) is already in the conversation, so
    #: repeating the prompt would duplicate it and invite redoing the tools.
    _RESUME_PROMPT = ("Continúa exactamente desde donde quedó el turno anterior, que se cortó "
                      "por un fallo del proveedor. No repitas las herramientas ya hechas ni "
                      "lo ya dicho; sigue con el paso que faltaba.")

    def _retry_last_prompt(self, prompt: str, *, resume: bool = False, compact: bool = False) -> None:
        if not prompt:
            self.chat.add_system_message("No puedo reintentar: no quedó guardado el mensaje de ese turno. Escríbelo otra vez y lo lanzo.")
            return
        if self._running_worker(self.controller.working_dir, self._session_id):
            self.chat.add_system_message("No puedo reintentar todavía: el turno de esta conversación sigue en marcha o reconectando. Espera o pulsa Detener.")
            return
        if resume and self._session_id and prompt != self._RESUME_PROMPT:
            # A turn that died before starting saved nothing: "continue" would go out alone.
            turn = getattr(self._worker, "saved_turn_id", "")
            resume = bool(turn and self.controller.conversations.can_resume(self._session_id, turn, prompt))
        self._start_agent(self._RESUME_PROMPT if resume else prompt, compact_first=compact)

    def _retry_now(self) -> None:
        if self._worker is None or not self._worker.isRunning() or not self._worker.retry_now():
            self.chat.add_system_message("No se puede reintentar ya: el proveedor pidió esa espera o ya no hay reconexión en curso.")

    def _retry_with_model(self, new_model: str) -> None:
        if new_model:
            if self.model_combo.findText(new_model) < 0:
                self.model_combo.addItem(model_icon(new_model), new_model)
            self.model_combo.setCurrentText(new_model)
        self._retry_last_prompt(self._last_prompt, resume=True)

    def _retry_with_provider(self, new_provider: str) -> None:
        index = self.provider_combo.findData(new_provider)
        if index < 0:
            self.chat.add_system_message(f"No puedo cambiar a {new_provider}: ya no está en tus conexiones. Revísalas en Conexiones.")
            self.open_providers()
            return
        self.provider_combo.setCurrentIndex(index)  # fills its models
        if not self.model_combo.currentText().strip():
            self.chat.add_system_message(f"{new_provider} no tiene modelo elegido; elige uno y pulsa Reintentar mismo modelo.")
            return
        self._retry_last_prompt(self._last_prompt, resume=True)

    def _open_workspace(self) -> None:
        chosen = QFileDialog.getExistingDirectory(
            self, "Abrir proyecto", str(self.controller.working_dir))
        if chosen:
            self._switch_workspace(chosen)

    def _switch_workspace(self, chosen: str, *, animate=True) -> None:
        if self._github_busy() or self._host_tool_busy():
            self.chat.add_system_message("Espera a que termine la operación Git de esta carpeta antes de cambiar de proyecto. Los turnos del agente siguen en su branch.")
            return
        if self.editor_panel.unsaved():
            self.chat.add_system_message("Conserva o guarda el borrador del editor antes de cambiar de proyecto.")
            return
        if Path(chosen).resolve() == self.controller.working_dir.resolve():
            return
        before = self.grab() if animate and motion().moves() and self.isVisible() else None
        self.controller.set_workspace(chosen)
        if before is not None:
            BeamWipe(self, before, self._logo.mapTo(self, self._logo.rect().center())).begin()
        resolved = self.controller.working_dir.resolve()
        if resolved not in {Path.home().resolve(), Path("/")}:
            try:
                self.ui_preferences.save(last_workspace=str(resolved))
            except (OSError, ValueError):
                pass

    def _refresh_spaces(self):
        if self.worktrees_panel:
            self.worktrees_panel.refresh()

    def _on_workspace_changed(self, *, workspace=None, **_payload) -> None:
        """Refresh every workspace-bound panel from one observable state event."""
        self._stop_mobile_share()
        chosen = Path(workspace or self.controller.working_dir).resolve()
        self.spaces_panel.bind(chosen)
        self.resident_panel.on_workspace_changed()
        if hasattr(self, "navegador_panel"):
            self.navegador_panel.clear_grants()  # grants no cruzan de proyecto
        if hasattr(self, "iphone_panel"):
            self.iphone_panel.bind_workspace(chosen)  # idem iPhone
        if hasattr(self, "subagentes_panel"):
            self.subagentes_panel.bind_workspace(chosen)
        if self._quick_open_dialog is not None:
            self._quick_open_dialog.reject()
        self._switch_draft(None, _payload.get("previous"))
        if hasattr(self.editor_panel, "reset_workspace"):
            self.editor_panel.reset_workspace()
        else:
            self.editor_panel.current_path = None
            self.editor_panel.snapshot = ""
            self.editor_panel.title_label.setText("Abre un archivo del proyecto")
            self.editor_panel.editor.clear()
        self.settings_panel.refresh()
        self.tools_panel.refresh_settings()
        self.changes_panel.refresh()
        if hasattr(self, 'checkpoints_panel'):
            self.checkpoints_panel.refresh()
        if hasattr(self.tests_panel, "refresh_discovery"):
            self.tests_panel.refresh_discovery()
        if hasattr(self.evidence_panel, "refresh_receipts"):
            self.evidence_panel.refresh_receipts()
        if hasattr(self.terminal_panel, "on_workspace_changed"):
            self.terminal_panel.on_workspace_changed()
        self.status_panel.refresh()
        self._set_permissions("normal")
        self._bash_allow_session = None
        self._session_id = None
        self._worker = None
        self.chat.set_status_ready()
        self.chat.input.setFocus()
        self.chat.clear_steer_queue()
        self.conversations_panel.set_current(None, str(chosen))
        self._provider_replacement_required = False
        self._total_tokens_estimated = 0
        self.context_meter.reset()
        self._update_context_meter(0)
        self.panel_bar.conversation_title.setText("Nueva conversación")
        self.chat.clear_log()
        self._sync_permissions()
        self._restore_approvals()
        # set_current above already rebuilt the sidebar; a second refresh
        # only froze the switch (and the wipe) for another full rebuild.
        self.workspace.set_root(str(chosen))
        self._composer_files_cache = None
        self._refresh_command_registry()
        self.chat.bay.set_project(chosen)
        if getattr(self, "worktrees_panel", None) is not None:
            self.worktrees_panel.set_repo(str(chosen))
        self._refresh_project_selector()
        self._refresh_local_git_indicator()
        self.setWindowTitle(f"ISyCode IDE — {self.controller.working_dir}")
        self._update_statusbar()
        self.controller.ui_state_bus.emit("session_changed", session=None)
        self._sync_plan_queue_ui()

    def _open_file(self, path: str) -> None:
        if self.editor_panel.open_file(path):
            self.panel_bar.set_view("code")
            self.editor_collapsible.set_expanded(True)
            self._refresh_diff()

    def _refresh_diff(self) -> None:
        if self.editor_panel.current_path is None:
            self.diff_browser.setHtml("")
            return
        old_text = self.editor_panel.snapshot
        new_text = self.editor_panel.current_text()
        self.diff_browser.setHtml(render_diff(old_text, new_text))

    def _setup_shortcuts(self) -> None:
        """Register global window shortcuts matching ISyCode keymap."""
        self._shortcuts: list[QShortcut] = []

        def add_sc(seq: str, callback):
            sc = QShortcut(QKeySequence(seq), self)
            sc.activated.connect(callback)
            self._shortcuts.append(sc)

        add_sc("F1", self.open_shortcuts)
        add_sc("Ctrl+Shift+F", self.focus_transcript_search)
        add_sc("Ctrl+K", self.open_command_palette)
        add_sc("Ctrl+B", self._toggle_workspace)
        add_sc("Ctrl+P", self.open_quick_open)
        add_sc("Ctrl+Shift+P", self.open_providers)
        add_sc("Ctrl+`", self._toggle_drawer)
        add_sc("Ctrl+O", self._open_workspace)
        add_sc("Ctrl+M", self._toggle_mode)
        add_sc("Alt+.", lambda: self.effort_chip.step(1))
        add_sc("Alt+,", lambda: self.effort_chip.step(-1))
        add_sc("Shift+Backtab", self._toggle_mode)
        add_sc("Ctrl+N", self._new_session)
        add_sc(TOGGLE_SHORTCUT, self.panel_bar.toggle_side)
        for title, keys in SIDE_SHORTCUTS.items():
            add_sc(keys, lambda t=title: self.panel_bar.toggle_side(t))
        add_sc("Ctrl+1", lambda: self.panel_bar.set_view("conversation"))
        add_sc("Ctrl+2", lambda: self.panel_bar.set_view("code"))

    def open_shortcuts(self):
        dialog = ShortcutsDialog(self)
        dialog.exec()
        return dialog

    def focus_transcript_search(self):
        self.panel_bar.show_title("Conversaciones")
        self.conversations_panel.search.setFocus()
        self.conversations_panel.search.selectAll()

    def _toggle_workspace(self) -> None:
        shell = self.panel_bar
        if shell.pages.currentWidget() is not shell.work_page:
            shell.show_title("Conversaciones")
            shell.set_tree_visible_in_conversation(True)
            self.workspace.show()
        elif shell.view == "conversation":
            shell.set_tree_visible_in_conversation(not shell.project_rail.isVisible())
        else:
            shell.toggle_code_tree()

    def _toggle_drawer(self) -> None:
        self.panel_bar.set_drawer_visible(not self.panel_bar.drawer_visible())

    def _show_destination(self, title):
        if title in self.panel_windows:
            self.open_panel_window(title)
        else:
            self.panel_bar.show_title(title)

    def open_command_palette(self):
        return self.open_quick_open(include_commands=True)

    def _sync_empty_state(self) -> None:
        """The start screen names the project and only offers the setup still missing."""
        if not hasattr(self, "chat") or not hasattr(self, "provider_combo"):
            return
        folder = self.controller.working_dir
        personal = folder.resolve() in {Path.home().resolve(), Path("/")}
        self.chat.empty_state.set_project_name("" if personal else folder.name)
        self.chat.empty_state.set_setup_needed(provider=self.provider_combo.count() == 0, project=personal)

    def _update_statusbar(self) -> None:
        runtime = self.controller.runtime_status()
        layers = ", ".join(
            f"{name}={ 'on' if ok else 'off' }" for name, ok in runtime.items())
        mode = self.controller.mode().upper()
        self.mode_button.setText(f"MODE: {mode}")
        for key, button in self.mode_buttons.items():
            button.setChecked(key == mode.lower())
        self.status_label.setText(f"{self.controller.working_dir.name}  ·  {mode}")
        self.status_label.setToolTip(f"{self.controller.working_dir}\nRuntime: {layers}")
        if hasattr(self, "mode_badge"):
            self.mode_badge.setText(f"● {mode}")
            self.mode_badge.setProperty("mode", mode.lower())
            theme.repolish(self.mode_badge)
        if hasattr(self, "workspace_label"):
            p = self.controller.working_dir
            self.workspace_label.setText(p.name[:24] + ("…" if len(p.name) > 24 else ""))
            self.workspace_label.setToolTip(str(p))
        if hasattr(self, "chat") and hasattr(self.chat, "set_composer_notice"):
            if mode == "PLAN":
                self.chat.set_composer_notice(
                    "plan_mode",
                    "Estás en modo Plan: ISyCode lee y analiza, pero no cambia archivos.",
                    "Pasar a Coder",
                    lambda: self._set_mode("coder"),
                )
            else:
                self.chat.clear_composer_notice("plan_mode")

    # --- agent lifecycle ------------------------------------------------
        self._sync_empty_state()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        width = self.width()
        compact_text = width < 1366
        compact_menu = width < 1100
        if hasattr(self, "command_search"):
            self.command_search.setText("Buscar o ejecutar…")
            self.command_search.setToolTip("Buscar archivos y comandos · Ctrl+K")
        if hasattr(self, "command_search_action"):
            self.command_search_action.setVisible(True)
        if hasattr(self, "connection_menu_button"):
            self.connection_menu_button.setVisible(False)
            self.more_menu_button.setVisible(False)
            self.model_ping_button.setVisible(not compact_text and not self.chat._compact)
            self.model_ping_badge.setVisible(False)  # ms solo en Conexiones

    def _start_agent(self, prompt: str, *, compact_first: bool = False, resent: bool = False, gus=None, attachments=None) -> None:
        if self.controller.working_dir.resolve() in {Path.home().resolve(), Path("/")}:
            self.chat.input.setPlainText(prompt)
            self.chat.add_system_message("Abre una carpeta concreta como proyecto (Ctrl+O) antes de enviar. La carpeta personal y la raíz del sistema no se exponen al modelo como proyecto.")
            return
        if self._github_busy() or self._host_tool_busy():
            self.chat.input.setPlainText(prompt)
            self.chat.add_system_message(
                "Espera a que termine la operación Git de esta carpeta antes de enviar otro turno."
                if self._github_busy() else
                "Espera a que terminen las pruebas en curso antes de enviar otro turno.")
            return
        running = self._running_worker(self.controller.working_dir, self._session_id)
        try:
            review = pr_review.resolve(prompt)
        except pr_review.GitHubError as exc:
            self.chat.input.setPlainText(prompt)
            self.chat.add_system_message(str(exc))
            return
        if review and (running is not None or self.chat._pending_attachments or attachments):
            self.chat.input.setPlainText(prompt)
            self.chat.add_system_message("Envía la revisión en un turno propio, sin adjuntos. Conservé el borrador.")
            return
        if running is not None:
            # Steer like the TUI: queue it for the next step, never cancel.
            # La foto pegada viaja staged; la cola guarda rutas, no base64.
            staged, error = self._stage_pending_attachments()
            if error:
                self.chat.input.setPlainText(prompt)
                self.chat.add_system_message(f"[!] Adjunto no válido: {error}. Quedó en el borrador.")
                return
            staged = list(attachments or []) + staged
            if running.queue_steer(prompt, attachments=staged or None):
                self._sync_plan_queue_ui()
            else:
                self.chat.input.setPlainText(prompt)
                if staged:
                    self.chat.attach_files(staged)
                self.chat.add_system_message("Cola de steer llena (8); tu texto y adjuntos quedaron en la caja.")
            return
        if self._provider_replacement_required:
            self.chat.input.setPlainText(prompt)
            self.chat.add_system_message("Elige otra conexión y otro modelo antes de enviar esta conversación.")
            self.open_providers()
            return
        provider = self.provider_combo.currentData()
        model = self.model_combo.currentText()
        if not provider or not model.strip():
            self.chat.input.setPlainText(prompt)
            self.chat.add_system_message("Conecta un modelo antes de enviar. Te abro Conexiones y modelos…")
            self.open_providers()
            return
        try:
            config = self.controller.provider_registry.get_config(provider, model)
            if config.provider_type == "claude":
                raise ValueError("Este perfil antiguo de Claude está deshabilitado. Configura Claude por suscripción o Anthropic por API en Providers.")
        except ValueError as exc:
            self.chat.input.setPlainText(prompt)
            self.chat.add_system_message(str(exc))
            self.open_providers()
            return
        staged_pending, stage_error = self._stage_pending_attachments()
        if stage_error:
            self.chat.input.setPlainText(prompt)
            if attachments:
                self.chat.attach_files(list(attachments))
            self.chat.add_system_message(f"[!] Adjunto no válido: {stage_error}. Quedó en el borrador.")
            return
        creating = self._session_id is None
        if creating:
            branch = ""
            try:
                import subprocess as _sp
                branch = _sp.run(["git", "-C", str(self.controller.working_dir),
                                  "rev-parse", "--abbrev-ref", "HEAD"],
                                 capture_output=True, text=True, timeout=2).stdout.strip()
                if branch == "HEAD":
                    branch = ""
            except Exception:
                branch = ""
            self._session_id = self.controller.conversations.create(branch=branch)
            self.panel_bar.conversation_title.setText(prompt[:100])
        self.chat.live = True
        self._flight = None
        self.context_meter.begin_turn()
        self.chat.set_status_working()
        self._stream_active = False
        self._tool_cards.clear()

        self._last_prompt = prompt
        staged_attachments = list(attachments or []) + staged_pending
        self._total_tokens_estimated += max(1, len(prompt) // 4)
        self._update_context_meter(self._total_tokens_estimated)
        if resent:
            # Below the failure, in the same conversation, without duplicating
            # the original user bubble. The saved turn still records the prompt.
            self.chat.add_system_message("Reintentando el mensaje anterior en esta conversación…")
        else:
            self.chat.add_user_message(prompt, attachments=staged_attachments or None)
        try:
            configured_turns = int(UiPreferences().load().get("max_turns", 0) or 0)
        except (OSError, ValueError):
            configured_turns = 0
        turns_text = f"máximo de pasos: {configured_turns}" if configured_turns > 0 else "pasos: sin límite"
        use_gus = self.gus_switch.isChecked() if gus is None else gus
        role = "GUS coordina" if use_gus else "Inicio de turno"
        self.chat.add_system_message(
            f"{role} · provider: {provider}, modelo: {model}, "
            f"modo: {self.controller.mode()}, {turns_text}")
        others = [w for w in self._workers.values() if w.isRunning()]
        if others:
            same_folder = [w for w in others if Path(w.working_dir).resolve()
                           == self.controller.working_dir.resolve()]
            if same_folder:
                self.chat.add_system_message(
                    "Turno en paralelo en la misma carpeta: otro turno sigue "
                    "corriendo aquí. Las escrituras se serializan con el lock "
                    "de edición de la carpeta y una propuesta preparada sobre "
                    "una base ya cambiada se niega como STALE_PROPOSAL; nada "
                    "se pisa en silencio.")
            else:
                names = ", ".join(sorted({
                    Path(w.working_dir).name or str(w.working_dir) for w in others}))
                self.chat.add_system_message(
                    f"Turno en paralelo: {len(others)} turno(s) sigue(n) "
                    f"corriendo en {names}; este arranca el suyo en "
                    f"{self.controller.working_dir.name}.")

        self._worker = AgentWorker(
            self.controller, prompt, provider, model,
            max_turns=(configured_turns if configured_turns > 0 else None),
            session_id=self._session_id,
            attachments=staged_attachments or None, compact_first=compact_first)
        if use_gus:
            self._worker.gus_models = self.mobile.models()
        self._worker.approval_mode = self._permissions
        session_key = (self._session_id, str(self.controller.working_dir.resolve()))
        self._worker.allow_bash_session = (
            session_key in self._bash_allow_sessions
            or self._bash_allow_session == session_key)
        self.permissions.setEnabled(False)
        self._launch_worker(self._worker, prompt, provider, model)
        self.conversations_panel.set_current(self._session_id, str(self.controller.working_dir.resolve()),
                                             reveal=creating)

    def _launch_worker(self, worker, prompt: str, provider: str, model: str) -> None:
        """One turn of any conversation, on screen or not: who listens to it, its checkpoint, and go."""
        others = [w for w in self._workers.values() if w.isRunning()]
        worker.trail = TurnTrail().follow(worker)
        self.panel_bar.turn_started()
        if getattr(worker, "gus_models", None) is not None and worker is self._worker:
            self.panel_bar.reveal_side("Tareas")
        self.mobile.follow(worker)
        self._workers[self._worker_key(worker.working_dir, worker.session_id)] = worker
        worker.text_chunk.connect(lambda chunk, w=worker: self._on_chunk(chunk) if self._is_current_worker(w) else None)
        worker.usage_reported.connect(lambda event, w=worker: self._on_usage_reported(event) if self._is_current_worker(w) else None)
        worker.traffic.connect(lambda n, w=worker: self.context_meter.feed(n) if self._is_current_worker(w) else None)
        worker.progress.connect(lambda event, w=worker: self._on_meter_progress(event) if self._is_current_worker(w) else None)
        worker.reasoning_chunk.connect(lambda chunk, w=worker: self._on_reasoning(chunk) if self._is_current_worker(w) else None)
        worker.progress.connect(lambda event, w=worker: self.chat.set_agent_progress(event) if self._is_current_worker(w) else None)
        worker.tool_call.connect(lambda event, w=worker: self._on_tool_call(event) if self._is_current_worker(w) else None)
        worker.tool_result.connect(lambda event, w=worker: self._on_tool_result(event) if self._is_current_worker(w) else None)
        worker.approval_requested.connect(lambda *a, w=worker: self._on_approval_requested(*a, worker=w))
        worker.session_done.connect(lambda sid, w=worker: self._on_session_done(sid, worker=w))
        worker.agent_error.connect(lambda msg, w=worker: self._on_agent_error(msg, worker=w))
        worker.steer_applied.connect(lambda text, w=worker: (self.chat.mark_steer_applied(text), self._sync_plan_queue_ui()) if self._is_current_worker(w) else None)
        worker.steer_leftover.connect(lambda text, w=worker: self._on_steer_leftover(text, w))
        worker.finished.connect(lambda w=worker: self._worker_finished(w))
        same_folder = [w for w in others if Path(w.working_dir).resolve()
                       == Path(worker.working_dir).resolve()]
        for other in same_folder:
            checkpoint_core.mark_overlapped(
                getattr(other, "checkpoint_turn", None))
        try:
            worker.checkpoint_turn = checkpoint_core.begin_turn(
                worker.working_dir, session=worker.session_id or "",
                prompt=prompt, provider=str(provider), model=str(model),
                overlapped=bool(same_folder))
            if not worker.checkpoint_turn.complete and self._is_current_worker(worker):
                self.chat.add_system_message(
                    "[<<] Este turno no se podrá deshacer: "
                    + checkpoint_core.explain(worker.checkpoint_turn.reasons) + ". El turno sigue igual.")
        except Exception as exc:  # captura fail-closed, turno no bloqueado
            worker.checkpoint_turn = None
            if self._is_current_worker(worker):
                self.chat.add_system_message(
                    f"[<<] No se pudo guardar el estado inicial ({type(exc).__name__}): "
                    "este turno no se podrá deshacer. El turno sigue igual.")
        worker.start()

    def _on_chunk(self, chunk: str) -> None:
        if not self._stream_active:
            self.chat.start_assistant_stream()
            self._stream_active = True
        self.chat.append_chunk(chunk)
        self._total_tokens_estimated += max(1, len(chunk) // 4)
        self._update_context_meter(self._total_tokens_estimated)

    def _on_reasoning(self, chunk: str) -> None:
        if not self._stream_active:
            self.chat.start_assistant_stream()
            self._stream_active = True
        self.chat.append_reasoning(chunk)

    def _clear_chat(self) -> None:
        self.chat.clear_log()
        self._restore_approvals()

    def _restore_approvals(self) -> None:
        """After the transcript is redrawn: every question still waiting is on screen again."""
        for approval_id, (owner, *_rest) in list(self._waiting_approvals.items()):
            if owner is not None and owner.isRunning():
                self._show_approval(approval_id)
            else:
                self._waiting_approvals.pop(approval_id, None)

    def _expire_approvals(self, worker) -> None:
        """A turn that ended waits on nothing; the cards of other turns stay alive."""
        for approval_id, (owner, _tool, _args, _diff, card) in list(self._waiting_approvals.items()):
            if owner is worker:
                self._waiting_approvals.pop(approval_id, None)
                try:
                    if card is not None:
                        card.expire()
                except RuntimeError:
                    pass  # its transcript was already cleared

    def _on_steer_leftover(self, text: str, worker) -> None:
        # Already persisted for the next turn by ConversationService; say so.
        if self._is_current_worker(worker):
            self._sync_plan_queue_ui()
            self.chat.add_system_message(f"[->] Steer guardado en Plan y cola para el siguiente turno: {text}")
        self.conversations_panel.refresh()

    def _on_approval_requested(self, approval_id: str, tool_name: str, args: dict, diff: str, worker=None) -> None:
        kind = args.get("approval_kind")
        if kind == "gus_model":
            args = dict(args, gus_choices=worker.gus_models["connections"])
        if kind in {"bash", "share_output"}:
            worker = worker or self._worker
            if not worker:
                return
            from PySide6.QtWidgets import QCheckBox, QPlainTextEdit
            origin = self._worker_origin(worker)
            dialog = QDialog(self)
            dialog.resize(720, 500 if kind == "bash" else 450)
            dialog.setWindowTitle(
                ("Bash" if kind == "bash" else "Revisar salida privada")
                + f" · {origin}")
            layout = QVBoxLayout(dialog)
            origin_label = QLabel(f"Conversación: {origin}")
            origin_label.setObjectName("approvalOrigin")
            layout.addWidget(origin_label)
            session_switch = None
            if kind == "bash":
                warning = QLabel(BASH_WARNING[False])
                warning.setWordWrap(True)
                warning.setStyleSheet(f"color: {theme.WARN}; font-weight: 600; padding: 6px;")
                layout.addWidget(warning)
                if getattr(worker, "approval_mode", "normal") == "auto":
                    session_switch = ConversationBashSwitch(
                        "Permitir Bash automáticamente durante esta conversación"
                    )
                    session_switch.setObjectName("bashSessionSwitch")
                    session_switch.setToolTip(
                        "Los comandos Bash del agente se ejecutan y su salida se le manda sin más avisos, "
                        "solo en esta conversación. "
                        "Una conversación nueva o reanudada empieza sin este permiso."
                    )
                    layout.addWidget(session_switch)
            preview = QPlainTextEdit()
            preview.setReadOnly(True)
            preview.setPlainText(diff)
            layout.addWidget(preview)
            buttons = QHBoxLayout()
            layout.addLayout(buttons)
            buttons.addStretch()
            reject = QPushButton("Rechazar")
            reject.setDefault(True)
            reject.clicked.connect(dialog.reject)
            allow = QPushButton("Ejecutar una vez" if kind == "bash" else "Compartir con el modelo")
            allow.setAutoDefault(False)
            allow.clicked.connect(dialog.accept)
            if session_switch is not None:
                session_switch.toggled.connect(
                    lambda enabled: allow.setText(
                        "Permitir esta conversación y ejecutar" if enabled else "Ejecutar una vez"
                    )
                )
                session_switch.toggled.connect(lambda enabled: warning.setText(BASH_WARNING[enabled]))
            buttons.addWidget(reject)
            buttons.addWidget(allow)
            worker.finished.connect(dialog.reject)
            self._asking[approval_id] = (worker, tool_name, args, diff, dialog)
            self.mobile.touch()
            try:
                accepted = dialog.exec() == QDialog.DialogCode.Accepted
            finally:
                self._asking.pop(approval_id, None)
            allow_for_session = accepted and session_switch is not None and session_switch.isChecked()
            dialog.deleteLater()
            if worker.isRunning():
                decision = "conversation" if allow_for_session else accepted
                if allow_for_session:
                    session_key = (
                        str(getattr(worker, "session_id", "") or self._session_id or ""),
                        str(Path(getattr(worker, "working_dir", None)
                                 or self.controller.working_dir).resolve()))
                    self._bash_allow_session = session_key
                    self._bash_allow_sessions.add(session_key)
                    worker.allow_bash_session = True
                worker.resolve_approval(approval_id, decision)
            return
        self.changes_panel.refresh()
        owner = worker or self._worker
        self._waiting_approvals[approval_id] = (owner, tool_name, args, diff, None)
        self._show_approval(approval_id)
        self.mobile.touch()

    def _show_approval(self, approval_id: str) -> None:
        owner, tool_name, args, diff, _card = self._waiting_approvals[approval_id]
        card = self.chat.add_approval_card(
            approval_id, tool_name, args, diff,
            origin=self._worker_origin(owner) if owner is not None else "",
            take_keyboard=owner is not None and owner is self._worker)
        self._waiting_approvals[approval_id] = (owner, tool_name, args, diff, card)

        def answered(approved, aid=approval_id, w=owner):
            self._waiting_approvals.pop(aid, None)
            if w is not None:
                w.resolve_approval(aid, approved)
            self.mobile.touch()

        card.decision_made.connect(answered)
        # Drawn after the answer is on its way: the scenery can never hold a decision.
        card.decision_made.connect(lambda approved, c=card: self._approval_answered(c, approved))
        self.chat.bay.show_state("approval", self._event_path(args))

    @staticmethod
    def _event_path(arguments: dict) -> str:
        paths = arguments.get("paths") or []
        return str(arguments.get("path") or arguments.get("source") or (paths[0] if paths else "") or "")

    def _approval_answered(self, card, approved) -> None:
        self._flight = None
        if card.arguments.get("approval_kind") in {"command", "gus_model"} or not motion().moves():
            return
        if approved:  # the lines only fly once the change was really applied
            self._flight = (card.diff, card.last_place)
        else:
            LandingLines(self, card.diff, card.last_place, None).begin()

    def _land_change(self, path: str) -> None:
        flight, self._flight = self._flight, None
        bay = self.chat.bay
        if flight is None:
            bay.light_up(path)
            return
        if bay.isVisible():
            bay.show_state("editing", path)
            target = bay.mapTo(self, bay.door(path))
        else:
            tabs = self.panel_bar.inspector
            target = tabs.mapTo(self, tabs.rect().topLeft()) if tabs.isVisible() else self._logo.mapTo(
                self, self._logo.rect().center())
        LandingLines(self, flight[0], flight[1], target, on_land=lambda: bay.light_up(path)).begin()

    def _on_tool_call(self, event: dict) -> None:
        tool_name = event.get("tool", "?")
        arguments = event.get("arguments", {})
        path = self._event_path(arguments)
        if path:  # a command has no place of its own: the beam keeps searching
            self.chat.bay.show_state("editing" if tool_name in {"write", "edit"} else "reading", path)
        else:
            self.chat.bay.show_state("thinking")
        self._draw_tool_call(event)
        self.chat.set_agent_progress({"phase": "tool", "tool": tool_name})
        # Also update the ToolsPanel for detailed view
        self.tools_panel.on_tool_call(event)

    def _draw_tool_call(self, event: dict) -> None:
        call_id = event.get("id", "")
        card = self.chat.add_tool_call(event.get("tool", "?"), event.get("arguments", {}))
        self._stream_active = True
        if card and call_id:
            self._tool_cards[call_id] = card

    def _draw_tool_result(self, event: dict) -> None:
        card = self._tool_cards.get(event.get("id", ""))
        if card:
            success = event.get("success", False)
            stdout = event.get("stdout", "")
            stderr = event.get("stderr", "")
            evidence = event.get("evidence")
            card.set_result(success, stdout, stderr, evidence, cancelled=event.get("error_code") == "CANCELLED",
                            error_code=event.get("error_code", ""), returncode=event.get("returncode"),
                            presentation=event.get("presentation"),
                            stdout_truncated=event.get("stdout_truncated", False),
                            stderr_truncated=event.get("stderr_truncated", False))

    def _redraw_running_turn(self, trail: TurnTrail) -> None:
        """The turn that went on while another conversation was in front, exactly as far as it got.

        Its last bubble stays open: the next fragment and the result of the open call land
        where they would have landed without leaving.
        """
        self._stream_active = False
        with self.chat.replaying():
            for kind, value in trail.items:
                if kind in {"text", "reasoning"}:
                    if not self._stream_active:
                        self.chat.start_assistant_stream()
                        self._stream_active = True
                    (self.chat.append_chunk if kind == "text" else self.chat.append_reasoning)("".join(value))
                elif kind == "tool_call":
                    self._draw_tool_call(value)
                elif kind == "tool_result":
                    self._draw_tool_result(value)
                elif kind == "steer":
                    self.chat.add_user_message(value)

    def _on_tool_result(self, event: dict) -> None:
        evidence = event.get("evidence") or {}
        self._draw_tool_result(event)
        # Also update the ToolsPanel
        self.tools_panel.on_tool_result(event)
        self.changes_panel.refresh()
        if hasattr(self.evidence_panel, "record_tool_receipt"):
            self.evidence_panel.record_tool_receipt(event)

        # Refresh editor/workspace if file was written
        tool_name = event.get("tool", "")
        if not event.get("success") and tool_name in {"write", "edit"}:
            self._flight = None  # approved, but it could not be applied: nothing lands
        if (event.get("evidence") or {}).get("command", {}).get("output"):  # Bash ran, even if it failed
            command = str(event.get("arguments", {}).get("command", ""))
            self.workspace.refresh_git_status()
            self.github_panel.folder_touched(
                self.controller.working_dir, remote=tool_name.startswith("local_") or talks_to_github(command))
        if event.get("success") and tool_name in {"write", "edit", "run_command"}:
            self.workspace.refresh_git_status()
            args = event.get("arguments", {})
            p = (evidence or {}).get("proposal", {}).get("path") or args.get("path")
            paths = [p] if p else (evidence or {}).get("changeset", {}).get("paths", [])
            for path in paths[:8]:
                self._land_change(str(path))
            if self.editor_panel.current_path and any((self.controller.working_dir / path).resolve() == self.editor_panel.current_path.resolve() for path in paths) and not self.editor_panel.dirty():
                self.editor_panel.reload_current_file()
                self._refresh_diff()

    def _on_session_done(self, session_id: str, worker=None) -> None:
        if worker is not None and not self._is_current_worker(worker):
            self.conversations_panel.refresh()
            return
        self.chat.end_assistant_stream()
        self._stream_active = False
        cancelled = self._worker is not None and self._worker._cancelled
        self.chat.finish_turn(not cancelled)
        self.chat.set_status_ready()
        if cancelled:
            self.chat.add_system_message("Turno detenido · respuesta parcial conservada")
        self._update_statusbar()
        self.resident_panel._refresh_lists()
        self.conversations_panel.refresh()

    def _worker_finished(self, worker=None) -> None:
        if worker is not None:
            self._terminal_steers_left(worker)
        self._finish_checkpoint(worker or self._worker)
        self._expire_approvals(worker or self._worker)
        if worker is not None:
            key = self._worker_key(worker.working_dir, worker.session_id)
            if self._workers.get(key) is worker:  # its successor may already be running
                del self._workers[key]
            if not self._is_current_worker(worker):
                self._sync_permissions()
                if Path(worker.working_dir).resolve() == self.controller.working_dir.resolve():
                    self.changes_panel.refresh()
                    self.workspace.refresh_git_status()
                self.conversations_panel.refresh()
                return
        self.context_meter.end_turn()
        self.systems_panel.set_activity()
        self._sync_permissions()
        self.changes_panel.refresh()
        self.conversations_panel.refresh()
        self.settings_panel.refresh_grants()
        self._sync_plan_queue_ui()
        if self._pending_new_session:
            self._pending_new_session = False
            self._new_session()
        elif worker is not None and not getattr(worker, "_cancelled", False) \
                and not getattr(worker, "last_diagnostic", None):
            # [>>] queue: el siguiente prompt arranca solo tras un cierre limpio.
            # Tras Detener o error no se dispara nada: queda visible en el panel.
            QTimer.singleShot(0, lambda: self._dispatch_queued_prompt())

    def _on_agent_error(self, message: str, worker=None) -> None:
        if worker is not None and not self._is_current_worker(worker):
            self.conversations_panel.refresh()
            return
        self.chat.end_assistant_stream()
        self.chat.finish_turn(False)
        self._stream_active = False
        self.chat.set_status_error(message)
        diagnostic = getattr(self._worker, "last_diagnostic", {}) or {}
        kind = diagnostic.get("kind", "")
        retry = diagnostic.get("retry", {}) or {}
        # A rate limit is an account limit: the honest exits are waiting,
        # shrinking the context each step resends, or another provider.
        # Another model of the same provider is a dead end and is not offered.
        if kind == "rate" or "PROVIDER_HTTP_429" in message:
            kind = "rate"
            lines = [message]
            if retry.get("exhausted"):
                lines.append(f"La reconexión automática ya lo intentó {retry.get('attempts', 0)} veces "
                             f"durante {retry.get('elapsed', 0)} s (horario 5 s → 10 s → 30 s hasta 3:00) y el límite sigue.")
            if retry.get("used_last_minute"):
                ceiling = retry.get("ceiling")
                lines.append(f"Estimado por este IDE: ~{round(retry['used_last_minute'] / 1000)}k tok/min enviados "
                             "en el último minuto" + (f", techo aprendido ~{round(ceiling / 1000)}k tok/min." if ceiling
                             else "; el proveedor no declara su límite exacto y otros programas con la misma clave no se ven desde aquí."))
            if retry.get("context_tokens"):
                lines.append(f"Cada paso reenvía ~{round(retry['context_tokens'] / 1000)}k tokens de contexto; "
                             "compactarlo deja sitio dentro del minuto.")
            if retry.get("provider_wait"):
                lines.append(f"El proveedor pidió esperar {round(retry['provider_wait'])} s; no se reintenta antes de eso.")
            message = chr(10).join(lines)
        actions = []
        if self._last_prompt:
            actions.append(("Reintentar mismo modelo",
                            lambda p=self._last_prompt: self._retry_last_prompt(p, resume=True)))
            if kind == "rate":
                actions.append(("Compactar contexto y reintentar",
                                lambda p=self._last_prompt: self._retry_last_prompt(p, resume=True, compact=True)))
        actions.append(("Revisar Providers", self.open_providers))

        provider = self.provider_combo.currentData() or ""
        current_model = self.model_combo.currentText().strip()
        candidates: list[str] = []
        for m in self._discovered_models.get(provider, []):
            if m not in candidates:
                candidates.append(m)
        for i in range(self.model_combo.count()):
            m = self.model_combo.itemText(i).strip()
            if m and m not in candidates:
                candidates.append(m)
        # Fallback sensible alternatives for common providers when catalog hasn't been fetched yet
        if len(candidates) <= 1 and provider:
            pconf = self.controller.providers().get(provider, {})
            ptype = pconf.get("provider", provider)
            fallbacks = {
                "nvidia": [
                    "meta/llama-3.3-70b-instruct",
                    "qwen/qwen2.5-coder-32b-instruct",
                    "deepseek-ai/deepseek-r1",
                    "nvidia/llama-3.1-nemotron-70b-instruct",
                ],
                "openai": ["gpt-4.1", "gpt-4.1-mini", "o4-mini"],
                "anthropic": ["claude-sonnet-4-20250514", "claude-3-5-haiku-latest"],
                "google": ["gemini-2.5-pro", "gemini-2.5-flash"],
            }.get(ptype, [])
            for m in fallbacks:
                if m not in candidates:
                    candidates.append(m)

        switcher = (candidates, current_model, self._retry_with_model) if self._last_prompt and kind != "rate" else None
        provider_switcher = None
        if kind == "rate" and self._last_prompt:
            others = [name for name in self.controller.providers() if name != provider]
            provider_switcher = (others, provider, self._retry_with_provider)
        card = self.chat.add_recovery_card("Error en el turno del agente", message, actions,
                                           model_switcher=switcher, provider_switcher=provider_switcher)
        # Trigger background model discovery for this provider if we don't have its live catalog yet
        if provider and provider not in self._discovered_models and hasattr(self.config_panel, "discover_models_silent"):
            def _fill_card(models_list, c=card, cur=current_model):
                combo = getattr(c, "model_combo", None)
                if combo is None:
                    return
                try:
                    existing = {combo.itemText(i) for i in range(combo.count())}
                    for m in models_list:
                        if m != cur and m not in existing:
                            combo.addItem(model_icon(m), m)
                except RuntimeError:
                    pass
            self.config_panel.discover_models_silent(provider, _fill_card)

    def _escape_in_composer(self) -> None:
        """Esc answers the open question first: the button says "N o Esc". Only then it stops the turn."""
        card = next((card for owner, *_request, card in self._waiting_approvals.values()
                     if owner is self._worker and card is not None and not card._decided), None)
        if card is not None:
            card.reject_button.click()
        else:
            self._stop_agent()

    def _stop_agent(self) -> None:
        # Solo el turno de la conversación visible, resuelto por su clave:
        # con turnos en paralelo, Detener nunca cancela el de otra.
        worker = self._running_worker(self.controller.working_dir, self._session_id)
        if worker is None or getattr(worker, "_cancelled", False):
            return
        self._worker = worker
        self.chat.set_status_stopping()
        worker.cancel()
        self.chat.add_system_message("Detención solicitada · se conservará la respuesta parcial recibida.")

    #: Bounded close: never wait longer than this per worker, never retry more than this.
    CLOSE_WAIT_MS = 1500
    CLOSE_MAX_RETRIES = 4

    def _running_workers(self) -> list:
        """Every QThread worker the window owns that is currently running."""
        candidates = list(self._workers.values())
        for owner, attr in ((self, "_worker"), (self, "_ping_worker"), (self.config_panel, "_worker"),
                            (self.config_panel.subscriptions, "_worker"),
                            (self.github_panel, "_worker"), (self.tests_panel, "_worker"),
                            (self.spaces_panel, "_worker"),
                            (getattr(self, "worktrees_panel", None), "_worker")):
            if owner is None:
                continue
            worker = getattr(owner, attr, None)
            if worker is not None and worker not in candidates:
                candidates.append(worker)
        from ui.panels.config import _INSPECTIONS
        candidates.extend(w for w in [*_INSPECTIONS, *self.github_panel.running_jobs()] if w not in candidates)
        running = []
        for worker in candidates:
            try:
                if worker.isRunning() or not worker.isFinished():
                    running.append(worker)
            except RuntimeError:  # pragma: no cover - C++ object already destroyed
                continue
        return running

    def _shutdown_workers_and_terminal(self) -> list:
        """Stop host terminal and cancel+wait all running QThread workers (bounded)."""
        self.controller.subagent_manager.cancel_all()
        terminal = getattr(self, "terminal_panel", None)
        if terminal is not None and hasattr(terminal, "shutdown"):
            try:
                terminal.shutdown()
            except Exception:  # pragma: no cover - never let close raise
                pass
        running = self._running_workers()
        if not running:
            return []
        for worker in running:
            try:
                worker.cancel()
            except Exception:  # pragma: no cover
                pass
        still_running = []
        for worker in running:
            try:
                if not worker.wait(self.CLOSE_WAIT_MS):
                    still_running.append(worker)
            except Exception:  # pragma: no cover
                still_running.append(worker)
        return still_running

    def close(self) -> bool:
        if not self.isVisible() and not self.editor_panel.unsaved():
            still_running = self._shutdown_workers_and_terminal()
            for worker in still_running:
                try:
                    worker.finished.connect(worker.deleteLater)
                    worker.setParent(None)
                except Exception:  # pragma: no cover
                    pass
            self.close_all_panel_windows()
        return super().close()

    def _restart(self) -> None:
        """Close as always; ui.main starts the same command again once everything is saved."""
        self._restart_requested = True
        self.close()

    def closeEvent(self, event) -> None:
        # P0-1: a running QThread destroyed with its parent aborts the process (SIGABRT).
        retries = int(getattr(self, "_close_retries", 0))
        if not retries and not self.editor_panel.confirm_close():
            self._restart_requested = False
            event.ignore()
            return
        self._stop_mobile_share()
        self.mobile.close()
        still_running = self._shutdown_workers_and_terminal()
        if still_running:
            if retries < self.CLOSE_MAX_RETRIES:
                # Workers refused to stop in time: retry a bounded number of times so the
                # user never sees a hang, but we never destroy a running QThread either.
                self._close_retries = retries + 1
                event.ignore()
                QTimer.singleShot(100, self, self.close)
                return
            # Exhausted retries: keep the workers alive (orphan them from the window so
            # Qt does not delete a running thread) and let the window close.
            for worker in still_running:
                try:
                    worker.finished.connect(worker.deleteLater)
                    worker.setParent(None)
                except Exception:  # pragma: no cover
                    pass
        self._close_retries = 0
        self.close_all_panel_windows()
        super().closeEvent(event)
        if event.isAccepted() and self._restart_requested:
            QApplication.instance().setProperty("restart", True)

    def keyPressEvent(self, event) -> None:
        key = event.key()
        card = self.chat.active_approval_card()
        if card is not None and not card._decided:
            if key == Qt.Key.Key_Y:
                card.approve_button.click()
                event.accept()
                return
            elif key in (Qt.Key.Key_N, Qt.Key.Key_Escape):
                card.reject_button.click()
                event.accept()
                return

        if key == Qt.Key.Key_Escape:
            if self._worker is not None and self._worker.isRunning():
                self._stop_agent()
                event.accept()
                return

        super().keyPressEvent(event)
