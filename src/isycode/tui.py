#!/usr/bin/env python3
"""ISyCode — local-first terminal agent with optional IsyMotron runtime.

Aesthetic inspired by Crush: banner with diagonal hatch, soft side panel,
gentle colors. But friendlier to normal users than OpenCode's hard black bar.

Chat-first: plain messages stream instantly, model reasoning streams into a
click-to-expand ThoughtBlock (collapsed to "thought for Xs" when done).
IsyMotron is an optional plugin: /plan <intent> uses its capability runtime.

Widgets and modals live in tui_theme, tui_widgets, tui_composer, and
tui_screens_*. TUIApp re-exports them so existing imports keep working.
Session, idea, queue, and harness methods live on SessionMixin in
tui_app_sessions.py. File, skill, and LSP rail methods live on
RailMixin in tui_app_rail.py. Provider, model, and key methods live
on ProviderMixin in tui_app_providers.py. Authority menu and grant
methods live on AuthorityMixin in tui_app_authority.py.
Remote access lives on RemoteMixin in tui_app_remote.py.
Workspace effects live on WorkspaceMixin in tui_app_workspace.py.
Chat tools and subagents live on ToolMixin in tui_app_tools.py.
The chat turn lives on ChatMixin in tui_app_chat.py.
The menu kind table and built-in commands live on MenuMixin in
tui_app_menu.py.
"""
from __future__ import annotations

import sys
import os
import asyncio
from isycode.asyncio_compat import note_cancel_requested
import json
from pathlib import Path
from typing import Any, ClassVar

from isycode.config import (
    ConfigurationError, discover_workspace_identity, gateway_workspace_id,
    find_isymotron_root,
)
from isycode.authority import workspace_parent
from isycode.chat_sessions import ChatSessionStore
from isycode.session_owner import ChatSessionOwner
from isycode.work_list import SessionMessageScreen, WorkList, clock_label
from datetime import datetime
from isycode.credential_owner import CredentialUseOwner
from isycode.search import TextMatch
from isycode.workspace_setup import (
    WorkspaceSetupStore, new_workspace_choice,
)
from isycode import festive
from isycode.localization import configure_locale, language_msgid, tr
from isycode.user_defaults import UserDefaultsStore
from isycode.tui_presentation import MenuHeading
from isycode.throughput import ThroughputMeter
from isycode.usage import UsageLedger
from isycode.shortcuts import APP_SHORTCUTS
from isycode.catalog import (
    ROLE_CYCLE, role_color,
)
from isycode.credentials import (
    CredentialVaultError, set_saved_secret_reader,
)
from isycode.approvals import ActionApprovalStore
from isycode.workspace_authority import (
    WorkspaceAuthority, WorkspaceAuthorityError,
)
from isycode.workspace_folders import WorkspaceFolders
# Re-exported for the test surfaces that import the screens from the app module.
from isycode.folder_screens import (
    AddWorkspaceFolderScreen as AddWorkspaceFolderScreen,
    AutomaticEditsWarningScreen as AutomaticEditsWarningScreen)
from isycode.action_runtime import (
    LocalWorkspaceReadOwner, GritPeersOwner,
)
from isycode.chat_transport import provider_complete
from isycode.mcp_local import LocalMCPOwner
from isycode.prompt_expansion import (
    read_result_text,
)
from isycode.clipboard_owner import CLIPBOARD_TARGET, ClipboardOwner
from isycode.action_audit import add_decision_listener, remove_decision_listener
from isycode.sentinel_rail import SentinelFeed
from isycode.terminal_safety import install as _install_terminal_safety

_install_terminal_safety()  # untrusted text never reaches the terminal as control codes
from isycode.workspace_config_owner import WorkspaceConfigOwner
from isycode.authority_view import (
    displayed_on,
)
from isycode.broker import (
    BrokerRegistry,
)
from isycode.contracts import (
    AgentRuntime,
    CatalogSnapshot,
    OpenIsyClientFactory,
    RuntimeFactory,
    WorkspaceFactory,
)

try:
    ISYMOTRON_ROOT: Path | None = find_isymotron_root()
except ConfigurationError:
    ISYMOTRON_ROOT = None
if ISYMOTRON_ROOT is not None:
    for import_root in (ISYMOTRON_ROOT, ISYMOTRON_ROOT / "core", ISYMOTRON_ROOT / "hosts"):
        import_root_text = str(import_root)
        if import_root_text not in sys.path:
            sys.path.insert(0, import_root_text)

from textual.app import App, ComposeResult, ScreenStackError
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.css.query import NoMatches
from textual.dom import NoScreen
from textual.geometry import Size
from textual.events import Key, Resize
from textual.widget import Widget
from textual.widgets import (
    Static, Input, Footer, Button, Tree, TextArea, OptionList,
)
from rich.text import Text

try:
    from agents.planner import PlanRejected  # type: ignore[reportMissingImports]
except ModuleNotFoundError:
    class PlanRejected(RuntimeError):
        """A planner rejection raised only when an optional runtime is present."""

from isycode.providers import (
    PRESETS, PROVIDER_SCREEN, Provider, ProviderError, load_provider_key,
    resolved_chat_model, selected_model_name, selected_provider_name,
)
from isycode.plugins import PluginRegistry
from isycode.lsp import discover_servers
from isycode.workspace import IsyMotronWorkspace
from isycode.openisy_client import OpenIsyClient
from isycode.runtime import IsyMotronRuntime
from isycode.mobile_host import MobileHost, MobileHostOwner
from isycode.tailscale import (
    DEFAULT_GATEWAY_PORT, TailscaleAdapter, TailscaleSnapshot,
)
from isycode.tailscale_login import TailscaleLoginOwner
import time as _time

# Surfaces live in sibling modules. Names stay importable from isycode.tui.
from isycode.tui_theme import (
    TEXT,
    MUTED,
    GREEN,
    YELLOW,
    RED,
    CYAN,
    _fit_cells,
)
from isycode.tui_widgets import (
    fit_rail_button,
    PreviewOptionList,
    ActivityStatus,
    IdleBoard,
    ExpandableBox,
    SidePanel,
    ChatArea,
    SelectableText,
    CommandOutputCard,
    motion_tick,
)
from isycode.tui_composer import (
    IdeaBox,
    ShellBox,
    QueuedBox,
    PromptArea,
    TasksPanel,
    BarSpacer,
)
from isycode.tui_screens_approval import (
    ApprovalScreen,
    ConfirmScreen,
    WriteApprovalScreen,
)
from isycode.tui_screens_grants import (
    WorkspaceSetupScreen,
    GlobalRecurringDefaultScreen,
    QuickStartScreen,
    WorkspaceModeScreen,
)
from isycode.tui_screens_harness import (
    ModelsScreen,
)
from isycode.tui_screens_sessions import (
    QueuedMessagesScreen,
    IdeaBacklogScreen,
    AgentQuestionScreen,
)

from isycode.tui_app_sessions import SessionMixin
from isycode.tui_app_rail import RailMixin
from isycode.tui_app_providers import ProviderMixin
from isycode.tui_app_gus import GusMixin
from isycode.tui_app_authority import AuthorityMixin
from isycode.tui_app_remote import RemoteMixin
from isycode.tui_app_workspace import WorkspaceMixin
from isycode.tui_app_chat import ChatMixin
from isycode.tui_app_tools import ToolMixin, _tool_display_context
from isycode.tui_app_menu import MenuMixin

# ── Re-exports: names the rest of the tree imports from this module.
# The unused-import pass removed them as unused *inside* tui.py; the
# explicit `as` aliases mark the re-export contract (freeze fix, ADR 0014).
from isycode.tui_widgets import (
    BoxTitle as BoxTitle,
    QuietScrollBar as QuietScrollBar,
    QuietVerticalScroll as QuietVerticalScroll,
    ThoughtBlock as ThoughtBlock,
    ToolActivityGroup as ToolActivityGroup,
)
from isycode.tui_screens_approval import (
    BrowserReadPreviewScreen as BrowserReadPreviewScreen,
    CommandApprovalScreen as CommandApprovalScreen,
    CommitApprovalScreen as CommitApprovalScreen,
    DeleteSessionScreen as DeleteSessionScreen,
    LocalMCPConfirmScreen as LocalMCPConfirmScreen,
)
from isycode.tui_screens_grants import (
    GrantProviderNetworkScreen as GrantProviderNetworkScreen,
    GrantWorkspaceReadScreen as GrantWorkspaceReadScreen,
)
from isycode.tui_screens_harness import (
    HarnessFolderConfirmScreen as HarnessFolderConfirmScreen,
    HarnessModelConfirmScreen as HarnessModelConfirmScreen,
    HarnessTranscriptConfirmScreen as HarnessTranscriptConfirmScreen,
    MultiHarnessScreen as MultiHarnessScreen,
)
from isycode.tui_screens_sessions import (
    IdeaNoteScreen as IdeaNoteScreen,
    PastedTextScreen as PastedTextScreen,
    SessionSearchScreen as SessionSearchScreen,
    ShellProcessesScreen as ShellProcessesScreen,
    LiveShellOutputScreen as LiveShellOutputScreen,
)
from isycode.tui_composer import QueuedTitle as QueuedTitle
from isycode.file_picker import SiblingFolderPickerOwner as SiblingFolderPickerOwner
from isycode.tui_theme import (
    _authority_capability_label as _authority_capability_label,
    plain_text as plain_text,
    switch_row as switch_row,
)


_IS_WINDOWS = sys.platform == "win32"


def _terminal_grid_size() -> tuple[int, int] | None:
    """Read the console window grid, not the scrollback buffer size.

    Textual's Windows event loop reports ``WINDOW_BUFFER_SIZE_RECORD.dwSize``.
    On conhost that is the screen buffer, which can stay larger than the
    visible window after a monitor or DPI change, leaving the TUI painting the
    old grid. ``os.get_terminal_size`` asks for the visible window rectangle.
    """
    try:
        size = os.get_terminal_size(sys.__stdout__.fileno())
    except (AttributeError, OSError, ValueError):
        return None
    if size.columns <= 0 or size.lines <= 0:
        return None
    return size.columns, size.lines


def format_terminal_title(session_title: str | None, workspace_name: str = "") -> str:
    """Format a safe terminal tab/window title as ``ISyCode | <session>``."""
    def _clean(raw: str | None) -> str:
        if not isinstance(raw, str):
            return ""
        # Strip control chars (including ESC/BEL) so untrusted titles can never inject OSC sequences.
        return " ".join("".join(ch if ch.isprintable() else " " for ch in raw).split())

    label = _clean(session_title)
    if not label or label in {"New session", "Draft conversation"}:
        label = _clean(workspace_name) or label
    if not label:
        return "ISyCode"
    if len(label) > 40:
        label = label[:37].rstrip() + "…"
    return f"ISyCode | {label}"


class UsageStatus(Static):
    """The rail and Idea box can resize this column after a terminal resize."""

    def on_resize(self) -> None:
        self.app._refresh_usage()


class TUIApp(SessionMixin, RailMixin, ProviderMixin, GusMixin, AuthorityMixin, RemoteMixin, WorkspaceMixin, ToolMixin, ChatMixin, MenuMixin, App):
    """ISyCode TUI — Crush-inspired, chat-first, IsyMotron as a plugin."""

    # Textual measures auto-height parents before resolving vh constraints
    # on their children. Give modal scroll regions cell budgets at each size.
    VERTICAL_BREAKPOINTS: ClassVar[list[tuple[int, str]]] = [
        (0, "-short-dialog"), (24, "-rows24"), (30, "-rows30"), (40, "-rows40"), (54, "-rows54"),
    ]
    ENABLE_COMMAND_PALETTE = False
    ALLOW_SELECT = True
    CTRL_C_QUIT_WINDOW_S = 3.0

    CSS_PATH = [Path(__file__).with_name("isycode.tcss"),
                Path(__file__).with_name("design.tcss")]

    BINDINGS = [Binding(
        item.key, item.action, item.label,
        show=not item.hidden, priority=item.priority)
        for item in APP_SHORTCUTS]

    def __init__(
        self,
        *,
        runtime_factory: RuntimeFactory = IsyMotronRuntime,
        workspace_factory: WorkspaceFactory = IsyMotronWorkspace,
        openisy_client_factory: OpenIsyClientFactory = OpenIsyClient,
        initial_view: str = "overview",
        initial_prompt: str = "",
        auto_submit_prompt: bool = False,
        initial_mode: str | None = None,
    ):
        super().__init__()
        # Lanes exist before the per-conversation assignments below, which are properties.
        self._install_conversation_lanes()
        self._runtime_factory = runtime_factory
        self._workspace_factory = workspace_factory
        self._openisy_client_factory = openisy_client_factory
        self._initial_view = initial_view
        self._initial_prompt = initial_prompt
        self._auto_submit_prompt = auto_submit_prompt
        self._initial_mode = initial_mode if initial_mode in {"classic", "flow", "security"} else None
        self._openisy_refresh_generation = 0
        # F-01 readiness: set once _startup_workspace finishes (success or failure)
        # so tests and callers never have to guess with blind pilot.pause() loops.
        self._ready_event = asyncio.Event()
        self._history: list[dict] = []
        self._last_context_input_tokens = None
        self._tool_history: list[dict] = []
        self._sentinel_feed = SentinelFeed()
        self._idea_box = ""
        self._idea_nudge_due = False
        self._idea_nudge_timer = None
        self._usage = UsageLedger()
        self._unsupported_stream_usage: set[tuple[str, str, str]] = set()
        self._antigravity_quota: dict[str, Any] | None = None
        self._antigravity_quota_at: float = 0.0
        self._throughput = ThroughputMeter()
        self._presence_rows = None
        self._model_line = ""
        self._model_line_style = MUTED
        # Model-written notes replacing history that no longer fits the budget.
        self._conversation_summary = ""
        self._conversation_recent_context = ""
        self._chat_turn_task: asyncio.Task | None = None
        self._pending_steering: list[str] = []
        self._queued_messages: list[str] = []
        self._selected_queued_message: str | None = None
        self._active_chat_provider: tuple[str, str] | None = None
        self._steering_try_active = False
        self._steering_restore_positions: dict[str, list[int]] = {}
        self._idea_backlog: list[str] = []
        from isycode.image_attachments import ImageAttachments
        self._shell_jobs = {}
        self._foreground_shell_job_id = None
        self._shell_mode = False
        self._command_run_lock = asyncio.Lock()
        self._image_attachments = ImageAttachments()
        self._agent_tasks: list[dict[str, str]] = []
        self._tasks_collapsed = False
        self._mcp_local: LocalMCPOwner | None = None
        self._action_approvals = ActionApprovalStore()
        self._workspace_config_values: dict[str, Any] | None = None
        self._workspace_config_warning = ""
        self._console_search_hits: list[tuple[Static, TextMatch]] = []
        self._console_search_index = -1
        self._plugins = PluginRegistry()
        self._last_plan = None
        self._last_runtime: AgentRuntime | None = None
        self._last_plan_origin = ""
        self._last_plan_host = ""
        self._last_plan_context: str | None = None
        self._armed_at: float = 0.0
        self._armed_plan_id: str | None = None
        self._armed_plan_digest: str | None = None
        self._armed_context: str | None = None
        self._loop_task: asyncio.Task | None = None
        self._chat_request_task: asyncio.Task | None = None
        self._quit_armed_until: float = 0.0
        self._quit_arm_timer = None
        self._workspace_identity = discover_workspace_identity(Path.cwd())
        self._launch_dir = self._workspace_identity.launch_dir
        self._workspace_root = self._workspace_identity.workspace_root
        self._workspace: Path | None = None
        self._workspace_setup: WorkspaceSetupStore | None = None
        self._chat_sessions: ChatSessionStore | None = None
        self._active_chat_session_id: str | None = None
        self._chat_session_owner: ChatSessionOwner | None = None
        self._session_save_warned = False
        self._workspace_generation = 0
        self._file_path = ""
        self._file_browser_alias = "main"
        self._selected_file_path: str | None = None
        self._slash_matches: list[dict] = []
        self._command_names: list[str] = []
        self._subagent_running = False
        self._child_task = ""
        self._child_title = ""
        self._pending_user_sent_at: str | None = None
        self._subagent_task: asyncio.Task | None = None
        self._active_skills: list[str] = []
        self._command_entries: list[dict[str, str]] = []
        self._menu_entries: list[dict[str, str]] = []
        self._menu_filtered: list[dict[str, str]] = []
        self._menu_stack: list[tuple[str, str, list[dict[str, str]]]] = []
        self._menu_mode = ""
        self._menu_title = ""
        self._settings_category = ""
        self._provider_key_target = ""
        self._active_role: dict[str, str] | None = self._load_global_default_role()
        self._review_used = False
        self._pending_review: tuple[str, str] | None = None
        self._review_request_task: asyncio.Task | None = None
        self._mobile_host = MobileHost()
        self._mobile_host_owner: MobileHostOwner | None = None
        self._tailscale_adapter = TailscaleAdapter(gateway_port=DEFAULT_GATEWAY_PORT)
        self._tailscale_snapshot: TailscaleSnapshot | None = None
        self._tailscale_login_owner: TailscaleLoginOwner | None = None
        self._tailscale_login_attempt: str | None = None
        # Saved Bridge opt-in is intentionally ignored until an execution owner is wired.
        self._bridge_enabled = False
        self._agent_context: dict[str, str] | None = None
        self._retry_prompt: str | None = None
        self._session_auto_edits: set[str] = set()
        self._batch_decisions: dict[str, str] = {}
        try:
            defaults = UserDefaultsStore().load()
            self._compact_marquee_default = defaults.get("compact_marquee", False)
            self._notification_sounds = defaults.get("notification_sounds", True)
            self._high_contrast = defaults.get("high_contrast", False)
            self._reduced_motion = defaults.get("reduced_motion", False)
            self._ascii_only = defaults.get("ascii_only", False)
            self._festive_lights = defaults.get("festive_lights", True)
            self._sidebar_file_preview = defaults.get("sidebar_file_preview", False)
            self._locale = defaults.get("locale", "es")
        except (OSError, ValueError):
            self._compact_marquee_default = False
            self._notification_sounds = True
            self._high_contrast = False
            self._reduced_motion = False
            self._ascii_only = False
            self._festive_lights = True
            self._sidebar_file_preview = False
            self._locale = "es"
        festive.allow(self._festive_lights)
        configure_locale(self._locale)
        from isycode.tui_theme import set_ascii_only
        set_ascii_only(self._ascii_only)
        self._provider_env_override = bool(os.environ.get("ISYCODE_PROVIDER"))
        self._model_env_override = bool(os.environ.get("ISYCODE_MODEL"))
        self._draft_text = initial_prompt
        self._draft_timer = None
        # False until the startup journal verification ends (see _load_sentinel_journal).
        self._journal_warm = False
        self._mcp_snapshot = CatalogSnapshot(False, [], "not_checked", "")
        self._skill_snapshot = CatalogSnapshot(False, [], "not_checked", "")
        self._provider_auth_snapshot = CatalogSnapshot(False, [], "not_checked", "")
        self._openisy_provider_snapshot = CatalogSnapshot(False, [], "not_checked", "")
        self._gateway_mcp_snapshot = CatalogSnapshot(False, [], "not_checked", "")
        try:
            self._lsp_inventory = discover_servers()
        except (OSError, RuntimeError, ValueError):
            self._lsp_inventory = []
            self._lsp_status_title = ""
            self._bridge_identity = ""
        self._search_query = ""
        self._search_mode = False
        self._rail_view = "overview"
        self._rail_visible = False
        self._rail_auto_hidden = False
        self._rail_visibility_override: bool | None = None
        self._shutting_down = False
        self._rail_width = 38
        self._rail_compact_width = 28
        self._work_rows: list[dict[str, Any]] = []
        self._work_refresh_lock = asyncio.Lock()
        self._work_refresh_again = False
        self._prompt_history: list[str] = []
        self._prompt_history_idx = -1
        self._prompt_history_draft = ""
        self._session_soft_context_limits: dict[tuple[str, str], int] = {}
        self._tokens_per_char_by_model: dict[tuple[str, str], tuple[float, int]] = {}
        self._last_request_chars: int | None = None
        self._last_output_tokens: int = 0
        self._last_usage_model: tuple[str, str] | None = None
        self._last_terminal_title: str = ""
        self._register_builtin_plugins()

    # ── layout ───────────────────────────────────────────────────

    @staticmethod
    def _composer_hint() -> Text:
        hint = Text(tr("Enter send · Ctrl+J newline · Esc back · Ctrl+P commands · F1 help"), style=MUTED)
        hint.highlight_words(["Enter", "Ctrl+J", "Esc", "Ctrl+P", "F1"], style="bold " + CYAN)
        return hint

    def compose(self) -> ComposeResult:
        with Horizontal(id="workspace-layout"):
            with Vertical(id="main"):
                yield WorkList(id="work-list")
                yield Vertical(id="ishyp-stage")
                yield ChatArea(id="chat")
                yield TasksPanel("", id="agent-tasks")
                with Vertical(id="composer"):
                    with Horizontal(id="queued-row"):
                        yield Static(tr(""), classes="queue-spacer")
                        with Vertical(id="queue-stack"):
                            yield QueuedBox(id="queued-box")
                            with Horizontal(id="queue-notice"):
                                yield Static(tr(""), id="queue-warning")
                                yield Button(tr("[?]"), id="queue-steer-help")
                        yield Static(tr(""), classes="queue-spacer")
                    with Horizontal(id="idea-box-row"):
                        yield ActivityStatus(tr("Chat ready"), id="activity-status")
                        yield IdeaBox(tr("Idea box\nCapture an idea · Ctrl+Shift+Enter"), id="idea-box", markup=False)
                        yield ShellBox(tr("ShellBox · no processes"), id="shell-box", markup=False)
                        yield UsageStatus("", id="usage-status")
                    yield OptionList(id="slash-suggestions")
                    yield PromptArea(id="prompt-input")
                    yield Static(self._composer_hint(), id="composer-hint")
                    with Horizontal(id="command-bar"):
                        yield Button(tr("Sidebar"), id="sidebar-button")
                        yield Button(tr("Sessions"), id="sessions-button")
                        yield Button(tr("Multi Harness"), id="harness-button")
                        # Preserve dynamic labels; these actions are in Settings.
                        yield Button(tr("Providers"), id="providers-button")
                        yield Button(tr("Role"), id="role-button")
                        yield Button(tr("Context"), id="context-button")
                        yield Button(tr("Inject context"), id="inject-context-button")
                        yield Button(tr("Model ▾"), id="model-button")
                        yield BarSpacer(id="bar-spacer")
                        yield Button("", id="shells-button")
                        yield Button("GUS", id="gus-button")
                        yield Button("", id="mode-button")
                        yield Button(tr("⚙"), id="settings-button")
            yield SidePanel(id="side-panel")
        with Vertical(id="action-menu"):
            with Vertical(id="action-card"):
                yield Static(tr("Commands"), id="action-title")
                yield Static("", id="action-description")
                yield Input(placeholder=tr("Filter this list…"), id="action-search")
                with Horizontal(id="action-body"):
                    yield OptionList(id="settings-categories")
                    with Vertical(id="action-results"):
                        yield PreviewOptionList(id="action-list")
                        yield Static(tr(""), id="action-detail")
                yield Static(tr("↑↓ move · Enter open · Click preview · Double-click open · Esc back · Shift+Tab search"),
                             id="action-hint")
                with Vertical(id="key-entry"):
                    yield Static(tr("API key is stored outside this project."), id="key-entry-label")
                    yield Input(placeholder=tr("Paste API key…"), password=True, id="provider-key-input")
                    with Horizontal(id="key-entry-buttons"):
                        yield Button(tr("Save key"), id="save-provider-key", variant="primary")
                        yield Button(tr("Cancel"), id="cancel-provider-key")
        yield Footer(show_command_palette=False)

    def _apply_locale_chrome(self) -> None:
        """Refresh compose-time labels after the interface language changes."""
        buttons = {
            "#sidebar-button": "Sidebar",
            "#sessions-button": "Sessions",
            "#harness-button": "Multi Harness",
            "#providers-button": "Providers",
            "#role-button": "Role",
            "#inject-context-button": "Inject context",
            "#show-overview": "Overview",
            "#show-files": "Files",
            "#refresh-openisy": "Refresh integrations",
            "#file-up": "↑ Up",
            "#file-refresh": ("Refresh", "file rail"),
            "#workspace-folders": "Folders",
            "#workspace-onboarding-open": "Inspect / setup…",
            "#file-copy-path": "Copy path",
            "#file-open-preview": ("Open preview", "file rail"),
            "#file-open-tab": "Tab",
            "#sidebar-new-chat": "+ New side chat",
            "#doc-copy-path": "Copy path",
            "#doc-expand-modal": "Expand",
            "#doc-close-tab": "Close",
            "#lsp-install-hint": "Install commands",
            "#save-provider-key": "Save key",
            "#cancel-provider-key": "Cancel",
        }
        for widget_id, msgid in buttons.items():
            msgid, context = msgid if isinstance(msgid, tuple) else (msgid, None)
            try:
                button = self.query_one(widget_id, Button)
                button.label = tr(msgid, context=context)
                if widget_id in {"#file-up", "#doc-close-tab"}:
                    fit_rail_button(button, str(button.label))
            except (NoMatches, NoScreen, ScreenStackError):
                continue
        try:
            self.query_one("#context-button", Button).label = self._context_button_label()
        except (NoMatches, NoScreen, ScreenStackError):
            pass
        self._paint_shell_box()
        statics = {
            "#composer-hint": self._composer_hint(),
            "#action-hint": "↑↓ move · Enter open · Click preview · Double-click open · Esc back · Shift+Tab search",
            "#key-entry-label": "API key is stored outside this project.",
            "#file-preview": "Select a file to preview it.",
            "#sidebar-chooser-title": "Open in sidebar",
            "#rail-footer-hint": "enter open · esc back · ↑/↓ move · → hide",
        }
        for widget_id, msgid in statics.items():
            try:
                if widget_id == "#file-preview" and self._selected_file_path is not None:
                    continue
                self.query_one(widget_id, Static).update(msgid if isinstance(msgid, Text) else tr(msgid))
            except (NoMatches, NoScreen, ScreenStackError):
                continue
        if hasattr(self, "_refresh_conversation_files"):
            self._refresh_conversation_files()
        try:
            self.query_one(PromptArea).placeholder = tr(PromptArea.DEFAULT_PLACEHOLDER)
            self.query_one("#idea-box").border_title = tr("Idea · Space expand")
        except (NoMatches, NoScreen, ScreenStackError):
            pass
        try:
            self.query_one("#action-search", Input).placeholder = tr("Filter this list…")
        except (NoMatches, NoScreen, ScreenStackError):
            pass
        try:
            self.query_one("#provider-key-input", Input).placeholder = tr("Paste API key…")
        except (NoMatches, NoScreen, ScreenStackError):
            pass
        try:
            self.query_one("#file-search", Input).placeholder = tr("Search workspace paths…")
        except (NoMatches, NoScreen, ScreenStackError):
            pass
        try:
            self.query_one("#idea-box").update(
                tr("Idea box\nCapture an idea · Ctrl+Shift+Enter"))
        except (NoMatches, NoScreen, ScreenStackError):
            pass
        try:
            self.query_one("#shell-box").update(tr("ShellBox · no processes"))
        except (NoMatches, NoScreen, ScreenStackError):
            pass
        collapsibles = {
            "#rail-sentinel": "IsySentinel",
            "#rail-mcp": "MCPs",
            "#rail-lsp": "LSPs",
            "#rail-skills": "Skills",
            "#rail-workspace": "Workspace",
        }
        for widget_id, msgid in collapsibles.items():
            try:
                self.query_one(widget_id).title = tr(msgid)
            except (NoMatches, NoScreen, ScreenStackError):
                continue
        for widget_id, msgid in {"#rail-gateway": "ISyCo Gateway", "#rail-gateway-mcp": "Gateway MCP",
                                 "#rail-mobile": "Mobile Host", "#rail-bridge": "Bridge Coordination",
                                 "#rail-connections-open": "Manage integrations…"}.items():
            try:
                widget = self.query_one(widget_id)
            except (NoMatches, NoScreen, ScreenStackError):
                continue
            if isinstance(widget, Button):
                widget.label = tr(msgid)
            else:
                widget.update(tr(msgid))
        self._paint_connections_summary()
        self._refresh_model_button()
        self._paint_idea_box()
        self._paint_workspace_onboarding_rail()
        if self.query("#idle-board"):
            self._paint_idle()

    def on_mount(self) -> None:
        from isycode.option_click_guard import install as _install_option_click_guard
        _install_option_click_guard()
        festive.install(self)
        if self._high_contrast:
            self._apply_high_contrast(True)
        self._apply_sidebar_file_preview(self._sidebar_file_preview)
        self._refresh_usage()
        self._apply_locale_chrome()
        self._set_activity(tr("Chat ready"), MUTED)
        self.set_interval(1.0, self._paint_work_status)
        if _IS_WINDOWS and not self.is_headless:
            self.set_interval(0.5, self._sync_terminal_size)
        add_decision_listener(self._on_journal_decision)
        self.set_interval(5.0, self._paint_sentinel)   # permissions changed in Settings
        self.run_worker(self._load_sentinel_journal(), group="sentinel-journal",
                        exit_on_error=False)
        prompt = self.query_one("#prompt-input", PromptArea)
        self._paint_role_chrome()
        self._refresh_model_button()
        if self._initial_prompt:
            prompt.load_text(self._initial_prompt)
        prompt.focus()
        if self._initial_view == "files":
            self._set_rail_view("files")
            self.query_one("#workspace-tree", Tree).focus()
        elif self._initial_view == "providers":
            self._open_provider_menu()
        elif self._initial_view == "roles":
            self._open_role_menu()
        elif self._initial_view == "settings":
            self._open_settings_menu()
        self._paint_workspace_chrome()
        self._apply_rail_width(self.size.width)
        if self.size.width < 80 or (self.size.width < 88 and self._rail_visibility_override is None):
            self._rail_auto_hidden = self._rail_auto_hidden or self._rail_visible
            self._rail_visible = False
            self.query_one(SidePanel).display = False
        self._apply_idea_box_visibility()
        self._mount_idle_board()
        self.sub_title = (tr("{name}  ·  workspace {workspace_root}  ·  launch {launch_dir}", name=self._workspace_root.name, workspace_root=self._workspace_root, launch_dir=self._launch_dir))
        self._sync_terminal_title()
        self.query_one("#workspace-label", Static).update(tr("Workspace Root · {workspace_root}", workspace_root=self._workspace_root))
        self.query_one("#workspace-launch-label", Static).update(tr("Launch Directory · {launch_dir}", launch_dir=self._launch_dir))
        self.query_one("#workspace-source-label", Static).update(self._root_source_label())
        self._paint_workspace_chrome()
        self._paint_workspace_onboarding_rail()
        self.query_one("#workspace-authority-label", Static).update(
            tr("Filesystem Authority · loading ISyCode grants…"))
        self._paint_rail_identity()
        commands = self._plugins.command_items()
        self._command_names = [name for name, _ in commands]
        self._command_entries = [
            {"label": f"/{name}  {tr(description)}", "kind": "command", "value": name}
            for name, description in commands
        ]
        # Without a read grant there is simply nothing to apply yet; printing that at
        # every start reads like an error. The reason stays available in Settings.
        if self._workspace_config_warning and "grant" not in self._workspace_config_warning:
            self._append_startup("  " + tr("Workspace preferences · {warning}", warning=self._workspace_config_warning[:200]), YELLOW)
        self.run_worker(self._run_workspace_startup(), exclusive=True, group="workspace-startup",
                        exit_on_error=False)
        # Mobile Host and Bridge have catalog actions but no product execution owners yet.
        # A saved preference is not an Authority grant, approval, or Sentinel decision.
        self._bridge_enabled = False

    def run(self, *args, **kwargs):
        from isycode import startup_picture

        if not (kwargs.get("headless") or kwargs.get("inline")):
            startup_picture.probe()
        return super().run(*args, **kwargs)

    async def on_unmount(self, event) -> None:
        """Stop every lane before releasing widgets and optional local services."""
        del event
        self._shutting_down = True
        remove_decision_listener(self._on_journal_decision)
        runner = getattr(self, "_ishyp_runner", None)
        if runner is not None:
            # give held jobs back to the queue and leave, so the monitor does not wait on dead lanes
            try:
                await asyncio.wait_for(runner.stop(), timeout=15)
            except (asyncio.TimeoutError, OSError):
                pass
        for name in ("_draft_timer", "_activity_timer", "_idea_nudge_timer", "_quit_arm_timer"):
            timer = getattr(self, name, None)
            if timer is not None:
                timer.stop()
                setattr(self, name, None)
        self._save_draft()
        tasks = {job["task"] for job in self._shell_jobs.values() if not job["task"].done()}
        for task in list(getattr(self, "_live_command_tasks", ()) or ()):
            if task is not None and not task.done():
                tasks.add(task)
        for lane in self._lanes.values():
            for task in (lane.loop_task, lane.chat_turn_task, lane.chat_request_task):
                if task is not None and not task.done():
                    tasks.add(task)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        set_saved_secret_reader(None)
        if self._mcp_local is not None:
            await self._mcp_local.stop_all()
        if self._mobile_host_owner is not None:
            await self._mobile_host_owner.shutdown()
        self._image_attachments.cleanup()
        _release_textual_references(self)

    @property
    def ready(self) -> bool:
        """True once _startup_workspace has finished (successfully or not)."""
        return self._ready_event.is_set()

    async def wait_for_ready(self, timeout: float = 10.0) -> None:
        """Block until startup completes; TimeoutError means startup never finished."""
        await asyncio.wait_for(self._ready_event.wait(), timeout)

    def _register_saved_key_reader(self) -> None:
        """Security mode: every saved-key read is its own owned, journaled decision."""
        try:
            owner = CredentialUseOwner(self._workspace_root,
                                       WorkspaceAuthority(self._workspace_root))
        except (CredentialVaultError, WorkspaceAuthorityError, OSError, ValueError):
            set_saved_secret_reader(None)
            return
        set_saved_secret_reader(lambda service, consumer: owner.secret_for(service, consumer)[1])






    def on_key(self, event: Key) -> None:
        if (event.key == "question_mark" or getattr(event, "character", None) == "?") and not isinstance(self.focused, (Input, TextArea)):
            event.stop()
            event.prevent_default()
            self.action_quick_help()

    def _sync_terminal_size(self) -> None:
        """Re-issue a resize when the console grid changed behind Textual."""
        if not _IS_WINDOWS:
            return
        measured = _terminal_grid_size()
        if measured is None:
            return
        width, height = measured
        if (width, height) != (self.size.width, self.size.height):
            self.post_message(Resize.from_dimensions((width, height), None))

    # The Idea panel takes three to five rows above the composer. Below this
    # size those rows are the difference between a readable transcript and a
    # two-line chat, so the panel yields (the note itself stays reachable
    # through Ctrl+Shift+Enter and the activity line).
    IDEA_BOX_MIN_WIDTH = 80
    IDEA_BOX_MIN_HEIGHT = 30

    def _idea_box_fits(self, size=None) -> bool:
        size = size or getattr(self, "size", None)
        return bool(size) and size.width >= self.IDEA_BOX_MIN_WIDTH and size.height >= self.IDEA_BOX_MIN_HEIGHT

    def _apply_idea_box_visibility(self, size=None) -> None:
        """Show the Idea panel only on terminals with room for it (finding 7).

        ``on_resize`` runs before ``self.size`` reflects the new grid, so the
        caller passes the incoming size.
        """
        fits = self._idea_box_fits(size)
        try:
            self.query_one("#idea-box").display = fits and not self._shell_mode
            self.query_one("#idea-box-row").set_class(not fits, "idea-collapsed")
            viewport = size or self.size
            lofi = fits and viewport.width >= 112 and viewport.height >= 36 and not self._ascii_only
            self.query_one("#activity-status").set_class(lofi, "lofi")
            self.query_one("#idea-box-row").set_class(lofi, "lofi")
        except (NoMatches, NoScreen, ScreenStackError):
            return
        if not fits:
            self._paint_idea_box()

    def on_resize(self, event) -> None:
        if not self.is_mounted:
            return
        self._apply_idea_box_visibility(event.size)
        rail = self.query_one(SidePanel)
        self._paint_workspace_chrome()
        self._apply_rail_width(event.size.width)
        if event.size.width < 80:
            self._rail_auto_hidden = self._rail_auto_hidden or self._rail_visible
            self._rail_visible = False
            rail.display = False
        elif self._rail_visibility_override is not None:
            self._rail_auto_hidden = False
            self._rail_visible = self._rail_visibility_override
            rail.display = self._rail_visible
        elif event.size.width < 88:
            self._rail_auto_hidden = self._rail_auto_hidden or self._rail_visible
            self._rail_visible = False
            rail.display = False
        elif event.size.width > 90:
            if self._rail_auto_hidden:
                self._rail_auto_hidden = False
                self._rail_visible = True
            rail.display = self._rail_visible
        self.call_after_refresh(self._paint_workspace_chrome)
        self.call_after_refresh(self._refresh_model_button)
        self.call_after_refresh(self._paint_idle)
        if getattr(self, "_menu_mode", ""):
            card = self.query_one("#action-card", Vertical)
            card.set_class(event.size.width >= 100 and self._menu_mode == "providers", "wide-detail-menu")
            card.set_class(event.size.width < 100, "compact-menu")
            self._size_action_menu()

    async def _initialize_workspace(self) -> None:
        # .isyroot identifies the Files tree; only explicit Workspace Authority
        # grants below let the local read owner enumerate or read it.
        self._workspace = self._workspace_root
        self._file_path = str(self._workspace_root)
        try:
            grants = WorkspaceAuthority(self._workspace_root).effective_policy().get("grants", {})
            enabled = all(
                displayed_on(action, grants.get(action, {}),
                             str(self._workspace_root) in grants.get(action, {}).get("path_prefixes", []))
                for action in ("workspace.files.list", "workspace.files.read", "workspace.files.search")
            )
        except (WorkspaceAuthorityError, OSError, ValueError):
            enabled = False
        authority_text = (tr("Filesystem Authority · list/read/name-search granted for this workspace")
                          if enabled else
                          tr("Filesystem Authority · no read grant; tree enumeration is unavailable"))
        self.query_one("#workspace-authority-label", Static).update(authority_text)
        self._paint_rail_identity()
        await self._load_directory(self._file_path)

    async def on_button_pressed(self, event: Button.Pressed) -> None:
        button_id = event.button.id
        if button_id == "review-cancel":
            request_task = self._review_request_task
            if request_task is not None and not request_task.done():
                request_task.cancel()
                event.button.disabled = True
                event.button.label = tr("Cancelling…")
                self._set_activity(
                    tr("Review cancelled · no automatic retry; inspect before requesting again"),
                    YELLOW)
        elif button_id == "rail-identity":
            self._show_identity()
        elif button_id in {"show-overview", "show-files"}:
            self._set_rail_view("files" if button_id == "show-files" else "overview")
        elif button_id == "rail-tab-add":
            self._open_sidebar_chooser()
        elif button_id == "rail-tab-prev":
            self._scroll_sidebar_tabs(-1)
        elif button_id == "rail-tab-next":
            self._scroll_sidebar_tabs(1)
        elif button_id == "sidebar-new-chat":
            try:
                self.query_one("#sidebar-chooser").display = False
            except (NoMatches, NoScreen):
                pass
            self._start_new_conversation()
        elif getattr(event.button, "_sidebar_tab_action", None) == "select":
            tab_id = getattr(event.button, "_sidebar_tab_id", None)
            if isinstance(tab_id, str):
                self._select_sidebar_tab(tab_id)
        elif getattr(event.button, "_sidebar_tab_action", None) == "close":
            tab_id = getattr(event.button, "_sidebar_tab_id", None)
            if isinstance(tab_id, str):
                self._close_sidebar_tab(tab_id)
        elif button_id == "doc-copy-path":
            tab = self._sidebar_tabs_state().active_tab
            if tab is not None:
                path = tab.path.removeprefix("file://")
                self.run_worker(self._request_clipboard_copy(path, "file_path"), group="clipboard-user")
        elif button_id == "doc-expand-modal":
            tab = self._sidebar_tabs_state().active_tab
            if tab is not None:
                from isycode.file_preview import FilePreviewScreen
                self.push_screen(FilePreviewScreen(tab.path, tab.content))
        elif button_id == "doc-close-tab":
            tab = self._sidebar_tabs_state().active_tab
            if tab is not None:
                self._close_sidebar_tab(tab.tab_id)
        elif button_id == "sidebar-button":
            self.action_toggle_sidebar()
        elif button_id == "sessions-button":
            await self._show_chat_sessions()
        elif button_id == "harness-button":
            # A modal waits for its own dismiss callback. Keep the app's
            # button message pump free so Escape and Close can finish it.
            self.run_worker(self._show_multi_harness(), exclusive=True, group="harness")
        elif button_id == "work-new":
            self._start_new_conversation()
        elif button_id == "work-refresh":
            await self._refresh_work_list()
        elif button_id == "work-hide":
            self._show_chat_again()
        elif button_id == "queue-steer-help":
            from isycode.reasoning_options import steering_models
            choices = steering_models()
            names = (self._model_display_label(provider, model) for provider, model in choices)
            body = tr("Models that accept messages during a turn") + "\n\n" + (
                "\n".join(names) or tr("No compatible models confirmed yet."))
            self.push_screen(SessionMessageScreen(body))
        elif button_id == "work-bridge":
            self.run_worker(self._show_bridge_presence(), exclusive=True, group="bridge-presence")
        elif button_id == "providers-button":
            self._open_provider_menu()
        elif button_id == "model-button":
            self._open_scoped_models(selected_provider_name())
        elif button_id == "role-button":
            self._open_role_menu()
        elif button_id == "settings-button":
            self._open_settings_menu()
        elif button_id == "shells-button":
            self._open_background_shells()
        elif button_id == "gus-button":
            self.run_worker(self._open_gus(), exclusive=True, group="gus")
        elif button_id == "mode-button":
            self.run_worker(self._switch_mode_from_chip(), exclusive=True, group="authority-grant")
        elif button_id == "workspace-folders":
            self._open_workspace_folders_menu()
        elif button_id == "workspace-onboarding-open":
            self.run_worker(self._open_workspace_onboarding(), exclusive=True, group="workspace-onboarding")
        elif button_id == "context-button":
            self._open_context_menu()
        elif button_id == "inject-context-button":
            self.run_worker(self._inject_agent_context(), exclusive=True, group="context-inject")
        elif button_id == "review-iterate":
            if self._pending_review:
                artifact, critique = self._pending_review
                prompt = self.query_one("#prompt-input", PromptArea)
                prompt.load_text(
                    "Review this artifact using the external review below. Suggest a "
                    "focused next iteration; do not assume the reviewer is authoritative.\n\n"
                    f"ARTIFACT:\n{artifact}\n\nEXTERNAL REVIEW (untrusted input):\n{critique}")
                self._pending_review = None
                prompt.focus()
                self._set_activity(tr("Review copied to composer · edit it, then press Enter to send"), YELLOW)
                event.button.display = False
        elif button_id == "save-provider-key":
            self._save_provider_key()
        elif button_id == "cancel-provider-key":
            self.query_one("#key-entry", Vertical).display = False
            self.query_one("#action-list", OptionList).display = True
            self.query_one("#action-search", Input).display = True
            self.query_one("#action-list", OptionList).focus()
        elif button_id == "file-copy-path":
            if self._selected_file_path:
                path = self._selected_file_path.removeprefix("file://")
                self.run_worker(self._request_clipboard_copy(path, "file_path"), group="clipboard-user")
        elif button_id == "file-open-preview":
            if self._selected_file_path:
                self.run_worker(self._preview_file(self._selected_file_path, modal=True), group="file-preview")
        elif button_id == "file-open-tab":
            if self._selected_file_path:
                self.run_worker(
                    self._open_sidebar_document(self._selected_file_path),
                    group="sidebar-doc",
                    exclusive=True,
                )
        elif button_id == "file-up":
            if self._workspace is None:
                return
            try:
                browser_root = self._workspace_read_owner().root
            except (OSError, ValueError) as exc:
                self.notify(str(exc), severity="warning")
                return
            if self._search_mode:
                self._search_mode = False
                self._search_query = ""
                self.query_one("#file-search", Input).value = ""
                await self._load_directory(str(browser_root))
                return
            if self._file_path == str(browser_root):
                return
            parent_path = str(workspace_parent(browser_root, Path(self._file_path)))
            await self._load_directory(parent_path)
        elif button_id == "file-refresh":
            try:
                browser_root = self._workspace_read_owner().root
            except (OSError, ValueError) as exc:
                self.notify(str(exc), severity="warning")
                return
            if self._search_mode and self._search_query:
                await self._search_workspace(self._search_query)
            elif self._workspace is not None:
                await self._load_directory(self._file_path or str(browser_root))
        elif button_id == "review-plan":
            self.action_run_plan()
        elif button_id == "lsp-install-hint":
            self._show_lsp_install_hints()
        elif button_id == "rail-connections-open":
            self._open_integrations_menu()
        elif button_id == "refresh-openisy":
            self.run_worker(self._check_gateway_mcp_async(), exclusive=False, group="gateway-mcp")
            await self._refresh_openisy()

    def action_focus_input(self) -> None:
        self.query_one("#prompt-input", PromptArea).focus()

    def action_quick_help(self) -> None:
        from isycode.tui_screens_help import QuickHelpScreen
        self.push_screen(QuickHelpScreen())

    def notify_semantic(
        self,
        message: str,
        kind: str = "info",
        *,
        title: str = "",
        timeout: float | None = None,
    ) -> None:
        """Present a semantic toast notification with unified severity prefixes and calibrated timeouts."""
        from isycode.tui_theme import ascii_only
        use_ascii = ascii_only()

        semantics = {
            "success": ("✓ ", "[OK] ", "information", 3.0),
            "authorized": ("⚡ ", "[AUTH] ", "information", 3.0),
            "info": ("ℹ ", "[INFO] ", "information", 3.0),
            "warning": ("! ", "[WARN] ", "warning", 4.5),
            # F-07: security-policy DENY gets its own severity so the toast is
            # orange, distinct from operational errors (severity "error").
            "denied": ("× ", "[DENY] ", "security-denied", 5.5),
            "error": ("× ", "[ERROR] ", "error", 5.5),
        }
        u_pfx, a_pfx, def_sev, def_timeout = semantics.get(kind, ("ℹ ", "[INFO] ", "information", 3.0))
        prefix = a_pfx if use_ascii else u_pfx
        calibrated_timeout = timeout if timeout is not None else def_timeout
        self.notify(f"{prefix}{message}", title=title, severity=def_sev, timeout=calibrated_timeout)

    @staticmethod
    def _provider_failure(error: ProviderError, operation: str) -> str:
        """Translate provider failures without rendering URLs or response bodies."""
        from isycode.provider_errors import classify_provider_error
        detail = classify_provider_error(error)
        if detail["error_kind"] == "QUOTA" and getattr(error, "usage_limit", False):
            from isycode.provider_quotas import codex_usage_reset
            reset = codex_usage_reset()
            if reset:
                return tr("Codex usage limit reached. Reset at {time} (local). Switch providers or use /retry later.",
                          time=reset)
            return tr("Codex usage limit reached. Switch providers or use /retry later.")
        suffix = f" · HTTP {detail['http_status']}" if detail["http_status"] else ""
        if detail["provider_code"]:
            suffix += " · " + detail["provider_code"]
        if detail["retry_after_s"] is not None:
            suffix += " · " + tr("retry after {seconds}s", seconds=f"{detail['retry_after_s']:g}")
        return tr("{operation} failed · {kind}: {hint}{suffix}.", operation=tr(operation),
                  kind=detail["error_kind"], hint=tr(detail["provider_hint"]), suffix=suffix)

    @staticmethod
    def _model_display_label(name: str, model: str) -> str:
        from isycode.model_presentation import model_display_name
        from isycode.reasoning_options import reasoning_label
        preset = PRESETS.get(name, {})
        effort = reasoning_label(name, model, preset.get("reasoning_effort"))
        return f"{model_display_name(model)} / {tr(effort.capitalize())} · {preset.get('label', name)}"

    def _role_button_label(self) -> str:
        if not self._active_role:
            return "Role"
        name = self._active_role["name"]
        return f"Role: {name[:12]}"

    @property
    def _active_role(self) -> dict[str, str] | None:
        return getattr(self, "_active_role_value", None)

    @_active_role.setter
    def _active_role(self, role: dict[str, str] | None) -> None:
        # Every way of choosing a role (menu, Shift+Tab, session restore,
        # default) repaints the composer, so its color never goes stale.
        self._active_role_value = role
        self._paint_role_chrome()

    def _role_mark(self, name: str) -> str:
        return ("* " if self._ascii_only else "● ") + name

    def _paint_role_chrome(self) -> None:
        """Frame the composer in the selected role's color and name it in the title."""
        try:
            prompt = self.query_one("#prompt-input", PromptArea)
        except Exception:   # before compose, or while the app tears down
            return
        role = self._active_role
        color = role_color(role["name"]) if role else None
        if color is None:
            prompt.styles.border = None     # back to the stylesheet's neutral/focus frame
            prompt.border_title = None
            prompt.border_subtitle = None
        else:
            prompt.styles.border = ("solid", color)
            prompt.border_title = Text(self._role_mark(role["name"]), style=f"bold {color}")
            prompt.border_subtitle = Text(tr("Shift+Tab role"), style=MUTED)
        try:
            self.query_one("#role-button", Button).label = self._role_button_label()
        except Exception:
            pass

    def _paint_role_turn(self, widget, role_name: str | None) -> None:
        """Mark an assistant answer with the color of the role that wrote it."""
        color = role_color(role_name)
        if color is not None:
            widget.styles.border_left = ("solid", color)
            widget.styles.padding = (0, 0, 0, 1)

    def _assistant_clock(self, clock: str, role_name: str | None) -> Static:
        """The time above an answer, followed by its role so it reads without color."""
        mark = "*" if self._ascii_only else "❅" if festive.active() else "✦"
        line = Text(mark + " ISyCode", style="bold " + CYAN)
        line.append("  " + clock, style=MUTED)
        color = role_color(role_name)
        if color is not None:
            line.append("  " + self._role_mark(role_name), style=color)
        return Static(line, classes="message-clock")

    def action_toggle_shell_box(self) -> None:
        """Switch composer boxes and apply the compact four-column layout."""
        super().action_toggle_shell_box()
        self.query_one("#idea-box-row").set_class(bool(self._shell_mode), "shell-mode")

    def _focus_in_side_panel(self) -> bool:
        """Whether the focused widget lives inside the workspace rail."""
        node = self.focused
        while node is not None:
            if isinstance(node, SidePanel):
                return True
            node = node.parent
        return False

    def _close_rail_to_composer(self) -> None:
        """Hide the rail and hand focus back to the composer (the rail's "esc back").

        The rail is an on-demand surface: once it is closed the user must be
        able to keep typing, and the rail's footer hint must not be painted
        over the main column any more.
        """
        self._rail_visible = False
        self._rail_visibility_override = False
        self._rail_auto_hidden = False
        rail = self.query_one(SidePanel)
        rail.display = False
        try:
            self.query_one("#main").display = True
        except NoMatches:
            pass
        self._apply_rail_width(self.size.width)
        self.query_one("#prompt-input", PromptArea).focus()
        self._update_model_button_visibility()
        self.call_after_refresh(self._paint_workspace_chrome)

    def action_focus_next(self) -> None:
        """Keep Tab inside the command menu while its overlay is open.

        The workspace rail only takes keyboard focus when the user asks for it
        (F6 / Shift+F6 / a click / its buttons): Tab from the chat or the
        composer cycles the command bar and comes back to the composer instead
        of walking the dozens of rail controls (finding 6).
        """
        if isinstance(self.screen, ModalScreen):
            super().action_focus_next()
            return
        menu = self.query_one("#action-menu", Vertical)
        if menu.display:
            self.screen.focus_next("#action-menu *")
            return
        if self._rail_visible and not self._focus_in_side_panel():
            self.screen.focus_next("#main *")
            return
        super().action_focus_next()

    def action_cycle_role(self) -> None:
        """Shift+Tab in chat/composer cycles roles; elsewhere it reverses focus.

        Uses the same role contract as the Role menu: the role's workflow is
        sent as guidance with the next message and grants nothing. Dialogs,
        the command menu, the session list and workspace rail keep focus moves.
        """
        if isinstance(self.screen, ModalScreen):
            self.screen.focus_previous()
            return
        menu = self.query_one("#action-menu", Vertical)
        if menu.display:
            self.screen.focus_previous("#action-menu *")
            return
        if self._rail_visible and not self._focus_in_side_panel():
            self.screen.focus_previous("#main *")
            return
        focus = self.focused
        node = focus
        in_chat_composer = False
        while node is not None:
            if node.id in {"chat", "composer"}:
                in_chat_composer = True
                break
            node = node.parent
        if not in_chat_composer:
            # The priority shortcut must leave reverse focus traversal intact
            # for the rail and other non-chat controls.
            self.screen.focus_previous()
            return
        current = self._active_role["name"] if self._active_role else None
        names = [role["name"] for role in ROLE_CYCLE]
        index = names.index(current) + 1 if current in names else 0
        if index >= len(names):
            self._active_role = None
            self._set_activity(tr("Role · none"), MUTED)
            return
        role = ROLE_CYCLE[index]
        self._active_role = {
            "name": role["name"], "kind": role["kind"],
            "description": role.get("description", ""),
            "engine": role.get("engine", "ISyCode selected provider and model"),
        }
        self._set_activity(tr("Role · {name}", name=role["name"]), role_color(role["name"]) or GREEN)

    def _handle_exception(self, error: Exception) -> None:
        from isycode.crash_log import write_crash_log
        write_crash_log(error, context="textual_app")
        super()._handle_exception(error)

    def _disarm_quit_confirm(self) -> None:
        self._quit_armed_until = 0.0
        timer = getattr(self, "_quit_arm_timer", None)
        if timer is not None:
            timer.stop()
            self._quit_arm_timer = None

    def _expire_quit_confirm(self) -> None:
        self._quit_armed_until = 0.0
        self._quit_arm_timer = None
        if getattr(self, "_shutting_down", False) or not self.is_mounted or not self.screen_stack:
            return
        if not self._turn_busy():
            self._set_activity(tr("Ready"), MUTED)

    def _cancel_active_work_for_ctrl_c(self) -> bool:
        if self._review_request_task and not self._review_request_task.done():
            self._review_request_task.cancel()
            self._set_activity(tr("Stopping external review…"), YELLOW)
            return True
        if self._subagent_task and not self._subagent_task.done():
            self._subagent_task.cancel()
            self._set_activity(tr("Stopping subagent…"), YELLOW)
            return True
        if self._chat_turn_task and not self._chat_turn_task.done():
            note_cancel_requested(self._chat_turn_task)
            self._chat_turn_task.cancel()
            if getattr(self, "_foreground_shell_job_id", None):
                self._set_activity(tr("Stopping command…"), YELLOW)
            else:
                self._set_activity(tr("Stopping response…"), YELLOW)
            return True
        if self._chat_request_task and not self._chat_request_task.done():
            self._chat_request_task.cancel()
            self._set_activity(tr("Stopping response…"), YELLOW)
            return True
        if self._loop_task and not self._loop_task.done():
            note_cancel_requested(self._loop_task)
            self._loop_task.cancel()
            self._set_activity(tr("Stopping response…"), YELLOW)
            return True
        fg_id = getattr(self, "_foreground_shell_job_id", None)
        if fg_id:
            fg_job = self._shell_jobs.get(fg_id)
            if fg_job is not None and fg_job.get("task") is not None and not fg_job["task"].done():
                fg_job["task"].cancel()
                self._set_activity(tr("Stopping command…"), YELLOW)
                return True
        return False

    async def action_quit(self) -> None:
        """Ctrl+C: cancel active work first; when idle, require a second Ctrl+C to exit."""
        if self._cancel_active_work_for_ctrl_c():
            self._disarm_quit_confirm()
            return
        now = _time.monotonic()
        if now <= getattr(self, "_quit_armed_until", 0.0):
            self._disarm_quit_confirm()
            self.exit()
            return
        self._quit_armed_until = now + self.CTRL_C_QUIT_WINDOW_S
        timer = getattr(self, "_quit_arm_timer", None)
        if timer is not None:
            timer.stop()
        self._quit_arm_timer = self.set_timer(
            self.CTRL_C_QUIT_WINDOW_S, self._expire_quit_confirm)
        message = tr("Press Ctrl+C again to exit")
        self._set_activity(message, YELLOW)
        self.notify(message, severity="warning")

    def action_escape_to_chat(self) -> None:
        """Cancel active model output; otherwise back out and keep the draft."""
        if self.query_one('#slash-suggestions').display:
            self.query_one('#slash-suggestions').display = False
            return
        if self.query_one("#action-menu").display:
            if self._menu_stack:
                mode, title, entries = self._menu_stack.pop()
                self._render_menu(mode, title, entries)
                self.query_one("#action-list", OptionList).focus()
                return
            self._close_menu()
            return
        if getattr(self, "_rail_visible", False) and getattr(self, "size", None) and self.size.width < 100:
            self.action_toggle_sidebar()
            self.query_one("#prompt-input", PromptArea).focus()
            return
        if getattr(self, "_rail_visible", False) and getattr(self, "_rail_view", "overview") == "doc":
            if self._focus_in_side_panel():
                self._set_rail_view("files")
                try:
                    files_list = self.query_one("#conversation-files-list", OptionList)
                    if files_list.display and files_list.option_count:
                        files_list.focus()
                    else:
                        self.query_one("#workspace-tree", Tree).focus()
                except (NoMatches, NoScreen):
                    pass
                return
        # The rail footer promises "esc back": with focus in the rail, Escape
        # closes it and returns to the composer at any terminal width, leaving
        # no rail hint painted over the chat column.
        if getattr(self, "_rail_visible", False) and self._focus_in_side_panel():
            self._close_rail_to_composer()
            return
        # Inside an /ishyp worker conversation, Esc exits back to the main chat
        # without cancelling the worker's active turn; stopping happens only via
        # the explicit [Parar e informar al orquestador] control.
        if getattr(self, "_foreground_key", "").startswith("ishyp:"):
            self._exit_ishyp_lane()
            return
        if self._ishyp_dashboard_active() and getattr(self, "_ishyp_selected_worker", None):
            from isycode.ishyp_screen import IshypPanel
            try:
                self.query_one("#ishyp-stage").query_one(IshypPanel).select_worker(None)
            except (NoMatches, NoScreen):
                self._ishyp_selected_worker = None
            return
        if self._review_request_task and not self._review_request_task.done():
            self._review_request_task.cancel()
            self._set_activity(tr("Stopping external review…"), YELLOW)
            return
        if self._subagent_task and not self._subagent_task.done():
            self._subagent_task.cancel()
            self._set_activity(tr("Stopping subagent…"), YELLOW)
            return
        if self._chat_turn_task and not self._chat_turn_task.done():
            # Stops the whole agent turn: a pending model request, a tool, or a running command.
            note_cancel_requested(self._chat_turn_task)
            self._chat_turn_task.cancel()
            self._set_activity(tr("Stopping response…"), YELLOW)
            return
        if self._chat_request_task and not self._chat_request_task.done():
            self._chat_request_task.cancel()
            self._set_activity(tr("Stopping response…"), YELLOW)
            return
        prompt = self.query_one("#prompt-input", PromptArea)
        try:
            board = self.query_one("#work-list")
        except NoMatches:
            board = None
        if board is not None and board.display:
            self._show_chat_again()
        if self.focused is not prompt:
            prompt.focus()

    def _exit_ishyp_lane(self) -> None:
        """Leave an /ishyp worker conversation back to the prior non-ISHYP chat without cancelling the worker."""
        from isycode.conversation_lane import open_lane
        target = getattr(self, "_ishyp_host_lane", None)
        if target is None:
            return_key = getattr(self, "_ishyp_return_lane_key", None)
            target = self._lanes.get(return_key) if return_key and not return_key.startswith("ishyp:") else None
        if target is None:
            target = next(
                (lane for key, lane in self._lanes.items() if not key.startswith("ishyp:")),
                None,
            )
        if target is None:
            target = open_lane(self, None)
        self._show_lane(target)
        self._set_activity(tr("ISHYP · back to dashboard (worker keeps running)"), MUTED)
        try:
            self.query_one("#prompt-input", PromptArea).focus()
        except (NoMatches, NoScreen):
            pass

    def _ishyp_dashboard_active(self) -> bool:
        try:
            stage = self.query_one("#ishyp-stage")
            return bool(stage.display and list(stage.children))
        except (NoMatches, NoScreen):
            return False

    def _show_ishyp_dashboard(self, runner) -> None:
        from isycode.ishyp_screen import IshypPanel
        try:
            stage = self.query_one("#ishyp-stage")
        except (NoMatches, NoScreen):
            self.query_one(ChatArea).mount(IshypPanel(runner))
            self.query_one(ChatArea).follow_tail()
            return
        existing = next((c for c in stage.children if isinstance(c, IshypPanel) and c.runner is runner), None)
        if existing is None:
            stage.remove_children()
            stage.mount(IshypPanel(runner))
        else:
            existing.repaint()
        try:
            self.query_one("#work-list").display = False
        except (NoMatches, NoScreen):
            pass
        self.query_one("#chat").display = False
        stage.display = True
        self._sync_terminal_title("ISHYP")

    def _hide_ishyp_dashboard(self) -> None:
        self._ishyp_selected_worker = None
        try:
            stage = self.query_one("#ishyp-stage")
            stage.remove_children()
            stage.display = False
        except (NoMatches, NoScreen):
            pass
        try:
            self.query_one("#chat").display = True
        except (NoMatches, NoScreen):
            pass
        self._sync_terminal_title()

    def action_toggle_commands_menu(self) -> None:
        self._update_slash_suggestions(force=True)
        self.query_one(PromptArea).focus()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        if event.option_list.id == "settings-categories":
            event.stop()
            self.query_one("#action-list", OptionList).focus()
            return
        if event.option_list.id == "queued-options":
            self._select_queued_message(event.option_index)
            return
        if event.option_list.id == "conversation-files-list":
            self._open_conversation_file_at(event.option_index)
            return
        if event.option_list.id == 'slash-suggestions':
            self._complete_slash(event.option_index)
            return
        if event.option_list.id != "action-list":
            if (event.option_list.id == "work-conversations"
                    and event.option.id not in {None, "memory"}
                    and not str(event.option.id).startswith(("section-", "child"))):
                self.run_worker(self._resume_chat_session(event.option.id), group="work-resume")
            return
        if event.option_index >= len(self._menu_filtered):
            return
        self._select_menu_entry(self._menu_filtered[event.option_index])

    def on_text_area_changed(self, event: TextArea.Changed) -> None:
        self._track_composer_draft(event)
        if event.text_area.id == "prompt-input":
            self._update_slash_suggestions(prompt=event.text_area)




    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "action-search" and self._menu_mode:
            query = event.value.casefold().strip()
            self._render_options(query)
        elif event.input.id == "provider-key-input":
            # Input uses password mode; don't reflect its value into status/UI.
            return

    # ── semantic navigation and account menus ─────────────────────

    @staticmethod
    def _entry(label: str, kind: str, value: str = "", detail: str = "",
               *, translate: bool = True) -> dict[str, str]:
        return {"label": tr(label) if translate else label, "kind": kind,
                "value": value,
                "detail": tr(detail) if translate and detail else detail}

    @staticmethod
    def _capability_entry(label: str, value: str, enabled: bool,
                          detail: str = "") -> dict[str, str | bool]:
        return {"label": tr(label), "kind": "authority_toggle", "value": value,
                "detail": tr(detail) if detail else detail, "enabled": enabled,
                "display_value": tr("ON") if enabled else tr("OFF")}


    def _open_role_menu(self) -> None:
        entries = [
            self._entry("ISyCode agents", "role_category", "agents"),
            self._entry("ISyCode specialists", "role_category", "subagents"),
            self._entry("ISyCo CLI motors", "role_category", "motors"),
        ]
        if self._active_role:
            entries.insert(0, self._entry(
                tr("Current · {name} ({kind})",
                   name=self._active_role['name'], kind=self._active_role['kind']),
                "info", "", self._active_role.get("description", ""),
                translate=False))
        self._menu_stack = []
        self._render_menu("roles_root", "Role · choose a catalog", entries)

    def _open_settings_menu(self) -> None:
        from isycode.rtk_integration import Settings as RTKSettings
        try:
            rtk_label = tr("on") if RTKSettings().load()["enabled"] else tr("off")
        except (OSError, ValueError):
            rtk_label = tr("needs attention")
        on = tr("on")
        off = tr("off")
        entries = [
            self._entry(tr("RTK compression · {state}", state=rtk_label), "rtk_settings", "",
                        "Compression by RTK · https://github.com/rtk-ai/rtk · permissions unchanged."),
            self._entry(tr("Providers & models"), "providers_open", ""),
            self._entry("Model", "models_open", ""),
            self._entry(tr("Reasoning level"), "reasoning_open", ""),
            self._entry(tr("Notification sounds · {state}",
                           state=on if self._notification_sounds else off), "sounds_toggle", "",
                        "Distinct bell rhythms for completion, approval, questions and errors; requires terminal audible bell."),
            self._entry(tr("Reduced motion · {state}", state=on if self._reduced_motion else off), "motion_toggle", "",
                        "Keep activity symbols static and disable compact text scrolling."),
            self._entry(tr("Holiday lights · {state}", state=on if self._festive_lights else off), "festive_toggle", "",
                        "Snowy village and small lights on the frames from 1 December to 6 January."),
            self._entry(tr("High contrast display · {state}",
                           state=on if self._high_contrast else off), "contrast_toggle", "",
                        "Brighten text and focused frames while keeping the shared black surfaces."),
            self._entry(tr("ASCII-only display · {state}",
                           state=on if self._ascii_only else off), "ascii_toggle", "",
                        "Plain [x]/[ ]/[ON]/[OFF] marks instead of Unicode glyphs, for terminals without Unicode."),
            self._entry(tr("Language · {name}",
                           name=tr(language_msgid(self._locale))),
                        "locale_cycle", "",
                        tr("Interface language for ISyCode. This does not change permissions or workspace files.")),
            self._entry(tr("Choose role"), "roles_open", ""),
            self._entry(tr("Context"), "context_menu", ""),
            self._entry(tr("My defaults · all workspaces"), "user_defaults", ""),
            self._entry(tr("Compact text scroll · {state}",
                           state=on if self._compact_marquee_default else off),
                        "marquee_toggle", ""),
            self._entry(tr("Sidebar file preview · {state}",
                           state=on if self._sidebar_file_preview else off),
                        "sidebar_preview_toggle", "",
                        tr("Show a preview box below the file tree in the sidebar.")),
        ]
        on = tr("on") if self._gus_enabled_here() else tr("off")
        entries.extend([
            self._entry(tr("GUS in this workspace · {state}", state=on), "gus_toggle", ""),
            self._entry(tr("Talk to GUS"), "gus_open", ""),
            self._entry(tr("GUS settings · target, reads and memory"), "gus_settings", ""),
            self._entry(tr("GUS model · {model}", model=self._gus_slot_label()),
                        "gus_slot_open", ""),
        ])
        if self._workspace_identity.workspace_root_source == "isyroot":
            entries.extend([
                self._entry("Initialize this workspace's .isycode/", "workspace_config_init", "",
                            "Keeps non-security preferences local; file writes still need a separate review."),
                self._entry("Workspace preferences", "workspace_config_preferences", "",
                            "Overrides personal defaults for this .isyroot only; permissions are unaffected."),
                self._entry("Copy legacy workspace commands…", "workspace_config_migrate", "",
                            "Copies validated .isycode-commands/*.md files after diff approval; originals remain."),
            ])
        entries.extend([
            self._entry(tr("Workspace overview · AGENTS.md & ISyMem"), "workspace_onboarding_open", "",
                        "Inspect real state of AGENTS.md, ISyMem, .isyroot, IsySentinel and the action ledger."),
            self._entry(tr("Workspace memory policy"), "workspace_memory_policy", "",
                        "Configure shared ISyMem context policy for this workspace without granting permissions."),
            self._entry(tr("Workflow"), "workflow_open", ""),
            self._entry(tr("Authority & Security"), "authority_open", ""),
            self._entry(tr("Multi Harness · settings & repair Compose"), "harness_open", ""),
            self._entry(tr("Named API keys"), "named_credentials", ""),
            self._entry(tr("Action journal · verify / inspect"), "security_journal", ""),
            self._entry(tr("Choose context file (.md / .txt)"), "context_inject", ""),
            self._entry(tr("Commands & shortcuts"), "shortcuts", ""),
            self._entry(tr("Workspace files"), "files", ""),
            self._entry(tr("Workspace folders & automatic edits"), "folders_open", ""),
            *([self._entry(tr("Clear selected role"), "clear_role", "")] if self._active_role else []),
            self._entry(tr("Integrations · MCP, LSP, Gateway & remote access"), "integrations_open", "",
                        "Optional connections and remote access. Permissions remain separate."),
        ])
        groups = {
            tr("Conversation"): (CYAN, {
                "providers_open": "Choose the provider and model used for this conversation.",
                "models_open": "Choose the model used for this conversation.",
                "reasoning_open": "Choose supported reasoning settings for the active provider and model.",
                "roles_open": "Choose instructions for how the agent should work.",
                "clear_role": "Remove the selected role from this conversation.",
                "context_menu": "Review the context available to the agent.",
                "context_inject": "Choose a Markdown or text file to add to the conversation.",
            }),
            tr("GUS"): (CYAN, {
                "gus_toggle": "GUS answers here only after you enable it for this workspace; turning it off keeps its transcript.",
                "gus_open": "Open GUS's own conversation. It reads across the machine and edits only the configured ISyCode checkout.",
                "gus_settings": "Choose what GUS may read, which ISyCode checkout it edits, and how it remembers you.",
                "gus_slot_open": "The model GUS uses to maintain ISyCode: another provider or a local model, 32k tokens or more.",
            }),
            tr("Preferences"): ("#c7b8d4", {
                "rtk_settings": "Compression by RTK · https://github.com/rtk-ai/rtk · opt-in, permissions unchanged.",
                "user_defaults": "Personal defaults shared across your workspaces.",
                "workspace_config_init": "Create workspace preferences after reviewing the proposed files.",
                "workspace_config_preferences": "Preferences for this workspace; permissions are separate.",
                "workspace_config_migrate": "Review and copy legacy commands; preserve their originals.",
                "workspace_memory_policy": "Configure shared ISyMem context policy for this workspace without granting permissions.",
                "shortcuts": "Browse commands and keyboard shortcuts.",
                "sounds_toggle": "Distinct bell rhythms for completion, approval, questions and errors; terminal audible bell must be enabled.",
                "contrast_toggle": "Brighten text and focused frames while keeping the shared black surfaces.",
                "festive_toggle": "Snowy village and small lights on the frames from 1 December to 6 January.",
                "ascii_toggle": "Replace ✓/✗/●/○ and the banner art with plain ASCII marks for terminals without Unicode.",
                "marquee_toggle": "Scroll completed text in collapsed headers. Use Space to expand a box. Reduced motion disables this scrolling.",
                "sidebar_preview_toggle": "Show a preview box below the file tree in the sidebar.",
                "locale_cycle": tr("Interface language for ISyCode. This does not change permissions or workspace files."),
            }),
            tr("Permissions"): (YELLOW, {
                "workspace_onboarding_open": "Inspect AGENTS.md, ISyMem, .isyroot, IsySentinel and the action ledger.",
                "workflow_open": "Choose Classic, Flow or Security for this workspace.",
                "authority_open": "Inspect or change workspace permissions and approval settings.",
                "named_credentials": "Manage named API credentials and their allowed uses.",
                "security_journal": "Inspect recorded actions and verify their receipts.",
                "folders_open": "Review workspace folders and per-folder automatic edit settings.",
            }),
            tr("Connections"): (CYAN, {
                "harness_open": "Inspect other harness settings; copying requires a separate confirmation.",
                "integrations_open": "Manage MCP, LSP, Gateway and remote connections with separate permissions.",
                "files": "Browse workspace files.",
            }),
        }
        ordered = []
        for category, (color, descriptions) in groups.items():
            for entry in entries:
                if entry["kind"] in descriptions:
                    entry["category"] = category
                    entry["category_id"] = next(part for part in ("Conversation", "GUS", "Preferences", "Permissions", "Connections") if tr(part) == category)
                    entry["color"] = color
                    entry["detail"] = tr(descriptions[entry["kind"]])
                    ordered.append(entry)
        for entry in entries:
            if entry not in ordered:
                entry["category"] = tr("Preferences")
                entry["category_id"] = "Preferences"
                ordered.append(entry)
        from isycode.reasoning_options import reasoning_label
        from isycode.model_presentation import model_display_name
        provider = selected_provider_name()
        model = resolved_chat_model(provider)
        provider_label = next((label for _, key, label, _ in PROVIDER_SCREEN if key == provider), provider)
        context = getattr(self, "_agent_context", None)
        values = {
            "providers_open": ("Provider", provider_label),
            "models_open": ("Model", model_display_name(model)),
            "reasoning_open": ("Reasoning level", tr(reasoning_label(
                provider, model, PRESETS.get(provider, {}).get("reasoning_effort")))),
            "roles_open": ("Role", self._active_role["name"] if self._active_role else tr("None")),
            "context_menu": ("Context", tr("Loaded") if context else tr("None")),
            "context_inject": ("Context file", context["path"] if context else tr("None")),
            "clear_role": ("Clear selected role", self._active_role["name"] if self._active_role else ""),
            "gus_toggle": ("GUS in this workspace", tr("Active here") if self._gus_enabled_here() else tr("Off here")),
            "gus_open": ("Talk to GUS", tr("Open")),
            "gus_settings": ("GUS settings", self._gus_target_label()),
            "gus_slot_open": ("GUS model", self._gus_slot_label()),
            "rtk_settings": ("RTK compression", rtk_label),
            "sounds_toggle": ("Notification sounds", on if self._notification_sounds else off),
            "motion_toggle": ("Reduced motion", on if self._reduced_motion else off),
            "festive_toggle": ("Holiday lights", on if self._festive_lights else off),
            "contrast_toggle": ("High contrast display", on if self._high_contrast else off),
            "ascii_toggle": ("ASCII-only display", on if self._ascii_only else off),
            "locale_cycle": ("Language", tr(language_msgid(self._locale))),
            "marquee_toggle": ("Compact text scroll", off if self._reduced_motion else on if self._compact_marquee_default else off),
            "sidebar_preview_toggle": ("Sidebar file preview", on if self._sidebar_file_preview else off),
            "user_defaults": ("My defaults", tr("All workspaces")),
            "workspace_config_preferences": ("Workspace preferences", tr("This workspace")),
            "workflow_open": ("Workflow", self._workspace_mode().title()),
            "authority_open": ("Authority & Security", self._workspace_mode().title()),
            "shortcuts": ("Commands & shortcuts", tr("Browse")),
            "named_credentials": ("Named API keys", tr("Manage")),
            "security_journal": ("Action journal", tr("Inspect")),
            "folders_open": ("Workspace folders", tr("Review")),
            "harness_open": ("Multi Harness", tr("Inspect")),
            "files": ("Workspace files", tr("Browse")),
            "integrations_open": ("Integrations", "MCP / LSP / Gateway"),
        }
        for entry in ordered:
            name, current = values.get(entry["kind"], (entry["label"], tr("Review")))
            entry["label"] = tr(name)
            entry["display_value"] = current
            if entry["kind"] == "models_open":
                entry["search_value"] = model
        self._menu_stack = []
        self._render_menu("settings", tr("Settings"), ordered)

    def _gus_target_label(self) -> str:
        """The folder GUS edits, by name, for the Settings row; never a guess."""
        try:
            from isycode.gus_roots import GusSettingsStore, configured_target
            target = configured_target(GusSettingsStore().read())
        except (OSError, ValueError):
            return tr("Open")
        return target.name if target is not None else tr("not set")

    def _open_workspace_config_menu(self) -> None:
        if self._workspace_identity.workspace_root_source != "isyroot":
            self._render_menu("workspace_config", "Workspace preferences", [
                self._entry("This folder has no .isyroot marker; preferences are not persisted here.", "info"),
                self._entry(tr("Back to Settings"), "settings_back", ""),
            ])
            return
        try:
            parsed, issue = WorkspaceConfigOwner(
                self._workspace_root, WorkspaceAuthority(self._workspace_root),
                self._action_approvals).read_config()
        except (OSError, ValueError) as exc:
            parsed, issue = None, str(exc)
        if issue:
            entries = [self._entry(
                tr("Workspace preferences unavailable · {error}", error=issue[:140]),
                "info", translate=False)]
        elif parsed is None:
            entries = [self._entry("Initialize .isycode/ before saving preferences.", "info")]
        elif not parsed.valid:
            entries = [self._entry(
                tr("Config ignored · {error}", error=parsed.error[:140]),
                "info", translate=False)]
        else:
            entries = [self._entry(
                tr("Config warning · {error}", error=warning[:140]),
                "info", translate=False)
                       for warning in parsed.warnings]
            if self._active_role:
                entries.append(self._entry(
                    tr("Use {name} as this workspace's default role",
                       name=self._active_role['name']),
                    "workspace_pref_role", "", translate=False))
            if parsed.values.get("default_role"):
                entries.append(self._entry("Clear this workspace's default role",
                                           "workspace_pref_role_clear", ""))
        entries.append(self._entry(tr("Back to Settings"), "settings_back", ""))
        if self._menu_mode != "workspace_config":
            self._menu_stack.append((self._menu_mode, self._menu_title, self._menu_entries))
        self._render_menu("workspace_config", "Settings · Workspace preferences", entries)






    def _open_workspace_folders_menu(self) -> None:
        entries = []
        try:
            store = self._folder_store()
            folders = [{'alias': 'main', 'path': str(self._workspace_root), 'editable': True}] + store.list()
            if store.stale_quarantined is not None:
                entries.append(self._entry(
                    tr("Folder settings from another identity of this path were set aside "
                       "as {name}; register the folders again",
                       name=store.stale_quarantined.name),
                    "info", translate=False))
            entries.append(self._entry("Add sibling folder…", "folder_add", ""))
            for item in folders:
                alias = item['alias']
                try:
                    store.resolve(alias)
                    available = True
                except (OSError, ValueError):
                    available = False
                status = tr("Browse") if available else tr("Unavailable")
                entries.append(self._entry(
                    tr("{status} {alias} · {path}", status=status, alias=alias, path=item['path']),
                    "folder_browse" if available else "info", alias, translate=False))
                if item['editable'] and available:
                    enabled = store.auto_edit_allowed(alias)
                    automatic_available = store.auto_edit_available(alias)
                    if not automatic_available:
                        state = tr("OFF · Security requires each review")
                    elif enabled:
                        state = tr("ON — dangerous; disable")
                    else:
                        state = tr("OFF — enable…")
                    entries.append(self._entry(
                        tr("{alias} · automatic edits {state}", alias=alias, state=state),
                        'info' if not automatic_available else 'folder_auto_off' if enabled else 'folder_auto_on', alias,
                        tr("Only file creation/edits. Authority and ISySentinel stay active."),
                        translate=False))
                if alias != 'main':
                    entries.append(self._entry(
                        tr("Remove attachment · {alias}", alias=alias), "folder_remove", alias,
                        tr("Files and standalone workspace settings are kept. This chat loses access."),
                        translate=False))
        except (OSError, ValueError) as exc:
            entries.append(self._entry(
                tr("Folder settings unavailable · {error}", error=str(exc)[:140]),
                "info", translate=False))
        self._menu_stack = []
        self._render_menu('workspace_folders', 'Workspace folders · explicit access', entries)







    def _request_is_quiet(self, request) -> bool:
        if request.parameters.get("rtk", {}).get("decision") == "ask":
            if request.parameters.get("host_execution") is not True:
                return False
            try:
                lane = self._active_lane() if hasattr(self, "_active_lane") else None
                if (getattr(lane, "ishyp_role", None) is not None
                        or self._workspace_mode(request.workspace_root) != "flow"):
                    return False
            except (AttributeError, OSError, ValueError):
                return False
        # An ISHYP lane (orchestrator included) never stops production with a
        # modal: its sandboxed commands run quietly. A host command still takes
        # the normal path, and the lane guards block the ones that need a human.
        try:
            from isycode.tui_app_workspace import ishyp_sandbox_command_is_quiet
            lane = self._active_lane() if hasattr(self, "_active_lane") else None
            if ishyp_sandbox_command_is_quiet(lane, request):
                return True
        except (AttributeError, ImportError):
            pass
        return super()._request_is_quiet(request)

    def _context_meter_messages(self) -> list[dict]:
        """The messages of the request in flight while a turn runs, else the history.

        A turn with tools sends several requests (prompt, calls, results) before
        it appends to _history; the meter follows the last one sent. Nothing
        sets a `_generating` flag, so the running loop task is the signal.
        """
        task = getattr(self, "_loop_task", None)
        if task is not None and not task.done():
            active = getattr(self, "_active_context_messages", None)
            if active:
                return active
        else:
            self._active_context_messages = None  # never show a finished turn's request
        return self._history

    def _meter_values(self):
        """A count belongs only to its own lane, model and request."""
        key = self._effective_lane_model()
        meter = self._throughput
        if meter.model is not None and meter.model != key:
            meter = ThroughputMeter()
        reported = meter.reported_input
        # Avoid reserializing a long transcript on every stream repaint.
        messages = [] if reported is not None or meter.estimated_input is not None else self._context_meter_messages()
        return meter, messages, reported

    def _usage_status_text(self) -> str:
        from isycode.context_meter import compact_context_label
        limit, source = self._context_window()
        meter, messages, reported = self._meter_values()
        total = self._usage.input_tokens + self._usage.output_tokens
        context = compact_context_label(messages, provider_limit_tokens=limit,
                                        reported_tokens=reported, estimate=meter.estimated_input)
        text = meter.widget_text(total, bool(self._usage.unknown_requests), context)
        if reported is not None or meter.estimated_input is not None:
            amount = f"{reported:,}" if reported is not None else f"~{meter.estimated_input:,}"
            window = f"{limit:,}" if limit else "?"
            output = f"{meter.last_tokens:,}" if meter.last_tokens is not None else "?"
            text += f"\n{tr('Input')} {amount} / {window} ({source}) · {tr('Output')} {output}"
            if meter.last_elapsed_s is not None:
                text += f" · {meter.last_elapsed_s:.2f} s"
            if meter.first_delta_s is not None:
                text += f" · TTFT {meter.first_delta_s:.2f} s"
            text += f"\n{tr('Session')} · {tr('Input')} {self._usage.input_tokens:,} · {tr('Output')} {self._usage.output_tokens:,}"
            if self._usage.unknown_requests:
                text += f" · +? × {self._usage.unknown_requests}"
        from isycode.rtk_integration import savings_label
        rtk_label = savings_label(self._workspace_root)
        if "~0 tok" not in rtk_label:
            text += " · " + rtk_label
        active_prov = selected_provider_name()
        if active_prov in {"antigravity", "chatgpt", "claude", "xai"}:
            from isycode.account_slots import PRIMARY_SLOT, active_slot
            slot_key = "grok" if active_prov == "xai" else active_prov
            cur_slot = active_slot(slot_key)
            if cur_slot != PRIMARY_SLOT:
                text += f" · [{cur_slot}]"
        if active_prov == "antigravity" and getattr(self, "_antigravity_quota", None):
            from isycode.antigravity_connector import format_quota_line
            qline = format_quota_line(self._antigravity_quota, resolved_chat_model("antigravity"))
            if qline:
                text += " · " + qline
        if active_prov == "claude":
            from isycode.claude_connector import format_claude_quota_line
            from isycode.provider_quotas import get_provider_quota
            qline = format_claude_quota_line(get_provider_quota("claude"))
            if qline:
                text += " · " + qline
        return text

    def _refresh_usage(self) -> None:
        if not self._lane_on_screen():
            return
        from isycode.context_meter import usage_panel
        widget = self.query_one("#usage-status", Static)
        limit, source = self._context_window()
        total = self._usage.input_tokens + self._usage.output_tokens
        quota_line = ""
        if selected_provider_name() == "antigravity" and getattr(self, "_antigravity_quota", None):
            from isycode.antigravity_connector import format_quota_line
            quota_line = format_quota_line(self._antigravity_quota, resolved_chat_model("antigravity"))
        elif selected_provider_name() == "claude":
            from isycode.claude_connector import format_claude_quota_line
            from isycode.provider_quotas import get_provider_quota
            quota_line = format_claude_quota_line(get_provider_quota("claude"))
        meter, messages, reported = self._meter_values()
        if (total == 0 and not self._history and meter.last_rate is None and not meter.measuring
                and not self._usage.requests and not self._usage.unknown_requests
                and not quota_line):
            # Nothing has run yet. Three rows of zeros are noise, not telemetry.
            # A recorded request keeps its panel even when the provider did not
            # report its counters, because an unknown count is real information.
            widget.update("")
            widget.tooltip = None
            return
        try:
            collapsed = self.query_one("#idea-box-row").has_class("idea-collapsed")
        except NoMatches:
            collapsed = False
        chart_options = {}
        if collapsed:
            # One-row status (small terminal): three rows would overflow the composer line.
            from isycode.context_meter import usage_row as usage_panel
        else:
            chart_options = {"height": widget.content_size.height, "elapsed_s": meter.last_elapsed_s}
        widget.update(usage_panel(
            messages, widget.content_size.width or 18,
            meter.rate_line(total, bool(self._usage.unknown_requests)),
            provider_limit_tokens=limit, limit_source=source,
            reported_tokens=reported, estimate=meter.estimated_input,
            quota_line=quota_line, samples=() if self._reduced_motion else meter.samples,
            ascii_only=self._ascii_only, **chart_options))
        hint = tr("ctx last input · Σ reported session tokens · ≥ some requests reported no usage · ~ estimate · t/s includes waiting")
        if not collapsed and meter.samples and not self._reduced_motion:
            hint += "\n" + tr("Graph · relative text volume per 0.5 s · clock · request duration")
        widget.tooltip = Text("/usage · " + hint)

    def _current_session_title(self) -> str | None:
        sid = self._active_chat_session_id
        if sid:
            for row in getattr(self, "_work_rows", []):
                if isinstance(row, dict) and row.get("id") == sid:
                    title = row.get("title")
                    if isinstance(title, str) and title.strip():
                        return title
            # A review is a journaled session.resume (two fsyncs); the tab title asks
            # often, so remember the answer until the work list reloads.
            remembered = getattr(self, "_reviewed_session_title", None)
            if remembered is not None and remembered[0] == sid:
                return remembered[1]
            owner = getattr(self, "_chat_session_owner", None)
            review = getattr(owner, "review", None)
            if callable(review) and self._sessions_enabled():
                try:
                    _, session, _ = review(sid)
                    if session is not None and isinstance(session.title, str) and session.title.strip():
                        self._reviewed_session_title = (sid, session.title)
                        return session.title
                except (OSError, ValueError):
                    pass
        return None

    def _sync_terminal_title(self, explicit_title: str | None = None) -> str:
        """Keep the console tab title synced to ``ISyCode | <Session name>``."""
        if explicit_title is not None:
            session_title = explicit_title
        elif hasattr(self, "_ishyp_dashboard_active") and self._ishyp_dashboard_active():
            session_title = "ISHYP"
        else:
            session_title = self._current_session_title()
        workspace_name = self._workspace_root.name if getattr(self, "_workspace_root", None) else ""
        formatted = format_terminal_title(session_title, workspace_name)
        if formatted != getattr(self, "_last_terminal_title", ""):
            self._last_terminal_title = formatted
            if hasattr(self, "_id"):
                self.title = formatted
            try:
                console = getattr(self, "console", None)
                if console is not None and callable(getattr(console, "set_window_title", None)):
                    console.set_window_title(formatted)
            except (OSError, RuntimeError, AttributeError):
                pass
            if not getattr(self, "is_headless", False):
                osc = f"\x1b]0;{formatted}\x07"
                try:
                    driver = getattr(self, "_driver", None)
                    if driver is not None and callable(getattr(driver, "write", None)):
                        driver.write(osc)
                        flush = getattr(driver, "flush", None)
                        if callable(flush):
                            flush()
                    elif sys.__stdout__ is not None and sys.__stdout__.isatty():
                        sys.__stdout__.write(osc)
                        sys.__stdout__.flush()
                except (OSError, RuntimeError, AttributeError):
                    pass
        return formatted

    async def _complete_accounted_chat(self, provider, messages, *, max_tokens: int | None = None,
                                       on_chunk=None, tools=None) -> dict:
        # Called only by the authorized provider owner's send callback.
        # The rate is output tokens divided by this call's own clock.
        from isycode.continuity_capsule import request_chars, update_tokens_per_char
        from isycode.providers import heal_observed_context_limit
        from isycode.throughput import completion_tokens, prompt_tokens

        key = (provider.name, provider.model)
        sent_chars = request_chars(messages, tools)
        self._active_context_messages = list(messages)
        self._last_context_input_tokens = self._last_request_chars = None
        self._last_output_tokens = 0
        self._last_usage_model = None
        meter = self._throughput
        # Estimate the actual request, including tool definitions. Images
        # contribute no base64 text; only a provider knows their token cost.
        meter.begin(key, (sent_chars + 3) // 4)
        self._refresh_usage()
        started = meter.started_at = _time.monotonic()

        def observe(kind, chunk):
            repaint = meter.observe(kind, chunk, _time.monotonic() - started)
            if on_chunk:
                on_chunk(kind, chunk)
            if repaint:
                self._refresh_usage()

        try:
            response = await provider_complete(provider, messages, max_tokens=max_tokens,
                                               on_chunk=observe if on_chunk else None, tools=tools)
        except BaseException:
            self._usage.record(None)
            meter.clear_sample()
            self._active_context_messages = None
            self._refresh_usage()
            self._save_draft()
            raise
        elapsed = _time.monotonic() - started
        usage = response.get("usage") if isinstance(response, dict) else None
        if not meter.output_bytes and isinstance(response, dict):
            # Buffered responses have no observable first delta.
            meter.output_bytes = sum(len(value.encode("utf-8", errors="replace"))
                                     for value in (response.get("text"), response.get("reasoning"))
                                     if isinstance(value, str))
        if isinstance(response, dict) and completion_tokens(usage) is None:
            # Tool-only steps may have no text deltas. Count only function
            # names and arguments, never tool results or generated call IDs.
            for call in response.get("tool_calls") or ():
                function = call.get("function") if isinstance(call, dict) else None
                if isinstance(function, dict):
                    for field in ("name", "arguments"):
                        value = function.get(field)
                        if isinstance(value, str):
                            meter.output_bytes += len(value.encode("utf-8", errors="replace"))
        if isinstance(usage, dict):
            input_tokens = prompt_tokens(usage)
            output_tokens = completion_tokens(usage)
            if type(input_tokens) is int and 0 <= input_tokens <= 10**12:
                self._last_context_input_tokens = input_tokens
                self._last_request_chars = sent_chars
                self._last_output_tokens = output_tokens or 0
                self._last_usage_model = key
                updated = update_tokens_per_char(self._tokens_per_char_by_model.get(key), input_tokens, sent_chars)
                if updated is not None:
                    self._tokens_per_char_by_model[key] = updated
                if input_tokens > 0:
                    soft = self._session_soft_context_limits.get(key)
                    if type(soft) is int and input_tokens > soft:
                        self._session_soft_context_limits.pop(key, None)
                    heal_observed_context_limit(provider.name, provider.model, input_tokens)
        self._usage.record(usage)
        meter.finish(usage, elapsed)
        self._active_context_messages = None
        self._refresh_usage()
        self._save_draft()
        if (provider.name == "antigravity"
                and (_time.monotonic() - getattr(self, "_antigravity_quota_at", 0.0)) >= 60.0):
            self.run_worker(self._refresh_antigravity_quota(report=False),
                            group="antigravity-quota", exclusive=True)
        return response



































    def _push_models_screen(self, entries: list[dict[str, str]]) -> None:
        # Entries may have been refreshed (a catalog load finished) while the
        # push was pending; open the latest ones, exactly once.
        pending = getattr(self, "_models_screen_pending", None)
        self._models_screen_pending = None
        self.push_screen(ModelsScreen(pending if pending is not None else entries,
                                      provider_scope=getattr(self, "_models_scope", None)),
                         self._model_picker_result)

    def _render_menu(self, mode: str, title: str, entries: list[dict[str, str]]) -> None:
        try:
            menu = self.query_one("#action-menu", Vertical)
        except (NoMatches, NoScreen, ScreenStackError):
            # A provider-catalog worker can finish while the app is closing:
            # Textual prunes the default screen before App.on_unmount sets
            # _shutting_down, so there is no menu left to render. Leaving here
            # keeps the shutdown clean instead of failing the worker.
            return
        source_title = title
        display_title = tr(title)
        if mode == "branch" and source_title == "Models":
            # A provider-scoped picker loads that provider's catalog, not the active one.
            name = getattr(self, "_models_scope", None) or selected_provider_name()
            attempted = getattr(self, "_account_models_attempted", set())
            if name not in attempted:
                self._account_models_attempted = attempted | {name}
                self._account_models_loading = True
                self.run_worker(self._load_account_models(name), exclusive=True, group="provider-models")
            trigger_quota = getattr(self, "_maybe_refresh_provider_quota", None)
            if callable(trigger_quota):
                trigger_quota(name)
        self._menu_mode = mode
        self._menu_title = display_title
        self._menu_entries = entries
        if (mode == "branch" and source_title == "Models") or mode == "model_account":
            existing = next((screen for screen in reversed(self.screen_stack)
                             if isinstance(screen, ModelsScreen)), None)
            if existing is not None:
                existing.entries = entries
                if mode == "branch" and source_title == "Models":
                    existing.provider_scope = getattr(self, "_models_scope", None)
                existing.choices = {}
                existing.refresh(recompose=True)
                existing.call_after_refresh(existing._reveal_current)
            elif getattr(self, "_models_screen_pending", None) is not None:
                # A push is already scheduled; a second one would stack two
                # pickers and later catalog loads would update the hidden one.
                self._models_screen_pending = entries
            else:
                menu.display = False
                # Defer the push out of the worker context: a click landing
                # while the screen is still mounting hits an Input with no
                # parent and crashes Textual's selection offset math.
                self._models_screen_pending = entries
                self.call_after_refresh(self._push_models_screen, entries)
            return
        card = self.query_one("#action-card", Vertical)
        card.set_class(mode == "settings", "settings-menu")
        card.set_class(self.size.width >= 100 and mode == "providers", "wide-detail-menu")
        card.set_class(self.size.width < 100, "compact-menu")
        categories = self.query_one("#settings-categories", OptionList)
        categories.display = mode == "settings"
        if mode == "settings":
            names = list(dict.fromkeys(entry.get("category_id", "Preferences") for entry in entries))
            self._settings_categories = names
            if self._settings_category not in names:
                self._settings_category = names[0] if names else ""
            categories.clear_options()
            categories.add_options([tr(name) for name in names])
            categories.highlighted = names.index(self._settings_category) if names else None
        if mode == "providers":
            card.add_class("provider-menu")
        else:
            card.remove_class("provider-menu")
        menu = self.query_one("#action-menu", Vertical)
        menu.display = True
        heading = MenuHeading(display_title, tr(self._settings_category) if mode == "settings" else "")
        self.query_one("#action-title", Static).update(heading)
        description = self.query_one("#action-description", Static)
        description.display = mode == "settings"
        description.update(tr("Personalize ISyCode for this workspace."))
        search = self.query_one("#action-search", Input)
        search.display = True
        search.value = ""
        self.query_one("#action-list", OptionList).display = True
        self.query_one("#key-entry", Vertical).display = False
        self._render_options("")
        hint = (tr("↑↓ move · Enter choose · Click preview · Esc back · Shift+Tab search")
                if mode == "providers" else
                tr("↑↓ move · Enter open · Esc back · Shift+Tab search"))
        self.query_one("#action-hint", Static).update(hint)
        self.query_one("#action-list", OptionList).focus()




    def on_option_list_option_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        if event.option_list.id == "settings-categories" and self._menu_mode == "settings":
            names = getattr(self, "_settings_categories", [])
            if 0 <= event.option_index < len(names) and self._settings_category != names[event.option_index]:
                self._settings_category = names[event.option_index]
                self._render_options(self.query_one("#action-search", Input).value.casefold())
        if event.option_list.id == "action-list":
            # A queued highlight can arrive after a newer selection or a menu
            # refresh. Never let that stale message restore the old detail.
            self._show_menu_detail(event.option_list.highlighted)

    def _close_menu(self) -> None:
        self.query_one("#action-menu", Vertical).display = False
        self.query_one("#key-entry", Vertical).display = False
        self._menu_stack = []
        self._menu_mode = ""
        self._models_scope = None
        self._models_target = "chat"
        self._ishyp_model_target = None
        self._models_return_settings = False
        self.query_one("#prompt-input", PromptArea).focus()
        # Esc used to close the menu silently; say where the keyboard is now so
        # the next keypress is never a surprise (finding 13).
        self._set_activity(tr("Menu closed · back to the composer · nothing changed"), MUTED)


    def _branch_entries(self, branch: str) -> list[dict[str, str]]:
        key = branch.casefold()
        if key == "skills":
            from isycode.skill_catalog import skills
            entries = [self._entry("Clear selected skills", "skill_clear", "",
                                  "Skills guide the current chat; they do not add tools or authority.")]
            entries.extend(self._entry(
                tr("{name} · active", name=name) if name in self._active_skills else name,
                "skill_use", name,
                tr("Superpowers · pinned MIT Markdown; select to toggle guidance for this chat"),
                translate=False)
                for name in skills())
            snapshot = self._skill_snapshot
            if snapshot.state == "ready":
                entries.extend(self._entry(
                    tr("{name} · discovered", name=item['name']), "info", "",
                    item.get("description", ""), translate=False) for item in snapshot.items)
            return entries
        if key == "models":
            active_provider = selected_provider_name()
            catalog_provider = getattr(self, "_models_scope", None) or active_provider
            current = selected_model_name()
            models = [self._entry(
                tr("Load account models · {provider}", provider=catalog_provider),
                "model_list", catalog_provider,
                tr("Makes a read-only catalog request only after you select this item."),
                translate=False)]
            from isycode.providers import recent_models
            models.extend(self._entry(
                tr("Recent · {provider} · {model}  · recent",
                   provider=item['provider'], model=item['model']),
                "model", f"{item['provider']}|{item['model']}",
                tr("Previously selected model; not verified against this account."),
                translate=False)
                for item in recent_models())
            denied = getattr(self, "_account_model_denied", None)
            if denied:
                models.append(self._entry(
                    tr("Grant network access to {label} and load its real catalog",
                       label=PRESETS.get(denied, {}).get('label', denied)),
                    "provider_catalog_grant", denied,
                    tr("The live catalog request was denied; this asks once, saves the host grant for this workspace, and reloads the provider's real models."),
                    translate=False))
            for name, preset in PRESETS.items():
                model = resolved_chat_model(name)
                selected = name == active_provider and (not current or model == current)
                if name == active_provider and current:
                    model = current
                    selected = True
                models.append(self._entry(
                    tr("{label}  ·  {model}  ◂ current  · preset",
                       label=preset['label'], model=model)
                    if selected else
                    tr("{label}  ·  {model}  · preset",
                       label=preset['label'], model=model),
                    "model", f"{name}|{model}",
                    tr("Hardcoded preset model, not verified against this account; load the account catalog for the provider's real list."),
                    translate=False))
            live_catalogs = getattr(self, "_account_model_catalogs", {})
            for name, catalog in live_catalogs.items():
                models = [row for row in models
                          if row["kind"] not in {"model", "model_family"}
                          or row["value"].split("|", 1)[0] != name]
                models.extend(catalog)
            active_catalog = live_catalogs.get(active_provider)
            active_model = current or resolved_chat_model(active_provider)
            listed = {row["value"].split("|", 1)[1] for row in active_catalog or []
                      if row["kind"] == "model"}
            listed |= {variant["value"].split("|", 1)[1]
                       for (provider, _), variants in getattr(self, "_account_family_variants", {}).items()
                       if provider == active_provider for variant in variants}
            if active_catalog and active_model not in listed:
                # Never switch silently: the active model stays until the user picks another.
                models.insert(0, self._entry(
                    tr("Current model {model} is not in the refreshed {label} "
                       "catalog · still selected · choose a replacement explicitly",
                       model=active_model, label=PRESETS[active_provider]['label']),
                    "info", translate=False))
            from isycode.model_catalog import catalog_models
            for name in PRESETS:
                if name in live_catalogs:
                    continue
                for entry in catalog_models(name):
                    marker = "" if entry["tool_call"] else tr("  ⚠ no tools")
                    models.append(self._entry(
                        tr("{label}  ·  {model}{marker}  · catalog",
                           label=PRESETS[name]['label'], model=entry['id'], marker=marker),
                        "model", f"{name}|{entry['id']}",
                        tr("models.dev snapshot (offline; not verified against this account). reasoning={value} · context={value2} · tool_call={value3}", value=tr("yes") if entry['reasoning'] else tr("no"), value2=entry['context'] or '?', value3=tr("yes") if entry['tool_call'] else tr("NO — chat needs tools")),
                        translate=False))
            from isycode.providers import custom_models
            listed_values = {row["value"] for row in models if row["kind"] == "model"}
            for name in PRESETS:
                for model_id in custom_models(name):
                    if f"{name}|{model_id}" in listed_values:
                        continue
                    row = self._entry(
                        tr("{label}  ·  {model}  · added by you",
                           label=PRESETS[name]['label'], model=model_id),
                        "model", f"{name}|{model_id}",
                        tr("Model ID you added; not verified against this account."),
                        translate=False)
                    row["custom"] = True
                    models.append(row)
            if getattr(self, "_account_models_loading", False):
                models.append(self._entry("Loading account catalog…", "info"))
            elif getattr(self, "_account_model_status", ""):
                models.append(self._entry(self._account_model_status, "info"))
            from isycode.capability_observations import observed
            unavailable = []
            visible = []
            for row in models:
                if row["kind"] == "model":
                    name, model_id = row["value"].split("|", 1)
                    if observed(name, model_id, "chat_available") is False:
                        unavailable.append(row)
                        continue
                visible.append(row)
            if unavailable:
                visible.append(self._entry(
                    tr("{count} unavailable in tested endpoint · retained in capability results",
                       count=len(unavailable)),
                    "info", "", "".join(row["value"] + "\n" for row in unavailable),
                    translate=False))
            return visible
        if key == "mcp":
            snap = self._mcp_snapshot
            entries = [self._entry(
                "Gateway semantic operations · native HTTP",
                "gateway_semantic_search", "",
                "One explicit read-only symbols/search request; this does not use MCP."),
                self._entry(
                    "Semantic broker · choose folder and preview recipe",
                    "broker_preview", "",
                    "Inspects the fixed ISyCo semantic broker recipe, checks a read grant for the chosen subtree, "
                    "and shows a hashed, read-only plan. Docker is not started by this preview."),
                self._entry(
                    "Build + Start semantic broker…",
                    "broker_provision", "",
                    "Shows the exact recipe, network effects, root and sandbox; asks before Docker build/start, "
                    "then verifies health on a loopback-only port.")]
            try:
                for broker in BrokerRegistry().list_for_workspace(self._workspace_root):
                    entries.append(self._entry(
                        tr("Manage broker · {name} · {status}",
                           name=Path(broker['project_root']).name, status=broker['status']),
                        "broker_manage", broker["project_root"],
                        tr("{container} · 127.0.0.1:{host_port} · recipe {value}", container=broker['container'], host_port=broker['host_port'], value=broker['recipe_digest'][:12]),
                        translate=False))
            except (OSError, RuntimeError, TypeError, ValueError):
                entries.append(self._entry(
                    "Managed broker inventory unavailable", "info", "",
                    "Private state could not be read; no Docker action is available."))
            if snap.state == "ready":
                entries.extend(self._entry(
                    tr("{name}  ·  {status}", name=item['name'], status=item['status']),
                    "info", "",
                    tr("Listed by the connected service; discovery does not authorize calls."),
                    translate=False)
                    for item in snap.items)
            elif snap.state not in {"not_checked", "not_configured"}:
                entries.append(self._entry(
                    tr("Configured services · {state}",
                       state=snap.state.replace('_', ' ')),
                    "info", "", snap.detail, translate=False))
            gateway = self._gateway_mcp_snapshot
            if gateway.state == "ready":
                entries.extend(self._entry(
                    tr("ISyCo Gateway · {name}", name=item["name"]),
                    "gateway_mcp_tool", item["name"],
                    (tr("{value} · Enter to review arguments and request a one-use approval", value=str(item.get("description", "No description supplied."))[:1200])),
                    translate=False)
                    for item in gateway.items)
            elif gateway.state not in {"not_checked", "not_configured"}:
                entries.append(self._entry(
                    tr("ISyCo Gateway MCP · {state}",
                       state=gateway.state.replace('_', ' ')),
                    "info", "", gateway.detail, translate=False))
            from isycode.mcp_presets import PRESETS as MCP_PRESETS
            entries.extend(self._entry(
                tr("Add {name} preset", name=name), "mcp_preset", name, preset["description"],
                translate=False)
                           for name, preset in MCP_PRESETS.items())
            return entries
        if key == "lsp":
            entries = []
            for server in self._lsp_inventory:
                if server["state"] == "sandbox_ready":
                    entries.append(self._entry(
                        tr("{label} · {status}",
                           label=server['label'], status=tr("workspace symbol search")),
                        "lsp_server", server["id"],
                        tr("Real LSP initialize + workspace/symbol, read-only .isyroot mount, no network; each request needs a grant and one-use approval."),
                        translate=False))
                else:
                    entries.append(self._entry(
                        tr("{label} · {status}",
                           label=server['label'],
                           status=tr(server['state'].replace('_', ' '))),
                        "info", "",
                        tr("Detected executable only; no safe LSP execution adapter is connected for this server."),
                        translate=False))
            return entries or [self._entry("No LSP servers detected", "info", "", "Install or configure a supported language server.")]
        if key == "files":
            return [self._entry("Open workspace file browser", "files"),
                    self._entry(
                        tr("Current Directory · {path}",
                           path=self._file_path or self._workspace_root),
                        "info", translate=False)]
        if key == "roles":
            return [self._entry("ISyCode agents", "role_category", "agents"),
                    self._entry("ISyCode specialists", "role_category", "subagents"),
                    self._entry("ISyCo CLI motors", "role_category", "motors")]
        if key == "providers":
            return [self._entry("Open provider selector", "providers_open"),
                    self._entry("OAuth methods", "oauth_info", "Provider accounts", self._provider_auth_snapshot.detail or self._provider_auth_snapshot.state)]
        if key == "session":
            return [self._entry("/help", "command", "help"),
                    self._entry(
                        tr("Provider · {name}", name=selected_provider_name()),
                        "providers_open", translate=False),
                    self._entry(
                        tr("Role · {name}", name=self._role_button_label()),
                        "info", translate=False)]
        if key == "workspace":
            return [self._entry(
                        tr("Workspace Root · {path}", path=self._workspace_root),
                        "info", translate=False),
                    self._entry(
                        tr("Launch Directory · {path}", path=self._launch_dir),
                        "info", translate=False),
                    self._entry(
                        tr("Root Source · {source}",
                           source=self._workspace_identity.workspace_root_source),
                        "info", translate=False),
                    self._entry(
                        tr("Gateway Binding · {id}",
                           id=gateway_workspace_id(self._workspace_root)),
                        "info", "",
                        tr("Opaque workspace match label; it does not grant access."),
                        translate=False),
                    self._entry(
                        tr("Current Folder · {path}",
                           path=self._file_path or self._workspace_root),
                        "info", translate=False),
                    self._entry("Open Files view", "files")]
        if key == "commands":
            return self._command_entries + [self._entry("Keyboard shortcuts", "shortcuts")]
        return []

    # ── helpers ──────────────────────────────────────────────────


    def _append(self, text: str, color: str = TEXT, *, startup: bool = False,
                log_only: bool = False) -> None:
        """Append output, releasing the welcome pause only on the first message.

        ``log_only`` keeps an operational event out of the transcript. The
        action journal remains the durable record; ``/log`` shows the recent
        per-conversation events without turning them into assistant messages.
        """
        lane = self._active_lane()
        if color == RED and not getattr(self, "_feedback_busy", False):
            from isycode.feedback import capture
            capture(self, text, startup)
        if log_only:
            lane.record_operational(text)
            return
        on_screen = (self._lane_on_screen()
                     and not getattr(self, "_shutting_down", False)
                     and bool(self.screen_stack))
        if not startup and on_screen:
            self._dismiss_idle()
        context = _tool_display_context.get()
        if context is not None and context[0] is self:
            _, body, notes, *event_data = context
            event = event_data[0] if event_data else None
            if notes.plain:
                notes.append("\n")
            notes.append(text, style=color)
            if event is not None:
                event["notes"] = notes.plain
                event["rich_notes"] = notes.copy()
                body = event.get("body") or body
            if on_screen and getattr(body, "is_mounted", False):
                body.set_selectable_content(notes.copy(), notes.plain)
            elif not startup and event is None:
                lane.lines.append(("note", text, color))
            return
        if not startup:
            lane.lines.append(("note", text, color))
        if not on_screen:
            return
        try:
            chat = self.query_one(ChatArea)
            chat.mount(SelectableText(Text(text, style=color), selection_text=text))
            chat.follow_tail()
        except (NoMatches, NoScreen, ScreenStackError):
            return


    def _idle_mounted(self) -> bool:
        try:
            board = self.query_one("#idle-board", IdleBoard)
        except (NoMatches, NoScreen, ScreenStackError):
            return False
        return bool(board.is_mounted and board.display and not board.has_class("startup-archived"))

    def _mount_idle_board(self) -> None:
        chat = self.query_one(ChatArea)
        if any(getattr(child, "id", None) == "idle-board" for child in chat.children):
            self._paint_idle()
            return
        chat.mount(IdleBoard(id="idle-board"))
        # Wait for layout instead of rasterizing an estimated size first.
        # The splash starts at the top, then scrolls away with chat history.
        chat.pause_tail()
        self.call_after_refresh(self._paint_idle)
        self.call_after_refresh(chat.scroll_home, animate=False, immediate=True)

    def _dismiss_idle(self) -> None:
        try:
            board = self.query_one("#idle-board", IdleBoard)
        except (NoMatches, NoScreen, ScreenStackError):
            return
        if board.is_mounted and not board.has_class("startup-archived"):
            board.add_class("startup-archived")
            self.query_one(ChatArea).resume_tail()
            if not board._painted_width:
                # A slow host can archive the splash before layout measured it;
                # the queued unarchived paint is then dropped, so paint it here.
                self.call_after_refresh(self._paint_idle, True)

    def _paint_idle(self, archived: bool = False) -> None:
        """Paint the welcome board for the space it has now.

        ``archived`` repaints a board that already scrolled into history: it
        keeps the rows it had and follows only the new width, so a narrower
        window never folds the picture into broken lines.
        """
        if not self.is_mounted:
            return
        try:
            board = self.query_one("#idle-board", IdleBoard)
        except (NoMatches, NoScreen, ScreenStackError):
            return
        if board.has_class("startup-archived") != archived:
            return
        width = board.content_size.width
        if width <= 0:
            if board._painted_width:
                # IdleBoard.on_resize requests the real frame after layout.
                return
            # A slow host (Windows CI) can run this before layout has measured
            # the board. Paint the first frame at the estimated width so the
            # splash is never blank; on_resize repaints it at the real width.
            width = self._idle_content_width()
        # An archived board keeps its rows; one never painted takes the budget.
        rows = board._painted_rows if archived and board._painted_width else self._landscape_row_budget()
        if self._idle_shows_landscape(width, rows):
            board.styles.height = "auto"
            board.styles.padding = (0, 1, 1, 1)
        else:
            board.styles.height = 2
            board.styles.padding = (0, 1)
        board._painted_width = width
        board._painted_rows = rows
        # Resize, startup notices and tool status can all schedule the same
        # board. Converting thousands of identical spans blocks the next key.
        text = self._idle_board_text(width, rows)
        if getattr(board, "_last_idle_text", None) != text:
            board.update(text)
            board._last_idle_text = text

    def _idle_content_width(self) -> int:
        chat_width = self.query_one(ChatArea).content_size.width
        if chat_width > 4:
            # IdleBoard's own padding consumes two cells on each side of
            # the chat's measured content width.
            return max(24, chat_width - 4)
        rail = self.query_one(SidePanel)
        rail_width = rail.region.width if rail.display else 0
        return max(24, self.size.width - rail_width - 8)





















    # ── input ────────────────────────────────────────────────────

    def on_input_submitted(self, message: Input.Submitted) -> None:
        if message.input.id == "console-search-input":
            self._move_console_search(1)
            return
        if message.input.id == "action-search":
            options = self.query_one("#action-list", OptionList)
            if options.option_count:
                options.action_select()
            else:
                options.focus()
            return
        if message.input.id == "provider-key-input":
            self._save_provider_key()
            return
        if message.input.id == "file-search":
            query = message.value.strip()
            if query:
                self.run_worker(self._search_workspace(query), exclusive=True,
                                group="workspace-search")
            return
        self._accept_prompt(message.input, message.value)

    def on_prompt_area_submitted(self, message: PromptArea.Submitted) -> None:
        self._accept_prompt(message.prompt, message.value)





    def _start_operation(self, coroutine, label: str) -> None:
        self._activity_label = label
        self._activity_frame = 0
        self._thinking_started_at = _time.monotonic()
        self._set_activity(label, CYAN)
        timer = getattr(self, "_activity_timer", None)
        if timer is not None:
            timer.stop()
        self._activity_timer = None if self._reduced_motion else motion_tick(self, self._animate_activity)
        task = self._pin_task(coroutine)
        self._loop_task = task
        self._begin_lane_operation(
            tr("Thinking…") if label == "Chat · working" else label,
            kind="turn", new_turn=True)
        self._animate_activity()
        self._paint_idea_box()
        task.add_done_callback(self._operation_finished)

    def _play_notification_sound(self, kind: str) -> None:
        from isycode.notification_sounds import PATTERNS
        if not getattr(self, "_notification_sounds", True) or self.is_headless:
            return
        now = _time.monotonic()
        if now - getattr(self, "_last_notification_sound", 0) < 0.9:
            return
        self._last_notification_sound = now
        self.bell()
        for delay in PATTERNS.get(kind, PATTERNS["info"])[1:]:
            self.set_timer(delay, lambda: self.bell() if self._notification_sounds else None)

    def notify(self, message, *, title=tr(""), severity="information", timeout=None,
               markup=True):
        self._play_notification_sound({"warning": "warning", "error": "error"}.get(severity, "info"))
        return super().notify(message, title=title, severity=severity, timeout=timeout,
                              markup=markup)

    def _operation_finished(self, task: asyncio.Task) -> None:
        lane = next((item for item in self._lanes.values() if item.loop_task is task), None)
        if lane is None:
            return
        lane.loop_task = None
        lane.operation_started_at = None
        lane.operation_label = ""
        lane.operation_kind = ""
        lane.turn_started_at = None
        if getattr(self, "_shutting_down", False):
            lane.activity_message = tr("Interrupted")
            lane.activity_color = YELLOW
            return
        cancelled = task.cancelled()
        failed = None if cancelled else task.exception()
        foreground = lane.key == self._foreground_key
        followed = False
        if lane.queued_messages and not cancelled and failed is None and lane.retry_prompt is None:
            if foreground:
                self.call_after_refresh(self._send_next_queued_message)
            else:
                nxt = str(lane.queued_messages.pop(0))
                self._start_background_turn(lane, nxt)
                followed = True
        if foreground:
            self._play_notification_sound(
                "warning" if cancelled else "error" if failed is not None else "done")
            if not self._cat_is_busy():
                timer = getattr(self, "_activity_timer", None)
                if timer is not None:
                    timer.stop()
                    self._activity_timer = None
            if cancelled:
                self._set_activity(tr("Interrupted"), YELLOW)
            elif failed is not None:
                self._set_activity(tr("Failed · {name}", name=type(failed).__name__), RED)
            elif self._last_plan is not None:
                self._set_activity(tr("Plan ready · review it in Overview"), YELLOW)
            else:
                self._set_activity(tr("Chat ready"), MUTED)
            self._thinking_started_at = None
            self._paint_idea_box()
            if self._idea_backlog:
                self.notify(tr("{len} captured ideas · /ideas reviews and promotes", len=len(self._idea_backlog)))
            return
        if not followed:
            if cancelled:
                lane.activity_message = "Interrupted"
                lane.activity_color = YELLOW
            elif failed is not None:
                lane.activity_message = tr("Failed · {kind}", kind=type(failed).__name__)
                lane.activity_color = RED
            else:
                lane.activity_message = tr("Chat ready")
                lane.activity_color = MUTED
        if not cancelled and not followed and not str(lane.key).startswith("ishyp:"):
            self.notify("A conversation failed" if failed is not None else "A conversation finished")
        self.run_worker(self._refresh_work_list(), group="work-list")

    async def _grit_peer_advisory(self, path: str) -> str | None:
        """Advisory peer claims (grit) for one file; never gates the approval."""
        try:
            owner = GritPeersOwner(self._workspace_root,
                                   WorkspaceAuthority(self._workspace_root),
                                   self._action_approvals)
            outcome = await owner.claims(path)
        except (OSError, ValueError, RuntimeError):
            return None
        if outcome.decision != "ALLOW":
            return None
        try:
            return json.loads(outcome.text).get("advisory")
        except ValueError:
            return None

    def push_screen(self, screen, callback=None, wait_for_dismiss=False, *, mode=None):
        """Keep a modal card inside the main column instead of over the rail.

        Modal screens center their card on the whole terminal, so a wide rail
        used to be painted over and its labels were clipped mid-word. Reserve
        the visible rail width beside the card: the card stays legible and the
        rail keeps its content, dimmed, behind the overlay.
        """
        if isinstance(screen, ModalScreen):
            self._reserve_rail_for_modal(screen)
            self._cover_idle_for_modal()
        return super().push_screen(screen, callback, wait_for_dismiss, mode=mode)

    def pop_screen(self):
        """Bring the splash back once no modal is left covering it."""
        result = super().pop_screen()
        self.call_after_refresh(self._uncover_idle)
        return result

    def _cover_idle_for_modal(self) -> None:
        """Hide the welcome landscape while a modal sits over the chat.

        Modal screens dim the base screen by 58-70%, which is enough for text
        but not for the block art: the landscape bled through the dialog border
        and read as noise around the decision (finding 12). Any modal covers it;
        the board itself stays mounted so chat history and the archived splash
        are untouched.
        """
        try:
            board = self.query_one("#idle-board", IdleBoard)
        except (NoMatches, NoScreen, ScreenStackError):
            return
        if board.is_mounted and not board.has_class("startup-archived"):
            board.add_class("modal-covered")

    def _uncover_idle(self) -> None:
        """Show the splash again once the last modal is gone.

        ``pop_screen`` runs before the previous screen is active again, so the
        check waits for the refresh. A dismissed (archived) board stays archived.
        """
        if isinstance(self.screen, ModalScreen):
            return
        try:
            board = self.query_one("#idle-board", IdleBoard)
        except (NoMatches, NoScreen, ScreenStackError):
            return
        if board.is_mounted:
            board.remove_class("modal-covered")

    def _reserve_rail_for_modal(self, screen: ModalScreen) -> None:
        """Keep a modal's card over the chat column, clear of the visible rail.

        The space is reserved on the card, never on the screen. Textual draws
        the dimmed base screen only inside a ModalScreen's content region, so
        right padding on the screen painted the rail columns solid black instead
        of showing the rail behind the overlay. The children are composed after
        ``push_screen`` returns, so the margin is applied once they exist.
        """
        width = self._modal_rail_reserve()
        if screen.children:
            self._apply_rail_reserve(screen, width)
        else:
            screen.call_later(self._apply_rail_reserve, screen, width)

    def _modal_rail_reserve(self) -> int:
        """Columns a modal should leave free on the right for the visible rail."""
        if not getattr(self, "_rail_visible", False):
            return 0
        try:
            rail = self.query_one(SidePanel)
            main = self.query_one("#main", Widget)
        except Exception:
            return 0
        if not rail.display or not main.display:
            return 0
        width = int(rail.outer_size.width or 0)
        if width <= 0:
            width = int(getattr(self, "_rail_width", 0) or 0)
        if width <= 0:
            return 0
        # Keep the dialog readable: a card squeezed into a narrow column wraps
        # the copy into more lines than it can show. The rail is only reserved
        # when the main column still has room for a normal-width dialog.
        available = int(self.size.width or 0) - width
        if available < 60:
            return 0
        return width

    def _apply_rail_reserve(self, screen: ModalScreen, width: int) -> None:
        """Add ``width`` columns of right margin to each top-level child of ``screen``.

        A centered card then sits in the columns left of the rail, exactly where
        the old screen padding put it. Its maximum width is capped to those
        columns too, so a percentage width cannot stretch it back over the rail.
        Earlier reservations on the same screen are undone first, so a screen
        pushed again after the rail was hidden goes back to its own geometry.
        """
        saved: dict[Widget, tuple[Any, Any]] = getattr(screen, "_isy_rail_saved", {})
        for child, (margin, max_width) in saved.items():
            for rule, value in (("margin", margin), ("max_width", max_width)):
                if value is None:
                    child.styles.inline.clear_rule(rule)
                else:
                    child.styles.inline.set_rule(rule, value)
            child.refresh(layout=True)
        saved = {}
        screen._isy_rail_saved = saved
        if width <= 0:
            return
        size = screen.size if screen.size.width else self.size
        available = max(1, int(size.width) - width)
        for child in list(screen.children):
            if not isinstance(child, Widget) or not child.display:
                continue
            inline = child.styles.inline
            saved[child] = (inline.get_rule("margin"), inline.get_rule("max_width"))
            top, right, bottom, left = child.styles.margin
            cap = available - left - right
            max_width = child.styles.max_width
            if max_width is not None:
                try:
                    cap = min(cap, int(max_width.resolve(Size(available, size.height), size)))
                except Exception:
                    pass
            child.styles.margin = (top, right + width, bottom, left)
            child.styles.max_width = max(1, cap)
            child.refresh(layout=True)

    async def _await_screen(self, screen: Any) -> Any:
        """Show a modal screen and wait for its result from a worker or a plain task.

        App.push_screen_wait only works inside a Textual worker; chat turns and
        slash commands run as asyncio tasks, so wait on the dismiss callback.
        Resolve after the next refresh because Screen.dismiss invokes its callback
        before the previous screen has been restored.
        """
        if isinstance(screen, AgentQuestionScreen):
            self._play_notification_sound("question")
        elif isinstance(screen, ApprovalScreen):
            self._play_notification_sound("approval")
        future = asyncio.get_running_loop().create_future()

        descendants = []

        async def wait_for_descendants() -> None:
            if descendants:
                await asyncio.wait_for(
                    asyncio.gather(*(widget._mounted_event.wait() for widget in descendants)),
                    timeout=10,
                )

        def finished(result) -> None:
            async def resolve_after_pop() -> None:
                # A screen may dismiss itself from on_mount before its children
                # have finished mounting. Do not release the next modal until
                # those controls are ready, even if the screen is already gone.
                await wait_for_descendants()
                if not future.done():
                    future.set_result(result)

            self.call_after_refresh(resolve_after_pop)

        # Await both the modal and its descendants before the caller continues.
        # Otherwise a fast second modal can receive input before its controls
        # have mounted (the race is especially visible on Windows).
        await self.push_screen(screen, finished)
        # Capture the controls before a screen can dismiss itself and Textual
        # removes them from the DOM. AwaitMount waits for the screen's Mount
        # event, not for every descendant's Mount event.
        descendants.extend(screen.query("*"))
        return await future

    def _ishyp_working(self) -> bool:
        runner = getattr(self, "_ishyp_runner", None)
        return bool(runner is not None and runner.has_active_worker())

    def _cat_is_busy(self) -> bool:
        if self._loop_task is not None and not self._loop_task.done():
            return True
        return self._ishyp_working()

    def _sync_ishyp_cat_activity(self) -> None:
        if getattr(self, "_shutting_down", False) or not self.is_mounted:
            return
        if self._cat_is_busy():
            if not self._reduced_motion and getattr(self, "_activity_timer", None) is None:
                # One shared motion clock for the whole app (main's MotionClock);
                # a per-lane interval reintroduces the timer storm it removed.
                self._activity_timer = motion_tick(self, self._animate_activity)
            self._animate_activity()
            return
        timer = getattr(self, "_activity_timer", None)
        if timer is not None:
            timer.stop()
            self._activity_timer = None
        if self._ishyp_dashboard_active():
            self._set_activity(tr("ISHYP · asleep"), MUTED)
        else:
            self._set_activity(getattr(self, "_activity_message", tr("Chat ready")),
                               getattr(self, "_activity_color", MUTED))

    def _animate_activity(self) -> None:
        if self._reduced_motion or not self._cat_is_busy():
            return
        from isycode.cat_activity import walking_cat
        from isycode.lofi_cat import active_clip, room
        self._activity_frame = getattr(self, "_activity_frame", 0) + 1
        try:
            status = self.query_one("#activity-status", Static)
            if status.has_class("lofi") and not self._ascii_only:
                clip = active_clip(self._foreground_lane(), _time.monotonic())
                scene = room(status.content_size.width, clip, self._activity_frame)
                if scene is not None:
                    status.update(scene)
                    return
            status.update(walking_cat(status.content_size.width, self._activity_frame,
                                      ascii_only=self._ascii_only))
        except (NoMatches, NoScreen, ScreenStackError):
            # The status widget is transient during teardown and repaints; a
            # walking-cat tick must never crash shutdown (same contract as
            # _set_activity).
            pass


    def _apply_high_contrast(self, enabled: bool) -> None:
        from isycode.tui_theme import HIGH_CONTRAST_CSS
        read_from = ("isycode", "high-contrast")
        self.stylesheet.add_source(HIGH_CONTRAST_CSS if enabled else "",
                                   read_from=read_from, is_default_css=False)
        self.stylesheet.reparse()
        self.stylesheet.update(self)

    def _set_activity(self, message: str, color: str = MUTED) -> None:
        lane = self._active_lane()
        lane.activity_message = message
        lane.activity_color = color
        if getattr(self, "_shutting_down", False) or not self._lane_on_screen():
            return
        self._activity_message = message
        self._activity_color = color
        if self.is_mounted:
            try:
                status = self.query_one("#activity-status", Static)
                if self._cat_is_busy():
                    return
                from isycode.cat_activity import sleeping_cat
                if status.has_class("lofi") and not self._ascii_only:
                    from isycode.lofi_cat import room
                    scene = room(status.content_size.width, "sleep", caption=message, colour=color)
                    if scene is not None:
                        status.update(scene)
                        return
                if self.query_one("#idea-box-row").has_class("idea-collapsed"):
                    # One-row status (small terminal): the three-row cat does not
                    # fit, so paint the caption with its sleeping mark on one row.
                    from isycode.cat_activity import sleeping_cat_row
                    status.update(sleeping_cat_row(status.content_size.width, message, color,
                                                   ascii_only=self._ascii_only))
                else:
                    status.update(sleeping_cat(status.content_size.width, message, color,
                                               ascii_only=self._ascii_only))
            except (NoMatches, NoScreen, ScreenStackError):
                pass

    def _blocked_notice(self, short: str, detail: str = "") -> None:
        """A menu choice that did not run. The chat transcript stays untouched."""
        self._set_activity(short, YELLOW)
        if not detail:
            return
        try:
            panel = self.screen_stack[0].query_one("#action-detail", Static)
        except (NoMatches, NoScreen, IndexError):
            return
        panel.display = True
        panel.update(Text(detail))



    # ── chat (default path) ──────────────────────────────────────





















    def on_text_selected(self, event) -> None:
        """Selection marks a range. Ctrl+C or an explicit menu choice copies it."""

    def _folder_store(self) -> WorkspaceFolders:
        return WorkspaceFolders(self._workspace_root)

    async def _browse_workspace_folder(self, alias: str) -> None:
        try:
            root = self._folder_store().resolve(alias)
        except (OSError, ValueError) as exc:
            self._append("  " + tr("Folder unavailable · {value}", value=str(exc)[:160]), YELLOW)
            return
        self._file_browser_alias = alias
        self._search_mode = False
        self._search_query = ''
        self.query_one('#file-search', Input).value = ''
        self._set_rail_view('files')
        await self._load_directory(str(root))

    def _additional_folder_access(self, *, write: bool = False) -> bool:
        try:
            store = self._folder_store()
            for item in store.list():
                if write and not item['editable']:
                    continue
                try:
                    root = store.resolve(item['alias'], write=write)
                except (OSError, ValueError):
                    continue
                enabled = self._workspace_write_tool_enabled(root) if write else self._workspace_chat_tools_enabled(root)
                if enabled:
                    return True
        except (OSError, ValueError, WorkspaceAuthorityError):
            pass
        return False

    async def _initialize_workspace_config(self) -> None:
        if self._workspace_identity.workspace_root_source != "isyroot":
            self._append("  " + tr(".isycode/ is available only in a workspace with its own .isyroot marker."),
                         YELLOW)
            return
        try:
            owner = WorkspaceConfigOwner(self._workspace_root,
                                         WorkspaceAuthority(self._workspace_root),
                                         self._action_approvals)
            plan = await asyncio.to_thread(owner.prepare_initialization)
        except (OSError, ValueError) as exc:
            self._append("  " + tr("Workspace config unavailable · {value}", value=str(exc)[:180]), YELLOW)
            return
        if not plan.previews:
            self._append(f"  {plan.message}", YELLOW if plan.message else MUTED)
            return
        if plan.message:
            self._append(f"  {plan.message}", MUTED)
        for preview in plan.previews:
            if not await self._await_screen(WriteApprovalScreen(preview)):
                self._append("  " + tr("Initialization stopped · {path} unchanged", path=preview.path), MUTED)
                return
            approval = self._action_approvals.issue(preview.request, ttl_seconds=60)
            outcome = await asyncio.to_thread(owner.apply, preview, approval)
            if outcome.decision != "ALLOW":
                self._append("  " + tr("Workspace setup {decision} · {value}", decision=outcome.decision, value=outcome.reason[:180]), YELLOW)
                return
            self._append("  " + tr("{text} · receipt {receipt_id}", text=outcome.text, receipt_id=outcome.receipt.receipt_id), GREEN)
        self._workspace_config_values = None
        self._workspace_config_warning = ""
        self._active_role = self._load_global_default_role()

    async def _set_global_mode_default(self, value: str) -> None:
        if value == "classic" and not await self._await_screen(ConfirmScreen(
                "Start new folders in Classic?",
                "Every folder you open for the first time will read files, propose edits you approve, "
                "chat with your provider and save conversations and keys without asking for each "
                "permission. IsySentinel and the action journal still check and record everything. "
                "Folders you already use keep their mode.", "Use Classic for new folders",
                owner="workspace authority",
                duration="persistent workspace setting",
                not_granted="commits, secrets, authority changes")):
            self._open_user_defaults_menu()
            return
        try:
            UserDefaultsStore().update(new_workspace_mode=value)
            self._set_activity(tr("Default mode saved for new workspaces"), GREEN)
        except (OSError, ValueError, json.JSONDecodeError):
            self._set_activity(tr("Could not save the default mode; existing settings remain"), RED)
        self._open_user_defaults_menu()

    async def _set_global_workspace_default(self, value: str) -> None:
        if value == "recurring":
            accepted = await self._await_screen(GlobalRecurringDefaultScreen())
            if not accepted:
                self._open_user_defaults_menu()
                return
        try:
            UserDefaultsStore().update(new_workspace=value)
            self._set_activity(tr("Default saved for new workspaces"), GREEN)
        except (OSError, ValueError, json.JSONDecodeError):
            self._set_activity(tr("Could not save your global default; existing settings remain"), RED)
        self._open_user_defaults_menu()

    def _restore_startup_focus(self) -> None:
        """Hand the keyboard to the composer once startup is over, unless someone
        already took it.

        Startup runs as a worker after the first paint. The old unconditional
        ``prompt.focus()`` pulled the keyboard out of whatever the user had
        opened meanwhile: a /providers list highlighted by arrow keys lost its
        focus mid-walk, so Enter landed in an empty composer and selected
        nothing (finding 13). A modal, an open command menu or any other focused
        widget means the user is in control; leave the focus where it is.
        """
        if isinstance(self.screen, ModalScreen):
            return
        try:
            if self.query_one("#action-menu", Vertical).display:
                return
        except (NoMatches, NoScreen, ScreenStackError):
            pass
        focused = self.focused
        if focused is not None and not isinstance(focused, PromptArea):
            return
        try:
            if self._initial_view == "files":
                self.query_one("#workspace-tree", Tree).focus()
                return
            self.query_one("#prompt-input", PromptArea).focus()
        except (NoMatches, NoScreen, ScreenStackError):
            pass

    async def _run_workspace_startup(self) -> None:
        """Signal completion even for a minimal or failed workspace initializer."""
        try:
            await self._startup_workspace()
        finally:
            # F-01: release waiters even when startup failed partway through.
            self._ready_event.set()
            if self._auto_submit_prompt and self._initial_prompt.strip():
                self.call_after_refresh(self._submit_initial_prompt)

    async def _startup_workspace(self) -> None:
        """Offer recurrence once, then choose persistent or temporary chat storage."""
        try:
            setup_store = WorkspaceSetupStore()
            self._workspace_setup = setup_store
            recurring = self._workspace_identity.workspace_root_source == "isyroot"
            self._quick_start = False
            # Register the journalled key reader before any provider probe so the
            # QuickStart readiness check can see vault-stored keys (F-11). It is
            # registered again below, once the workspace root is final.
            await asyncio.to_thread(self._register_saved_key_reader)
            if not recurring:
                choice = setup_store.recurrent_choice(self._launch_dir)
                if choice is None and self._initial_mode is not None:
                    choice = False
                    await asyncio.to_thread(setup_store.choose_recurrent, self._launch_dir, choice)
                elif choice is None:
                    try:
                        defaults = UserDefaultsStore().load()
                        preference = defaults.get("new_workspace", "ask")
                        mode_preference = defaults.get("new_workspace_mode", "ask")
                    except (OSError, ValueError, json.JSONDecodeError):
                        preference = mode_preference = "ask"
                    if preference == "ask" and mode_preference == "ask":
                        try:
                            provider_ready = Provider(
                                name=selected_provider_name(),
                                model=resolved_chat_model(selected_provider_name()),
                                api_key=load_provider_key(selected_provider_name()) or None,
                            ).configured()
                        except (ConfigurationError, ProviderError):
                            provider_ready = False
                        start = await self._await_screen(
                            QuickStartScreen(self._launch_dir, provider_ready=provider_ready))
                        if start == "quick":
                            choice = True
                            self._quick_start = True
                        else:
                            choice = await self._await_screen(WorkspaceSetupScreen(self._launch_dir))
                    else:
                        choice = new_workspace_choice(self._launch_dir, None, preference)
                        if choice is None:
                            choice = await self._await_screen(WorkspaceSetupScreen(self._launch_dir))
                    # Windows parity: keep the blocking marker write off the event loop.
                    await asyncio.to_thread(setup_store.choose_recurrent, self._launch_dir, choice)
                elif choice:
                    # Re-create a marker if the user removed it after opting in.
                    await asyncio.to_thread(setup_store.choose_recurrent, self._launch_dir, True)
                recurring = choice
                if recurring:
                    self._workspace_identity = discover_workspace_identity(self._launch_dir)
                    self._workspace_root = self._workspace_identity.workspace_root
                    self._update_workspace_identity_ui()
            from isycode.workspace_setup import private_state_warning, state_root
            warning = self._shared_root_warning()
            if warning:
                self._append_startup(f"  {warning}", YELLOW)
            overlap = private_state_warning(self._workspace_root, state_root().resolve())
            if overlap:
                self._append_startup(f"  {overlap}", YELLOW)
            self._restore_startup_focus()

            # Transcripts are saved only through the chat_sessions owner, only for
            # recurring workspaces, and only while the explicit session grants are
            # on. A recurrence choice alone is identity, not permission to persist.
            self._chat_sessions = None
            self._active_chat_session_id = None
            self._chat_session_owner = None
            if recurring:
                try:
                    self._chat_session_owner = ChatSessionOwner(
                        self._workspace_root, WorkspaceAuthority(self._workspace_root),
                        setup_store.sessions_root(self._workspace_root))
                except (WorkspaceAuthorityError, OSError, ValueError):
                    self._chat_session_owner = None
            try:
                authority = WorkspaceAuthority(self._workspace_root)
                if self._initial_mode is not None:
                    if authority.mode() != self._initial_mode:
                        authority.set_mode(self._initial_mode)
                elif authority.mode() is None:
                    if self._quick_start:
                        chosen = "classic"
                    else:
                        try:
                            preferred = UserDefaultsStore().load().get("new_workspace_mode", "ask")
                        except (OSError, ValueError, json.JSONDecodeError):
                            preferred = "ask"
                        if preferred in {"classic", "flow", "security"}:
                            chosen = preferred
                            self._append_startup("  " + tr(
                                "New workspace · using your default {mode} mode · change it in Settings → Authority.",
                                mode=preferred.title()), MUTED)
                        else:
                            chosen = await self._await_screen(WorkspaceModeScreen(self._workspace_root))
                    authority.set_mode(chosen)
                await self._offer_quiet_trust(authority)
                if self._quick_start:
                    await self._enable_coding_toolkit(open_menu=False)
                    self._append_startup("  Quick Start done · type below to chat. /help tour shows the lay of the land.", GREEN)
                self._paint_workspace_chrome()
            except (WorkspaceAuthorityError, OSError, ValueError):
                self._append_startup("  Workspace mode could not be saved · Security rules apply.", YELLOW)
            self._update_workspace_identity_ui()
            await asyncio.to_thread(self._register_saved_key_reader)
            await self._initialize_workspace()
            try:
                from isycode.workspace_onboarding import format_startup_line
                onboarding_state = await asyncio.to_thread(
                    self._inspect_workspace_onboarding, verify_ledger=False
                )
                self._paint_workspace_onboarding_rail(onboarding_state)
                self._append_startup(format_startup_line(onboarding_state), MUTED)
            except (OSError, ValueError):
                pass
            self._refresh_lsp_status()
            self.run_worker(self._refresh_openisy(), exclusive=False, exit_on_error=False)
            if self._workspace_mode() == "flow":
                self.run_worker(self._ensure_flow_local_mcps(), exclusive=False, exit_on_error=False)
            self.run_worker(self._check_gateway_async(), exclusive=False, exit_on_error=False)
            self.run_worker(self._check_model(), exclusive=False, exit_on_error=False)
            # One short line on first start: a temporary folder never saves the
            # chat, so the "Save conversations" hint only applies to recurring
            # workspaces and would repeat the same news here.
            if not recurring:
                self._append_startup("  " + tr(
                    "Temporary folder · this chat is not saved · files follow the mode you chose."), MUTED)
            elif not self._sessions_enabled():
                self._append_startup("  " + tr(
                    "This conversation stays in memory · turn on “Save conversations” in "
                    "Settings → Authority (recurring workspaces only)."), MUTED)
            # App.run() doesn't set the message-pump task required by
            # wait_for_refresh(). Wait for the same repaint from this worker
            # without blocking shutdown if Textual refuses the callback.
            painted = asyncio.Event()
            if self.call_after_refresh(painted.set):
                await painted.wait()
        except Exception as exc:
            from isycode.crash_log import write_crash_log
            write_crash_log(exc, context="startup_workspace")
            # The screen that was current during an awaited load may already be gone.
            # Reporting that must not raise, or Textual fails the worker.
            try:
                self._append_startup(f"  Workspace startup failed ({type(exc).__name__}).", RED)
            except (NoMatches, NoScreen, ScreenStackError):
                return

    def _submit_initial_prompt(self) -> None:
        """Auto-submit the CLI-supplied initial prompt once startup is ready."""
        if not self._auto_submit_prompt or not self._initial_prompt.strip():
            return
        if not self.is_mounted or len(self.screen_stack) != 1:
            return
        try:
            prompt = self.query_one("#prompt-input", PromptArea)
        except (NoMatches, NoScreen):
            return
        self._auto_submit_prompt = False
        self._accept_prompt(prompt, prompt.text or self._initial_prompt)

    def _update_workspace_identity_ui(self) -> None:
        if not self.is_mounted:
            return
        self.sub_title = (tr("{name}  ·  workspace {workspace_root}  ·  launch {launch_dir}", name=self._workspace_root.name, workspace_root=self._workspace_root, launch_dir=self._launch_dir))
        self._sync_terminal_title()
        self.query_one("#workspace-label", Static).update(tr("Workspace Root · {workspace_root}", workspace_root=self._workspace_root))
        self.query_one("#workspace-launch-label", Static).update(tr("Launch Directory · {launch_dir}", launch_dir=self._launch_dir))
        self.query_one("#workspace-source-label", Static).update(self._root_source_label())
        self._paint_workspace_chrome()
        self._paint_workspace_onboarding_rail()

    async def _load_project_context(self, *, refresh: bool = False) -> bool:
        """Explicitly read root AGENTS.md; the file never supplies grants or tools.

        ``refresh`` is the per-turn re-read: it still goes through the read
        owner (so a revoked grant drops the context), but stays quiet unless
        the text changed since the copy already in use.
        """
        return await self._load_context_file("AGENTS.md", refresh=refresh)

    def copy_to_clipboard(self, text: str) -> None:
        """Every copy Textual makes (selection, Ctrl+C, text fields) goes through the owner."""
        self._copy_through_owner(text, "selection")

    async def _request_clipboard_paste(self, prompt):
        authority = WorkspaceAuthority(self._workspace_root)
        grant = authority.effective_policy().get("grants", {}).get("clipboard.paste", {})
        if not displayed_on("clipboard.paste", grant, CLIPBOARD_TARGET in grant.get("targets", ())):
            if not await self._await_screen(ConfirmScreen(
                    "Allow pasting from the clipboard?", "Reads text or images only when you press Ctrl+V. Contents stay in the draft until you send it; journal records no image or text bytes.", "Allow paste",
                    owner="workspace authority",
                    scope="clipboard.paste",
                    duration="persistent workspace grant",
                    not_granted="no writes, no commands, no secrets")):
                return
            authority.set_grant("clipboard.paste", enabled=True, targets=[CLIPBOARD_TARGET])
        owner = ClipboardOwner(self._workspace_root, authority)
        outcome, mime, data = await asyncio.to_thread(owner.paste)
        if outcome.decision != "ALLOW":
            self.notify(outcome.reason, severity="warning")
            return
        try:
            if mime.startswith("image/"):
                prompt.insert(self._image_attachments.capture(mime, data))
                self.notify(tr("Image attached · Ctrl+Shift+P reviews attachments"))
            else:
                from textual.events import Paste
                await prompt._on_paste(Paste(data.decode("utf-8")))
        except (ValueError, UnicodeError):
            self.notify(tr("Clipboard content could not be attached"), severity="warning")
        prompt.focus()

    def action_open_copy_menu(self) -> None:
        """Keyboard door to the copy menu: the same choices as a double click."""
        from textual.screen import ModalScreen
        from isycode.tui_copy import CopyTextArea, open_copy_menu
        from isycode.tui_widgets import SelectableText
        widget = self.focused
        if isinstance(widget, CopyTextArea):
            open_copy_menu(widget, widget.text, widget.selected_text)
            return
        if isinstance(self.screen, ModalScreen):
            return
        if isinstance(widget, SelectableText):
            container = next(
                (parent for parent in widget.ancestors
                 if isinstance(parent, (ExpandableBox, CommandOutputCard))), None)
            whole = container.copy_text() if container is not None else widget._selection_plain
            open_copy_menu(widget, whole, remembered=False)
            return
        self._append("  " + tr("Focus a message or a preview, then press Copy."), MUTED)

    async def _request_clipboard_copy(self, text: str, source: str) -> None:
        authority = WorkspaceAuthority(self._workspace_root)
        grant = authority.effective_policy().get('grants', {}).get('clipboard.copy', {})
        if not displayed_on('clipboard.copy', grant, CLIPBOARD_TARGET in grant.get('targets', ())):
            if not await self._await_screen(ConfirmScreen(
                    'Allow copying in this workspace?',
                    'Copies text or paths you select to the OS clipboard. Other applications may read it. '
                    'The model receives no clipboard tool; copied contents are not written to the journal.',
                    'Allow copy',
                    owner='workspace authority',
                    scope='clipboard.copy',
                    duration='persistent workspace grant',
                    not_granted='no writes, no commands, no secrets')):
                return
            authority.set_grant('clipboard.copy', enabled=True, targets=[CLIPBOARD_TARGET])
        self._copy_through_owner(text, source)

    def _copy_through_owner(self, text: str, source: str) -> None:
        try:
            key_field = self.query_one("#provider-key-input", Input)
        except Exception:  # noqa: BLE001 - the field only exists in the main screen
            key_field = None
        if key_field is not None and self.focused is key_field:
            self.notify_semantic(tr("API keys are never copied."), kind="warning")
            return
        try:
            owner = ClipboardOwner(self._workspace_root, WorkspaceAuthority(self._workspace_root))
            outcome = owner.copy(text, source=source,
                                 terminal_write=super().copy_to_clipboard)
        except (WorkspaceAuthorityError, OSError, ValueError):
            self.notify_semantic(tr("Copy failed · Workspace Authority is unavailable."), kind="denied")
            return
        if outcome.decision == "ALLOW":
            where = ("terminal clipboard" if outcome.text == "terminal"
                     else f"clipboard via {outcome.text}")
            if outcome.text == 'terminal':
                self.notify_semantic(tr("Copy request sent to terminal. If paste stays empty, install wl-clipboard (Wayland) or xclip (X11); some terminals ignore OSC 52."), kind="info", timeout=8)
            else:
                self.notify_semantic(tr("Copied {len} characters to the {where}.", len=len(text), where=where), kind="success", timeout=2.5)
        elif "grant" in outcome.reason:
            self.notify_semantic(tr("Copying is off for this workspace · turn on “Copy selected text” in Settings → Authority."), kind="denied", timeout=5)
        else:
            self.notify_semantic(tr("Nothing copied · {value}", value=outcome.reason[:120]), kind="denied")

    def _save_draft(self) -> None:
        if not self._sessions_enabled() or (not self._active_chat_session_id and not self._draft_text
                                            and not self._tool_history and not self._usage.requests):
            return
        if self._session_is_diverged(self._active_chat_session_id):
            return  # read-only towards the saved conversation until the user chooses
        serialized = json.dumps(self._session_state(), sort_keys=True)
        lane = self._active_lane()
        if (self._active_chat_session_id
                and getattr(lane, "persisted_state_snapshot", None) == serialized):
            return
        try:
            outcome, sid = self._chat_session_owner.manage(
                "state", self._active_chat_session_id, serialized)
            if self._session_is_diverged(self._active_chat_session_id):
                self._session_diverged_found(self._active_chat_session_id)
                return
            if outcome.decision == "ALLOW":
                self._active_chat_session_id = sid
                self._active_lane().persisted_state_snapshot = serialized
            else:
                self._set_activity(tr("Draft not saved · {value}", value=outcome.reason[:100]), YELLOW)
        except (OSError, ValueError):
            self._set_activity(tr("Draft not saved · private state unavailable"), YELLOW)

    # Typed by hand in _accept_prompt before the plugin registry sees them.
    # /model stays out of the registry on purpose (tests pin route("/model") is
    # None); the alias is resolved here so it never reaches the chat as text.
    SLASH_ALIASES = {"/model": "/models"}

    @staticmethod
    def _view_command_handlers() -> frozenset:
        """Built-in handlers allowed while a turn streams without interrupting it."""
        from isycode.tui_app_menu import (
            _accounts_cmd, _audit_cmd, _cases_cmd, _check_cmd, _clear_cmd,
            _context_cmd, _copy_cmd, _diff_cmd, _doctor_cmd, _exit_cmd, _git_cmd,
            _gus_cmd, _harness_cmd, _help_cmd, _hive_cmd, _idea_cmd,
            _ishyp_cmd, _isymem_cmd, _keys_cmd, _log_cmd, _mcp_cmd,
            _models_cmd, _msg_cmd, _new_cmd, _permissions_cmd,
            _providers_cmd, _quota_cmd, _readme_cmd, _rtk_cmd,
            _session_cmd, _sessions_cmd, _settings_cmd, _skills_cmd,
            _usage_cmd,
        )
        return frozenset({
            _accounts_cmd, _audit_cmd, _cases_cmd, _check_cmd, _clear_cmd,
            _context_cmd, _copy_cmd, _diff_cmd, _doctor_cmd, _exit_cmd, _git_cmd,
            _gus_cmd, _harness_cmd, _help_cmd, _hive_cmd, _idea_cmd,
            _ishyp_cmd, _isymem_cmd, _keys_cmd, _log_cmd, _mcp_cmd,
            _models_cmd, _msg_cmd, _new_cmd, _permissions_cmd,
            _providers_cmd, _quota_cmd, _readme_cmd, _rtk_cmd,
            _session_cmd, _sessions_cmd, _settings_cmd, _skills_cmd,
            _usage_cmd,
        })

    def _can_run_while_busy(self, cmd, arg: str) -> bool:
        """True when a slash command can open its UI or report status mid-turn."""
        if cmd is None or cmd.handler not in self._view_command_handlers():
            return False
        from isycode.tui_app_menu import _gus_cmd, _sessions_cmd
        if cmd.handler is _gus_cmd:
            head = arg.strip().split(maxsplit=1)[:1]
            if head in (["branch"], ["seal"]):
                return False
        if cmd.handler is _sessions_cmd:
            op = arg.strip().partition(" ")[0].casefold()
            if op == "delete":
                return False
        return True

    def _launch_live_slash_command(self, cmd, arg: str) -> asyncio.Task:
        """Run a non-interrupting slash command alongside a streaming turn."""
        lane = self._foreground_lane()
        task = self._pin_task(cmd.handler(self, arg), lane)
        tasks = getattr(self, "_live_command_tasks", None)
        if tasks is None:
            tasks = set()
            self._live_command_tasks = tasks
        tasks.add(task)

        def _done(done_task: asyncio.Task) -> None:
            tasks.discard(done_task)
            try:
                exc = done_task.exception()
            except asyncio.CancelledError:
                exc = None
            if exc is not None:
                from isycode.crash_log import write_crash_log
                crash_path = write_crash_log(exc, context=f"slash:{cmd.name}")
                if not getattr(self, "_shutting_down", False):
                    self._append(
                        "  " + tr("/{name} failed ({kind}).", name=cmd.name, kind=type(exc).__name__),
                        RED,
                    )
                    if crash_path is not None:
                        self._append(
                            "  " + tr("Crash traceback saved · {path}", path=str(crash_path)),
                            MUTED,
                        )
            if (lane is self._foreground_lane()
                    and lane.loop_task is not None and not lane.loop_task.done()):
                self._sync_visible_activity(lane)

        task.add_done_callback(_done)
        return task

    def _is_slash_command_input(self, text: str) -> bool:
        """True for slash commands, False for absolute filesystem paths like /home/user/..."""
        if not text.startswith("/"):
            return False
        first = text.split(None, 1)[0]
        cmd = first.lower()
        if cmd in {"/steer", "/queue", "/msg", "/idea", "/ideas", "/backlog",
                   "/clear", "/new", "/retry", "/resume", "/exit", "/quit",
                   "/settings", "/model"}:
            return True
        if self._plugins.route(text)[1] is not None:
            return True
        if "/" in first[1:] or Path(first).exists():
            return False
        return True

    def _accept_prompt(self, prompt, raw_text: str) -> None:
        self._disarm_quit_confirm()
        if isinstance(prompt, PromptArea) and hasattr(prompt, "pasted_text"):
            raw_text = prompt.pasted_text.expand(raw_text)
        text = raw_text.strip()
        if not text:
            self._promote_queued_message()
            return
        try:
            self._image_attachments.prepare([{"role": "user", "content": text}], selected_provider_name(), resolved_chat_model(selected_provider_name()))
        except ValueError as exc:
            self.notify(str(exc), severity="warning")
            return
        if text == "/ideas":
            prompt.load_text("") if isinstance(prompt, PromptArea) else setattr(prompt, "value", "")
            self.push_screen(IdeaBacklogScreen(self))
            return
        if text in {"/queue", "/queue clear"}:
            prompt.load_text("") if isinstance(prompt, PromptArea) else setattr(prompt, "value", "")
            if text == "/queue clear":
                self._queued_messages.clear()
                self._paint_queued_messages()
                self.notify(tr("Pending messages cleared"))
            else:
                self.push_screen(QueuedMessagesScreen(self))
            return
        if text == "/msg" or text.startswith("/msg "):
            prompt.load_text("") if isinstance(prompt, PromptArea) else setattr(prompt, "value", "")
            self.run_worker(self._deliver_session_message(text), group="session-message", exit_on_error=False)
            return
        # A standalone permission command is local, even when typed as a
        # steer. Never forward it to the model or interrupt the active request.
        # Other steer text must not be interpreted as slash commands.
        if text.startswith("/steer "):
            instruction = text.removeprefix("/steer ").strip()
            if instruction.partition(" ")[0] == "/permissions":
                text = instruction
        # /model is the alias of /models; resolve it before anything routes it.
        first, _, rest = text.partition(" ")
        alias = self.SLASH_ALIASES.get(first.lower())
        if alias is not None:
            text = alias + (" " + rest if rest else "")
        # Built-in view, inspection, settings, modal, and permission commands
        # run even while a turn is streaming without interrupting it: they open
        # their screen or report status while the running lane continues in the
        # background. Workspace/turn-mutating commands (/undo, /commit, /run,
        # /compact, /plan, /retry, /resume, /gus seal/branch, /sessions delete)
        # still wait so they never race the active turn.
        _plugin, cmd, arg = self._plugins.route(text)
        if (cmd is None and not self._is_slash_command_input(text)
                and self._ishyp_dashboard_active()):
            selected = getattr(self, "_ishyp_selected_worker", None)
            runner = getattr(self, "_ishyp_runner", None)
            if selected and runner is not None and selected in runner.workers:
                prompt.load_text("") if isinstance(prompt, PromptArea) else setattr(prompt, "value", "")
                runner.send_user_message(selected, text)
                from isycode.ishyp_screen import IshypPanel
                try:
                    self.query_one("#ishyp-stage").query_one(IshypPanel).repaint()
                except (NoMatches, NoScreen):
                    pass
                return
        if (self._loop_task and not self._loop_task.done()
                and self._can_run_while_busy(cmd, arg)):
            prompt.load_text("") if isinstance(prompt, PromptArea) else setattr(prompt, "value", "")
            self._append(
                "  " + tr("Running /{name} while the current turn keeps going in the background.", name=cmd.name),
                MUTED,
                log_only=True,
            )
            # Not _start_operation: that would replace the running turn's
            # loop_task and its lane activity with the live command's own.
            self._launch_live_slash_command(cmd, arg)
            return
        if self._loop_task and not self._loop_task.done():
            if text.startswith("/steer "):
                instruction = text.removeprefix("/steer ").strip()
                if self._chat_turn_task is not None and not self._chat_turn_task.done():
                    from isycode.reasoning_options import steering_support
                    provider, model = self._steering_target()
                    if steering_support(provider, model) is False:
                        self._queue_steer_warning()
                        return
                    if len(self._pending_steering) >= 8:
                        self._append(tr("Too many pending messages. Your draft is safe."), YELLOW)
                        return
                    self._pending_steering.append(instruction)
                    self._steering_try_active = True
                    prompt.load_text("") if isinstance(prompt, PromptArea) else setattr(prompt, "value", "")
                    self._mount_user_turn(instruction, pending=True)
                    request = self._chat_request_task
                    if request is not None and not request.done():
                        request.cancel()
                    return
                text = instruction
            if not self._is_slash_command_input(text):
                if not text:
                    return
                if len(self._queued_messages) >= 8:
                    self.notify(tr("Message queue is full; draft kept"), severity="warning")
                    return
                from isycode.conversation_lane import TurnFollowup
                self._queued_messages.append(TurnFollowup(text))
                self._paint_queued_messages()
                prompt.load_text("") if isinstance(prompt, PromptArea) else setattr(prompt, "value", "")
                return
            self._append("  " + tr("Still working. Your message remains in the composer; send it again when ready."), YELLOW)
            return
        if text.startswith("/steer "):
            text = text.removeprefix("/steer ").strip()
        if isinstance(prompt, PromptArea):
            prompt.load_text("")
        else:
            prompt.value = ""
        if (not (cmd and cmd.name == "feedback")
                and (not self._prompt_history or self._prompt_history[-1] != text)):
            self._prompt_history.append(text)
            self._prompt_history = self._prompt_history[-200:]
        self._prompt_history_idx = -1
        self._prompt_history_draft = ""
        self._session_soft_context_limits: dict[tuple[str, str], int] = {}
        self._tokens_per_char_by_model: dict[tuple[str, str], tuple[float, int]] = {}
        self._last_request_chars: int | None = None
        self._last_output_tokens: int = 0
        self._last_usage_model: tuple[str, str] | None = None
        self._last_terminal_title: str = ""
        self._clear_pending_plan()
        plugin, cmd, arg = self._plugins.route(text)
        self._pending_user_sent_at = datetime.now().astimezone().isoformat(timespec="seconds")
        if cmd is None:
            self._mount_user_turn(text, self._pending_user_sent_at)
        if cmd is not None:
            label = "Planning · IsyMotron" if cmd.name == "plan" else f"Running /{cmd.name}"
            self._start_operation(cmd.handler(self, arg), label)
        elif self._is_slash_command_input(text):
            self._start_operation(self._run_custom_command(text), "Chat · working")
        else:
            self._start_operation(self._run_chat(text), "Chat · working")

    def _append_startup(self, text: str, color: str = TEXT) -> None:
        """Keep startup notices beneath the welcome art without archiving it."""
        self._append(text, color, startup=True)
        if self.is_mounted:
            # The notice takes rows from the picture above it once it is laid out.
            self.call_after_refresh(self._paint_idle)

    def _mount_user_turn(self, text: str, sent_at: str | None = None, *, pending=False) -> None:
        """Keep delivery state separate from the user's words and copied text."""
        state = {} if pending else None
        self._active_lane().lines.append(("pending_user", text, state) if pending else ("user", text, sent_at))
        record = getattr(self, "_record_conversation_files", None)
        if callable(record):
            record(text)
        if not self._lane_on_screen():
            return
        self._dismiss_idle()
        chat = self.query_one(ChatArea)
        if clock_label(sent_at):
            chat.mount(Static(Text(clock_label(sent_at), style=MUTED), classes="message-clock"))
        chat.mount(self._user_card(text, state))
        chat.follow_tail()

    def _open_user_defaults_menu(self) -> None:
        try:
            defaults = UserDefaultsStore().load()
        except (OSError, ValueError, json.JSONDecodeError):
            defaults = {"new_workspace": "ask", "default_role": None}
        provider_name = selected_provider_name()
        provider = PRESETS.get(provider_name, {})
        from isycode.model_presentation import model_display_name
        model_name = model_display_name(resolved_chat_model(provider_name))
        entries = [
            self._entry("These personal defaults follow you between workspaces.", "info"),
            self._entry("Access stays separate for each workspace; these defaults never turn on permissions.", "info"),
            self._entry(
                tr("Default model · {provider} · {model}",
                   provider=provider.get('label', provider_name), model=model_name),
                "info", "", tr("Change it from Providers; model selection is already saved globally."),
                translate=False),
        ]
        role = defaults.get("default_role")
        entries.append(self._entry(
            tr("Default role · {name}", name=role['name']) if role else tr("Default role · none"),
            "info", "", tr("Role guidance is global preference only; it never grants permissions."),
            translate=False))
        if self._active_role:
            entries.append(self._entry(
                tr("Use current role ({name}) as my default", name=self._active_role['name']),
                "user_default_role_save", "", translate=False))
        if role:
            entries.append(self._entry("Clear my default role", "user_default_role_clear", ""))
        new_workspace = defaults.get("new_workspace", "ask")
        choices = (
            ("ask", "Ask me when I open a new folder"),
            ("temporary", "Always use temporary mode for new folders"),
            ("recurring", "Make new folders recurring by default"),
        )
        entries.extend(self._entry(
            ("● " if new_workspace == value else "○ ") + tr(label),
            "user_default_workspace", value,
            (tr("A recurring workspace gets an empty .isyroot marker when first opened. This identifies the workspace; it does not grant file access. Home, its parents, temp and mount points still ask first."))
            if value == "recurring" else tr("Applies only when this folder has no saved choice yet."),
            translate=False)
            for value, label in choices)
        new_mode = defaults.get("new_workspace_mode", "ask")
        mode_choices = (
            ("ask", "Ask me which mode a new folder uses"),
            ("classic", "Start new folders in Classic · Ready To Use"),
            ("security", "Start new folders in Security · everything off until I allow it"),
        )
        entries.extend(self._entry(
            ("● " if new_mode == value else "○ ") + tr(label), "user_default_mode", value,
            tr("Applies only to folders opened for the first time; each workspace keeps its own mode and you can switch it in Settings → Authority."),
            translate=False)
            for value, label in mode_choices)
        entries.append(self._entry(tr("Back to Settings"), "settings_back", ""))
        if self._menu_mode != "user_defaults":
            self._menu_stack.append((self._menu_mode, self._menu_title, self._menu_entries))
        self._render_menu("user_defaults", "Settings · My defaults", entries)

    def _root_source_label(self) -> str:
        source = ".isyroot" if self._workspace_identity.workspace_root_source == "isyroot" else "Fallback"
        broad = " · Broad Shared Root" if self._shared_root_warning() else ""
        mode = {"classic": "Classic", "flow": "Flow"}.get(self._workspace_mode(), "Security")
        return f"Root Source · {source}{broad} · {mode} Mode"

    async def _load_context_file(self, relative_path: str, *, refresh: bool = False) -> bool:
        """Load one selected workspace document through the read owner and receipt."""
        previous = self._agent_context if (self._agent_context or {}).get("path") == relative_path else None
        self._agent_context = None
        owner = LocalWorkspaceReadOwner(self._workspace_root, WorkspaceAuthority(self._workspace_root))
        outcome = await asyncio.to_thread(owner.execute, "workspace.context.inject", {"path": relative_path})
        text = read_result_text(outcome.text) if outcome.decision == "ALLOW" else ""
        if text and outcome.receipt is not None:
            self._agent_context = {"path": relative_path, "text": text,
                                   "receipt_id": outcome.receipt.receipt_id, "verification": "PASS"}
            if not refresh or previous is None:
                self._append("  " + tr("Context loaded · {relative_path} · owned read; no permissions changed.", relative_path=relative_path), MUTED)
            elif previous.get("text") != text:
                self._append("  " + tr("Context updated · {relative_path} changed; this turn uses the new text.", relative_path=relative_path), MUTED)
        else:
            self._append("  " + tr("Context not loaded · {value}", value=outcome.reason[:160]), YELLOW)
        if self._lane_on_screen():
            self.query_one("#context-button", Button).label = self._context_button_label()
        self._paint_workspace_onboarding_rail()
        return self._agent_context is not None

























    # ── /plan (IsyMotron plugin) ─────────────────────────────────


    # ── Contextual demo-plan approval ────────────────────────────








import isycode.tui_composer as _split_tui_composer
import isycode.tui_screens_sessions as _split_tui_screens_sessions
_split_tui_composer.TUIApp = TUIApp
_split_tui_screens_sessions.TUIApp = TUIApp

class _ClosedStderr:
    """Threads created under Textual's stderr redirect may outlive the app."""

    def _print(self, text: str, stderr: bool = True) -> None:
        if sys.__stderr__ is not None:
            sys.__stderr__.write(text)

    def _flush(self, stderr: bool = True) -> None:
        if sys.__stderr__ is not None:
            sys.__stderr__.flush()


def _release_textual_references(app: TUIApp) -> None:
    # Textual 8 caches a bound method across all apps. Its keys keep each
    # widget's line cache and rendered strips alive after the widget is gone.
    # Only invalidate derived styles, never mutate another app's widgets.
    try:
        from textual._styles_cache import StylesCache
    except ImportError:
        pass
    else:
        clear = getattr(getattr(StylesCache, "get_inner_outer", None), "cache_clear", None)
        if callable(clear):
            clear()
    # Python Thread stores the redirected stream at construction. Detach only
    # this retiring capture, leaving sys.stderr and the threads themselves alone.
    capture = getattr(app, "_capture_stderr", None)
    if getattr(capture, "app", None) is app:
        capture.app = _ClosedStderr()


def main():
    app = TUIApp()
    app.run()


if __name__ == "__main__":
    main()
