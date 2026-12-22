"""Chat transcript widgets for the ISyCode TUI.

Moved verbatim from tui.py. isycode.tui re-exports these names.
"""
from __future__ import annotations

from textual.binding import Binding
from textual.widgets import (
    Button,
    Collapsible,
    Input,
    OptionList,
    Static,
    Tree,
)
from textual.events import Click
from textual.css.query import NoMatches
from textual.dom import NoScreen
from textual.widgets._collapsible import CollapsibleTitle
from textual.widgets.tree import TreeNode
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from pathlib import Path
from textual.scrollbar import ScrollBar
from rich.style import Style
from rich.text import Text
from textual.widget import Widget
import re
import time as _time
from rich.cells import cell_len
import inspect
from isycode.tui_theme import (
    MUTED,
    TEXT,
    _fit_cells,
    _elapsed_label,
    _semantic_box_title,
    CYAN,
    plain_text,
    static_content,
)
from isycode.localization import tr
from isycode.sidebar_files import parse_local_file_link
from isycode.tui_copy import (
    CopyTextArea,
    extract_range,
    exact_selected_text,
    open_copy_menu,
    selectable_markdown,
    remember_copy_selection,
)
from rich.markdown import Markdown as RichMarkdown
from isycode.terminal_links import semantic_plain

SPINNER_FRAMES = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")
SPINNER_FRAMES_ASCII = ("|", "/", "-", "\\")



_MD_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_MD_LINE_MARK = re.compile(r"(?m)^\s{0,3}(?:#{1,6}\s+|>\s?|[-*+]\s+)")
_MD_EMPHASIS = re.compile(r"(\*\*|__|`+|~~)")


def _plain_preview(text: str) -> str:
    """One readable line for a collapsed card: no headings, bullets, bold or code marks."""
    text = _MD_LINK.sub(r"\1", text)
    text = _MD_LINE_MARK.sub("", text)
    text = _MD_EMPHASIS.sub("", text)
    return " ".join(text.split())


def activate_on_second_click(host, event, key) -> bool:
    """Return whether this click should open a row that is already selected.

    The first click only arms that row. Textual click chains can also span
    different widgets, so event.chain alone must never activate a newly
    selected row. A later click on that same row opens it.
    """
    if getattr(host, "_activate_key", None) == key:
        host._activate_key = None
        return True
    host._activate_key = key
    return False


class PreviewOptionList(OptionList):
    """Show option detail on one click and select only on a second click."""

    def watch_highlighted(self, highlighted: int | None) -> None:
        # Keep the preview in the same turn as the highlight. The bubbled
        # OptionHighlighted message can otherwise arrive after a repaint (or
        # after a test's single pause), leaving the previous provider's detail
        # visible beside the newly highlighted row.
        if self.id == "action-list" and highlighted is not None:
            try:
                self.app._show_menu_detail(highlighted)
            except (AttributeError, NoMatches, NoScreen):
                # The app or its menu may be tearing down while a reactive
                # highlight is being delivered.
                pass
        super().watch_highlighted(highlighted)

    async def _on_click(self, event: Click) -> None:
        option_index = event.style.meta.get("option")
        if (option_index is None or option_index < 0 or option_index >= len(self._options)
                or self._options[option_index].disabled):
            return
        prevent_default = getattr(event, "prevent_default", None)
        if prevent_default is not None:
            prevent_default()
        self.highlighted = option_index
        if activate_on_second_click(self, event, option_index):
            self.action_select()


def workspace_mode_name(app) -> str:
    """Classic, Flow or Security for the open workspace; Security when unknown."""
    workspace_mode = getattr(app, "_workspace_mode", None)
    if callable(workspace_mode):
        try:
            return {"classic": "Classic", "flow": "Flow"}.get(workspace_mode(), "Security")
        except Exception:
            pass
    return "Security"


def workspace_mode_chip(app) -> str:
    mode = workspace_mode_name(app)
    if mode == "Flow" and hasattr(app, "_flow_full_access") and app._flow_full_access(app._foreground_lane()):
        return ("[F] " if getattr(app, "_ascii_only", False) else "◇ ") + tr("Flow · Full")
    if getattr(app, "_ascii_only", False):
        return f"{'[C]' if mode == 'Classic' else '[F]' if mode == 'Flow' else '[S]'} {mode}"
    return f"◇ {mode}"


class RailHeader(Static):
    """Wordmark and launch folder at the top of the workspace rail."""

    WORDMARK = ":3_ ISYCODE"

    def paint(self) -> None:
        identity = getattr(self.app, "_workspace_identity", None)
        path = str(identity.launch_dir if identity else Path.cwd().resolve())
        self.tooltip = path
        header = Text(self.WORDMARK, style="bold #e94560")
        width = self.content_size.width
        if width:
            # Two spaces separate the wordmark from the path; keep the folder's tail.
            available = width - cell_len(self.WORDMARK) - 2
            if cell_len(path) > available:
                tail = path
                while tail and cell_len(tail) > available - 1:
                    tail = tail[1:]
                path = "…" + tail if available > 1 else ""
        if path:
            header.append(f"  {path}", style=MUTED)
        self.update(header)

    def on_resize(self, event) -> None:
        if self.is_mounted and getattr(self, "app", None) and self.app.is_mounted:
            self.paint()


class ActivityStatus(Static):
    """Repaint the cat after this widget receives its final resized geometry."""

    def on_resize(self, event) -> None:
        if self.is_mounted and self.app.is_mounted:
            self.app._refresh_activity()


class IdleBoard(Static):
    """Animate only the visible welcome scene. History keeps the still frame."""

    _painted_width = 0
    _painted_rows = 0
    _scene_timer = None
    _scene_frame = 0
    _scene_grid = None
    _scene_strips = ()
    _scene_image = 0  # 0 while the scene is made of cells

    def on_mount(self) -> None:
        self.styles.height = "auto"
        self._painted_width = 0
        self._painted_rows = 0

    def on_show(self) -> None:
        from isycode.startup_art import FRAME_SECONDS
        if (self._scene_timer is None and not self.app.is_headless
                and not self.has_class("startup-archived")):
            self._scene_timer = self.set_interval(FRAME_SECONDS, self._advance_scene)

    def _stop_scene(self) -> None:
        if self._scene_timer is not None:
            self._scene_timer.stop()
            self._scene_timer = None
        self._drop_scene()
        self._scene_grid = None

    def _drop_scene(self) -> None:
        self._scene_strips = ()
        if self._scene_image:
            from isycode.startup_picture import forget
            self._scene_image = 0
            self._to_terminal(forget())

    def _to_terminal(self, data: str) -> None:
        driver = getattr(self.app, "_driver", None)
        if driver is not None:
            driver.write(data)

    def on_hide(self) -> None:
        self._stop_scene()

    def on_unmount(self) -> None:
        self._stop_scene()

    def _visible_grid(self):
        from isycode.startup_art import uses_picture
        if (not self.is_mounted or not self.display or self.has_class("startup-archived")
                or self.has_class("modal-covered") or self.app.screen is not self.screen
                or getattr(self.app, "_reduced_motion", False) and not uses_picture()
                or self._painted_width != self.content_size.width):
            return None
        grid = self._painted_width, self._painted_rows
        return grid if self.app._idle_shows_landscape(*grid) else None

    async def _advance_scene(self) -> None:
        import asyncio

        from isycode.startup_art import (
            LOOP_FRAMES,
            animation_strips,
            picture_strips,
            scene_changes,
            uses_picture,
        )
        from isycode.startup_picture import IMAGES

        grid = self._visible_grid()
        if grid is None:
            if self._scene_strips:
                self._drop_scene()
                self.refresh()
            if self.has_class("startup-archived"):
                self._stop_scene()
            return
        picture = uses_picture()
        still = bool(getattr(self.app, "_reduced_motion", False))
        drawn = self._scene_strips and self._scene_grid == grid and picture == bool(self._scene_image)
        # A window nobody is typing in keeps its last frame.
        if drawn and (not self.app.app_focus or still and not self._scene_frame):
            return
        index = 0 if still else (self._scene_frame + 1) % LOOP_FRAMES
        image, data, painted = 0, "", None
        if picture:
            image = IMAGES[self._scene_image == IMAGES[0]]
            data, painted = await asyncio.to_thread(picture_strips, *grid, index, image) or ("", None)
        if painted is None:
            image = 0
            painted = await asyncio.to_thread(animation_strips, *grid, index)
        if grid == self._visible_grid():
            previous = self._scene_strips if self._scene_grid == grid else ()
            if self._scene_image and not image:
                self._drop_scene()
            if data:
                self._to_terminal(data)
            self._scene_grid = grid
            self._scene_frame = index
            self._scene_strips = painted
            self._scene_image = image
            dirty = tuple(scene_changes(previous, painted, grid[0]))
            if dirty:
                self.refresh(*dirty)

    def render_line(self, y):
        if 0 <= y < len(self._scene_strips) and self._scene_grid == self._visible_grid():
            return self._scene_strips[y].simplify()
        return super().render_line(y)

    def on_resize(self, event) -> None:
        width = self.content_size.width
        archived = self.has_class("startup-archived")
        rows = (self._painted_rows if archived and self._painted_width
                else self.app._landscape_row_budget())
        if width and (width, rows) != (self._painted_width, self._painted_rows):
            # Painting inside the resize pass leaves the old height in the layout;
            # paint once that pass is over so the board is measured again.
            self.call_after_refresh(self.app._paint_idle, archived)


class BoxTitle(CollapsibleTitle, inherit_bindings=False):
    BINDINGS = [
        Binding("space", "toggle_collapsible", "Expand / collapse", show=False),
        Binding("enter", "activate_box", "Open box", show=False),
    ]

    def action_toggle_collapsible(self) -> None:
        if isinstance(self.parent, ExpandableBox):
            self.parent.action_toggle_box()

    def action_activate_box(self) -> None:
        """Enter opens a collapsed box; Space remains the cycle/toggle gesture."""
        parent = self.parent
        if isinstance(parent, ExpandableBox) and (parent.in_rail() or parent.collapsed):
            parent.action_toggle_box()

    def on_mouse_down(self, event):
        if isinstance(self.parent, ExpandableBox):
            remember_copy_selection(self.parent)

    async def _on_click(self, event) -> None:
        # prevent_default skips CollapsibleTitle._on_click. Textual runs every
        # handler in the class chain, and that base handler would toggle again.
        event.prevent_default()
        event.stop()
        self.focus(scroll_visible=False)
        parent = self.parent
        if not isinstance(parent, ExpandableBox):
            return
        if parent.in_rail():
            # A sidebar section is an option, not a text box: a click (or the
            # first click of a double-click) opens or closes it. Its text is
            # copied by selecting it, never through the copy menu.
            if event.chain == 1:
                parent.action_toggle_box()
        elif event.chain == 1:
            self._click_restore_state = (
                parent.collapsed, getattr(parent, "_expanded", None))
            parent.action_toggle_box()
        elif event.chain == 2:
            previous = getattr(self, "_click_restore_state", None)
            if previous is not None:
                parent.collapsed = previous[0]
                if previous[1] is not None:
                    parent._expanded = previous[1]
                if hasattr(parent, "_paint_preview"):
                    parent._paint_preview()
                self._click_restore_state = None
            open_copy_menu(parent, parent.copy_text())


class ExpandableBox(Collapsible, inherit_bindings=False):
    """Local keyboard expansion, shared by chat cards and sidebar sections."""

    can_focus = True
    BINDINGS = [Binding("space", "toggle_box", "Expand / collapse", show=False)]
    DEFAULT_CSS = """
    ExpandableBox { border-bottom: solid #414650; border-subtitle-align: right; }
    ExpandableBox:focus-within { border-bottom: solid #bb8cff; }
    ExpandableBox CollapsibleTitle { width: 1fr; }
    """

    def __init__(self, *children, **kwargs) -> None:
        self._marquee_internal = False
        self._marquee_base_title = kwargs.get("title", "")
        self._marquee_enabled = False
        self._marquee_offset = 0
        self._marquee_direction = 1
        self._marquee_timer = None
        super().__init__(*children, **kwargs)
        self._title = BoxTitle(label=_semantic_box_title(self.title), collapsed_symbol=self._title.collapsed_symbol,
                               expanded_symbol=self._title.expanded_symbol, collapsed=self.collapsed)

    def on_mount(self) -> None:
        self._marquee_enabled = bool(getattr(self.app, "_compact_marquee_default", False)) and not getattr(self.app, "_reduced_motion", False)
        if self._marquee_enabled:
            self._marquee_timer = self.set_interval(0.18, self._marquee_tick)

    def on_unmount(self) -> None:
        if self._marquee_timer is not None:
            self._marquee_timer.stop()
            self._marquee_timer = None

    def _watch_title(self, title: str) -> None:
        if not getattr(self, "_marquee_internal", False):
            self._marquee_base_title = title
        self._title.label = _semantic_box_title(title)

    def _compact_preview(self) -> str:
        if hasattr(self, "_full_text"):
            return _plain_preview(self._full_text[:500])
        return " ".join(" ".join(plain_text(widget).split()) for widget in self.query(Static)
                        if not isinstance(widget, CollapsibleTitle))

    def toggle_marquee(self) -> None:
        self._marquee_enabled = not self._marquee_enabled and not getattr(self.app, "_reduced_motion", False)
        self._marquee_offset = 0
        self._marquee_direction = 1
        if self._marquee_timer is not None:
            self._marquee_timer.stop()
            self._marquee_timer = None
        if self._marquee_enabled and self.is_mounted:
            self._marquee_timer = self.set_interval(0.18, self._marquee_tick)
        if not self._marquee_enabled:
            if hasattr(self, "_paint_preview"):
                self._paint_preview()
            else:
                self._set_marquee_title(self._marquee_base_title)
        self._marquee_tick()

    def _set_marquee_title(self, title: str) -> None:
        self._marquee_internal = True
        try:
            self.title = title
        finally:
            self._marquee_internal = False

    def _marquee_tick(self) -> None:
        if not self._marquee_enabled or not self.collapsed or getattr(self, "_streaming", False):
            return
        preview = self._compact_preview()
        base = getattr(self, "_base_title", self._marquee_base_title)
        budget = self.content_size.width - cell_len(base) - 9
        if not preview or budget < 1 or "Running" in base:
            return
        maximum = max(0, len(preview) - budget)
        self._marquee_offset = min(maximum, max(0, self._marquee_offset))
        shown = _fit_cells(preview[self._marquee_offset:], budget)
        self._set_marquee_title(base + "     " + shown)
        if maximum:
            if self._marquee_offset >= maximum:
                self._marquee_direction = -1
            elif self._marquee_offset == 0:
                self._marquee_direction = 1
            self._marquee_offset += self._marquee_direction

    def _watch_collapsed(self, collapsed: bool) -> None:
        if collapsed and (self.has_focus_within or self.has_focus):
            self.focus(scroll_visible=False)
        super()._watch_collapsed(collapsed)
        if not collapsed and not hasattr(self, "_full_text"):
            self._set_marquee_title(self._marquee_base_title)
        self._paint_expand_hint()


    def on_descendant_focus(self, event) -> None:
        self._paint_expand_hint()
        if hasattr(self, "_paint_preview"):
            self._paint_preview()

    def on_descendant_blur(self, event) -> None:
        self.call_after_refresh(self._paint_expand_hint)
        if hasattr(self, "_paint_preview"):
            self.call_after_refresh(self._paint_preview)

    def on_focus(self) -> None:
        self._paint_expand_hint()
        if hasattr(self, "_paint_preview"):
            self._paint_preview()

    def on_blur(self) -> None:
        self.on_focus()

    def _paint_expand_hint(self) -> None:
        hint = ("Click or Space expand / collapse" if self.in_rail()
                else "Space expand / collapse · double-click copy")
        self.border_subtitle = Text(tr(hint), style=MUTED) if self.has_focus or self.has_focus_within else ""

    def copy_text(self) -> str:
        if hasattr(self, "_full_text"):
            return self._full_text
        return "\n".join(widget.selection_text for widget in self.query(SelectableText)) or "\n".join(
            plain_text(widget) for widget in self.query(Static) if not isinstance(widget, CollapsibleTitle))

    def action_toggle_box(self) -> None:
        self.collapsed = not self.collapsed

    def in_rail(self) -> bool:
        """Whether this box is a sidebar section rather than a chat text box."""
        return any(isinstance(node, SidePanel) for node in self.ancestors)

    def on_mouse_down(self, event):
        if event.widget is self:
            remember_copy_selection(self)

    def on_click(self, event) -> None:
        if event.widget is not self:
            return
        self.focus(scroll_visible=False)
        if event.chain == 2 and not self.in_rail():
            event.prevent_default()
            event.stop()
            open_copy_menu(self, self.copy_text())


# Keep native Collapsible composition and messages; unify our existing boxes.
Collapsible = ExpandableBox


class ActivateTree(Tree):
    """One click selects a node. A second click on that node (double-click) or Enter opens it."""

    async def _on_click(self, event: Click) -> None:
        async with self.lock:
            meta = event.style.meta
            if "line" not in meta:
                return
            event.prevent_default()
            event.stop()
            line = meta["line"]
            if meta.get("toggle"):
                node = self.get_node_at_line(line)
                if node is not None:
                    self._toggle_node(node)
                return
            self.focus()
            self.cursor_line = line
            node = self.get_node_at_line(line)
            if node is not None:
                if activate_on_second_click(self, event, line):
                    await self._activate_node(node)

    async def action_select_cursor(self) -> None:
        if self.cursor_node is not None:
            await self._activate_node(self.cursor_node)

    async def _activate_node(self, node: TreeNode) -> None:
        data = node.data
        if isinstance(data, dict) and data.get("kind") != "directory":
            uri = data.get("path")
            if isinstance(uri, str):
                preview_fn = getattr(self.app, "_preview_file", None)
                if callable(preview_fn):
                    self.app.run_worker(preview_fn(uri, modal=True), group="file-preview")
                    return
        self.select_node(node)


def _rail_file_button(label: str, *, fit: bool = False, **kwargs) -> Button:
    """A Files-view action; a ``fit`` one is exactly as wide as its label.

    At 80×24 three actions share a 25-column rail, so the shortest label
    gives its spare cells to its neighbours.
    """
    button = Button(label, **kwargs)
    if fit:
        fit_rail_button(button, label)
    return button


def fit_rail_button(button: Button, label: str) -> None:
    button.styles.width = cell_len(label)


class SidePanel(Vertical):
    """Right rail for live integration status and the authorized file browser."""

    def compose(self) -> ComposeResult:
        yield RailHeader("", id="rail-header", classes="panel-title")
        with Horizontal(id="rail-tabs"):
            yield Button(tr("Overview"), id="show-overview")
            yield Button(tr("Files"), id="show-files")
            yield Button("+", id="rail-tab-add")
        with Horizontal(id="rail-doc-strip"):
            yield Button("‹", id="rail-tab-prev")
            yield Horizontal(id="rail-doc-tabs")
            yield Button("›", id="rail-tab-next")
        yield Button("", id="rail-identity", compact=True)
        with QuietVerticalScroll(id="overview-view"):
            with Vertical(id="rail-card"):
                with Collapsible(title=tr("IsySentinel"), id="rail-sentinel"):
                    yield Static(tr("Reading Workspace Authority and the action journal…"),
                                 id="sentinel-status", classes="rail-copy")
                with Collapsible(title=tr("MCPs"), id="rail-mcp"):
                    yield Static(tr("Tool service status has not been checked."), id="mcp-status", classes="rail-copy")
                with Collapsible(title=tr("LSPs"), id="rail-lsp"):
                    yield Static(tr("Checking installed language servers…"), id="lsp-status", classes="rail-copy")
                    yield Button(tr("Install commands"), id="lsp-install-hint", compact=True)
                    yield Static(tr(""), id="lsp-install-note", classes="rail-copy")
                with Collapsible(title=tr("Skills"), id="rail-skills"):
                    yield Static(tr("ISyCode skill catalog has not been checked."), id="skill-status", classes="rail-copy")
                    yield ActivateTree(tr("ISyCode skills"), id="skills-tree")
                    yield Static(tr(""), id="skill-detail", classes="rail-copy")
                # One section, flat rows: the title carries the summary, the body the detail.
                # The visual standard keeps Overview sections flat (no nested frames).
                with Collapsible(title=tr("Connections · not checked"), id="rail-connections", collapsed=True):
                    yield Static(tr("ISyCo Gateway"), id="rail-gateway", classes="rail-subhead")
                    yield Static(tr("Gateway status has not been checked."), id="gateway-status", classes="rail-copy")
                    yield Static(tr("Gateway MCP"), id="rail-gateway-mcp", classes="rail-subhead")
                    yield Static(tr("Tool catalog has not been checked."), id="gateway-mcp-status", classes="rail-copy")
                    yield Static(tr("Mobile Host"), id="rail-mobile", classes="rail-subhead")
                    yield Static(tr("Not started"), id="mobile-host-status", classes="rail-copy")
                    yield Static(tr("No mobile clients connected."), id="mobile-client-status", classes="rail-copy")
                    yield Static(tr("Bridge Coordination"), id="rail-bridge", classes="rail-subhead")
                    yield Static(tr("Disabled · No Bridge Handshake"), id="bridge-status", classes="rail-copy")
                    yield Button(tr("Manage integrations…"), id="rail-connections-open", compact=True)
                with Collapsible(title=tr("Workspace"), id="rail-workspace"):
                    yield Static(tr(""), id="workspace-label", classes="rail-copy")
                    yield Static(tr(""), id="workspace-launch-label", classes="rail-copy")
                    yield Static(tr(""), id="workspace-source-label", classes="rail-copy")
                    yield Static(tr(""), id="workspace-authority-label", classes="rail-copy")
                    yield Static(tr(""), id="workspace-agents-label", classes="rail-copy")
                    yield Static(tr(""), id="workspace-memory-label", classes="rail-copy")
                    yield Static(tr(""), id="workspace-ledger-label", classes="rail-copy")
                    yield Button(tr("Inspect / setup…"), id="workspace-onboarding-open", compact=True)
            yield Button(tr("Refresh integrations"), id="refresh-openisy")
            yield Button(tr("No plan pending"), id="review-plan", disabled=True)
        with Vertical(id="files-view"):
            with Vertical(id="sidebar-chooser"):
                yield Static(tr("Open in sidebar"), id="sidebar-chooser-title", classes="rail-section-label")
                yield Button(tr("+ New side chat"), id="sidebar-new-chat")
            yield Static(tr("Files {count}", count=0), id="conversation-files-header", classes="rail-section-label")
            yield OptionList(id="conversation-files-list")
            with Horizontal(id="file-controls"):
                yield _rail_file_button(tr("↑ Up"), fit=True, id="file-up")
                yield _rail_file_button(tr("Refresh", context="file rail"), id="file-refresh")
                yield _rail_file_button(tr("Folders"), id="workspace-folders")
            yield Input(placeholder=tr("Search workspace paths…"), id="file-search")
            yield ActivateTree(tr("Workspace"), id="workspace-tree")
            with Horizontal(id="file-actions"):
                yield _rail_file_button(tr("Copy path"), id="file-copy-path", disabled=True)
                yield _rail_file_button(tr("Open preview", context="file rail"),
                                        id="file-open-preview", disabled=True)
            yield _rail_file_button(tr("Tab"), id="file-open-tab", disabled=True)
            with Vertical(id="file-preview-box"):
                yield Static("", id="file-preview-meta", markup=False)
                with VerticalScroll(id="file-preview-scroll"):
                    yield SelectableText(tr("Select a file to preview it."), id="file-preview", classes="rail-copy", markup=False)
        with Vertical(id="doc-view"):
            yield Static("", id="doc-meta", markup=False)
            with Horizontal(id="doc-actions"):
                yield _rail_file_button(tr("Copy path"), id="doc-copy-path")
                yield _rail_file_button(tr("Expand"), id="doc-expand-modal")
                yield _rail_file_button(tr("Close"), fit=True, id="doc-close-tab")
            yield CopyTextArea("", id="doc-code", read_only=True, show_line_numbers=True, theme="monokai")
            with VerticalScroll(id="doc-markdown-scroll"):
                yield SelectableText("", id="doc-markdown", classes="rail-doc-markdown")
        yield Static(tr("enter open · esc back · ↑/↓ move · → hide"),
                     id="rail-footer-hint", classes="rail-footer-hint")

    def on_mount(self) -> None:
        for button in self.query(Button):
            button.compact = True
        self.query_one("#show-overview", Button).add_class("rail-lit")
        self.query_one("#rail-doc-strip").display = False
        self.query_one("#doc-view").display = False
        self.query_one("#sidebar-chooser").display = False
        self.query_one("#conversation-files-header").display = False
        self.query_one("#conversation-files-list").display = False
        self.query_one("#file-open-tab").display = False


class _MotionSubscription:
    """A widget's place on the shared motion clock; ``stop()`` gives it back."""

    __slots__ = ("clock", "callback")

    def __init__(self, clock: "MotionClock", callback) -> None:
        self.clock = clock
        self.callback = callback

    def stop(self) -> None:
        self.clock._drop(self)


class MotionClock:
    """One shared, cancellable timer for every animated glyph and spinner.

    Each running card used to own a 0.12 s interval, so ten tool calls in
    flight meant ten timers waking the event loop. The clock owns a single
    interval while anything subscribes and none at all once the last
    subscriber stops: an idle TUI has no animation timer.
    """

    INTERVAL = 0.12

    def __init__(self, app) -> None:
        self.app = app
        self.subscribers: list[_MotionSubscription] = []
        self.timer = None

    def subscribe(self, callback) -> _MotionSubscription:
        subscription = _MotionSubscription(self, callback)
        self.subscribers.append(subscription)
        if self.timer is None:
            self.timer = self.app.set_interval(self.INTERVAL, self._fire)
        return subscription

    def _drop(self, subscription: _MotionSubscription) -> None:
        if subscription in self.subscribers:
            self.subscribers.remove(subscription)
        if not self.subscribers and self.timer is not None:
            self.timer.stop()
            self.timer = None

    def _fire(self) -> None:
        for subscription in list(self.subscribers):
            # A callback may stop itself or another subscriber during this pass.
            if subscription in self.subscribers:
                subscription.callback()


def motion_tick(widget, callback):
    """Subscribe ``callback`` to the app's shared motion clock (one timer for all)."""
    from textual.app import App
    app = widget if isinstance(widget, App) else widget.app
    clock = getattr(app, "_motion_clock", None)
    if clock is None:
        clock = MotionClock(app)
        app._motion_clock = clock
    return clock.subscribe(callback)


class ToolActivityGroup(ExpandableBox):
    """Consecutive identical operations form one parent with retained branches."""

    def __init__(self, operation: str, leaf: ExpandableBox, label: str, *,
                 additional_leaves=()):
        self.operation = operation
        self.leaves = [(leaf, label), *additional_leaves]
        self._running_leaves: set[int] = {id(item) for item, _ in self.leaves}
        self._spinner_idx = 0
        self._spinner_timer = None
        super().__init__(*(item for item, _ in self.leaves),
                         title=label + " · Running", collapsed=True, classes="tool-activity")
        self._paint_branches()

    def on_mount(self) -> None:
        self._check_spinner()

    def on_unmount(self) -> None:
        self._stop_spinner()

    def _check_spinner(self) -> None:
        reduced = bool(getattr(self.app, "_reduced_motion", False))
        if self._running_leaves and not reduced:
            if self._spinner_timer is None:
                self._spinner_timer = motion_tick(self, self._tick_spinner)
            return
        self._stop_spinner()
        if self._running_leaves and reduced:
            if len(self.leaves) == 1:
                self.title = self.leaves[0][1].split(" · Running")[0] + " · Running"
            else:
                self.title = f"{self.operation} · {len(self.leaves)} calls · Running"

    def _stop_spinner(self) -> None:
        if self._spinner_timer is not None:
            self._spinner_timer.stop()
            self._spinner_timer = None

    def _tick_spinner(self) -> None:
        if bool(getattr(self.app, "_reduced_motion", False)):
            self._check_spinner()
            return
        if not bool(self._running_leaves):
            self._stop_spinner()
            return
        from isycode.tui_theme import ascii_only
        frames = SPINNER_FRAMES_ASCII if ascii_only() else SPINNER_FRAMES
        self._spinner_idx = (self._spinner_idx + 1) % len(frames)
        frame = frames[self._spinner_idx]
        if len(self.leaves) == 1:
            lbl = self.leaves[0][1]
            base = lbl.split(" · Running")[0] if " · Running" in lbl else lbl
            self.title = f"{base} · {frame} Running"
        else:
            self.title = f"{self.operation} · {len(self.leaves)} calls · {frame}"

    async def add_leaf(self, leaf: ExpandableBox, label: str) -> None:
        if len(self.leaves) == 1:
            self.leaves[0][0].collapsed = True
        self.leaves.append((leaf, label))
        self._running_leaves.add(id(leaf))
        self.title = f"{self.operation} · {len(self.leaves)} calls"
        await self.query_one(self.Contents).mount(leaf)
        self._paint_branches()
        self._check_spinner()

    def _paint_branches(self) -> None:
        for index, (leaf, label) in enumerate(self.leaves):
            prefix = "└─ " if index == len(self.leaves) - 1 else "├─ "
            multiple = len(self.leaves) > 1
            if hasattr(leaf, "title"):
                leaf.title = prefix + label if multiple else label
            elif hasattr(leaf, "border_title"):
                leaf.border_title = Text(prefix + label if multiple else label, style=CYAN)
            if hasattr(leaf, "_title"):
                leaf._title.display = multiple
            if not multiple and hasattr(leaf, "collapsed"):
                leaf.collapsed = False

    def finish_leaf(self, leaf: ExpandableBox, label: str) -> None:
        self._running_leaves.discard(id(leaf))
        self.leaves = [(item, label if item is leaf else old) for item, old in self.leaves]
        self._paint_branches()
        self._check_spinner()
        if not bool(self._running_leaves):
            self._stop_spinner()
            self.title = label if len(self.leaves) == 1 else f"{self.operation} · {len(self.leaves)} calls"


class ThoughtBlock(Collapsible, inherit_bindings=False):
    """A reasoning block: streams live, then collapses to 'thought for Xs'.

    Space cycles the focused view; double-click opens the copy menu,
    native via Textual's Collapsible. The body is passed as a CHILD, not
    via a compose override: Collapsible.compose() builds the internal
    Contents container that '-collapsed' CSS hides — overriding compose
    destroyed it and the block never collapsed.
    """

    can_focus = True
    BINDINGS = [
        Binding("space", "toggle_box", "Expand thinking", show=False),
        Binding("ctrl+a", "select_thought_all", "Select thinking", show=False, priority=True),
        Binding("ctrl+c", "copy_thought_selection", "Copy", show=False, priority=True),
    ]

    def __init__(self, title: str = "thinking...", **kwargs) -> None:
        self._full_text = ""
        self._text_parts: list[str] = []
        self._pending_text_paint = None
        self._base_title = title
        self._expanded = False
        body = SelectableText(Text("", style=MUTED))
        self._body = body
        super().__init__(body, title=title, collapsed=False, **kwargs)
        self._body = body
        self._streaming = True
        self._started_at = _time.monotonic()
        self._elapsed_timer = None

    def on_mount(self) -> None:
        super().on_mount()
        self._started_at = _time.monotonic()
        self._update_elapsed_title()
        self._elapsed_timer = self.set_interval(1, self._update_elapsed_title)
        if self._text_parts:
            self._flush_pending_text()

    def _update_elapsed_title(self) -> None:
        if self._streaming:
            elapsed = _elapsed_label(_time.monotonic() - self._started_at)
            frame = int(_time.monotonic() - self._started_at) % 2
            reduced = getattr(self.app, "_reduced_motion", False)
            glyph = "*" if getattr(self.app, "_ascii_only", False) else ("◇" if reduced or not frame else "◆")
            self._base_title = f"{glyph} {tr('Thinking…')} · {elapsed}"
            self._paint_preview()

    def on_unmount(self) -> None:
        super().on_unmount()
        if self._elapsed_timer is not None:
            self._elapsed_timer.stop()
            self._elapsed_timer = None

    def scroll_visible(self, *args, **kwargs):
        # Collapsible schedules this on its initial expansion. During a live
        # response the chat owns scrolling, including the user's history view.
        if self._streaming or self.collapsed:
            return False
        return super().scroll_visible(*args, **kwargs)

    def set_text(self, text: str) -> None:
        """Thread-safe entry: replace the reasoning body."""
        if self._pending_text_paint is not None:
            self._pending_text_paint.stop()
            self._pending_text_paint = None
        self._text_parts = [text] if text else []
        self._full_text = text
        self._paint_preview()

    def append_text(self, chunk: str) -> None:
        """Buffer a stream fragment and repaint at most once per frame window."""
        if not chunk:
            return
        self._text_parts.append(chunk)
        if self.is_mounted and self._pending_text_paint is None:
            self._pending_text_paint = self.set_timer(0.08, self._flush_pending_text)

    def _flush_pending_text(self) -> None:
        timer = self._pending_text_paint
        self._pending_text_paint = None
        if timer is not None:
            timer.stop()
        self._full_text = "".join(self._text_parts)
        self._paint_preview()
        if self.is_mounted and hasattr(self.parent, "follow_tail"):
            self.parent.follow_tail()

    def _paint_preview(self) -> None:
        if not hasattr(self, "_body"):
            return
        text = Text(self._full_text, style=MUTED)
        width = self._body.content_size.width or max(1, self.content_size.width - 6)
        if self.is_mounted:
            wrap_sample = Text(self._full_text[:max(1, width) * 4], style=MUTED)
            lines = wrap_sample.wrap(self.app.console, max(1, width))
        else:
            lines = self._full_text[:max(1, width) * 4].split("\n")
        more = len(lines) > 2 or self._full_text.count("\n") >= 2 or len(self._full_text) > max(1, width) * 2
        self._preview_more = more
        # Clip the view rather than inserting soft-wrap newlines into its copy source.
        self._body.styles.max_height = 2 if not self._expanded and more else None
        title_width = max(0, self.content_size.width - 6)
        base_title = _fit_cells(self._base_title, title_width)
        if self.collapsed:
            budget = max(0, title_width - cell_len(base_title) - 5)
            preview = _plain_preview(self._full_text[:max(1, budget) * 4]) if budget else ""
            self.title = base_title + ("     " + _fit_cells(preview, budget) if preview else "")
        else:
            self.title = base_title
        self._body.set_selectable_content(text, text.plain)
        self.border_subtitle = (Text(tr("Space expand / collapse · double-click copy"), style=MUTED)
                                if more and (self.has_focus or self.has_focus_within) else "")

    def _watch_collapsed(self, collapsed: bool) -> None:
        was_following = self._chat_following_tail()
        if collapsed and (self.has_focus_within or self.has_focus):
            self.focus(scroll_visible=False)
        super()._watch_collapsed(collapsed)
        self._paint_preview()
        if was_following:
            self.call_after_refresh(self._reanchor_chat_tail)


    def _chat_following_tail(self) -> bool:
        # A focus-driven scroll_to_center releases the chat's tail anchor while
        # the block toggles; re-arm it so the streaming answer stays reachable.
        chat = self.parent
        return isinstance(chat, ChatArea) and chat._following_tail()

    def _reanchor_chat_tail(self) -> None:
        chat = self.parent
        if isinstance(chat, ChatArea) and chat.is_mounted:
            chat.resume_tail()

    def action_toggle_box(self) -> None:
        # Cycle through every view: title -> preview -> full -> title.
        if self.collapsed:
            self._expanded = False
            self.collapsed = False
        elif self._expanded or not getattr(self, "_preview_more", False):
            self._expanded = False
            self.collapsed = True
        else:
            self._expanded = True
        self._paint_preview()

    def on_resize(self) -> None:
        self._paint_preview()

    def on_click(self, event) -> None:
        if isinstance(event.widget, SelectableText):
            return
        super().on_click(event)

    def action_select_thought_all(self) -> None:
        self._body.text_select_all()

    def action_copy_thought_selection(self) -> None:
        self._body.action_copy_visible_selection()

    def collapse_to(self, seconds: float) -> None:
        """Collapse with the elapsed-time title."""
        if self._pending_text_paint is not None:
            self._flush_pending_text()
        self._base_title = tr("Thought for {elapsed}", elapsed=_elapsed_label(seconds))
        self._streaming = False
        if self._elapsed_timer is not None:
            self._elapsed_timer.stop()
            self._elapsed_timer = None
        self._expanded = False
        self.collapsed = True
        self._paint_preview()


# Textual < 2 anchors a child (``child.anchor(animate=...)``); Textual 2+ anchors
# the scrollable itself (``container.anchor(True)``) and releases it on user scroll.
_CHILD_ANCHOR = "animate" in inspect.signature(Widget.anchor).parameters


class QuietScrollBar(ScrollBar):
    """Persistent position thumb with quiet arrows and native drag controls."""

    def render(self):
        height = self.size.height
        maximum = max(0, self.window_virtual_size - self.window_size)
        ratio = min(1.0, max(0.0, self.position / maximum)) if maximum else 0.0
        thumb = 1 + round(ratio * max(0, height - 3)) if height >= 3 else 0
        result = Text()
        for index in range(height):
            row = " ▲ " if index == 0 and height >= 3 else (
                " ▼ " if index == height - 1 and height >= 3 else (
                    "━━━" if index == thumb else "   "))
            action = "grab" if index == thumb else ("scroll_up" if index < thumb else "scroll_down")
            result.append(row, style=Style(color="#9aa3ad", meta={"@mouse.down": action}))
            if index < height - 1:
                result.append("\n")
        return result

    def _settle(self):
        self._direction = 0
        self.refresh()


class QuietVerticalScroll(VerticalScroll):
    """Vertical scroller that shows the chat's quiet thumb only when content is taller."""

    @property
    def vertical_scrollbar(self):
        if self._vertical_scrollbar is None:
            bar = QuietScrollBar(vertical=True, name="vertical", thickness=3)
            self._vertical_scrollbar = bar
            bar.display = False
            self.app._start_widget(self, bar)
        return self._vertical_scrollbar


class TurnActivity(Static, can_focus=True):
    """One disclosure for a turn. Keep the actual stream widgets in ChatArea.

    A stream can outlive a lane switch. Reparenting its widgets breaks the
    ownership checks in the renderer, so only change their visibility here.
    """

    BINDINGS = [Binding("space,enter", "toggle_work", "Expand / collapse", show=False)]
    DEFAULT_CSS = """
    TurnActivity {
        height: 1; margin: 0 2; padding: 0 1; text-wrap: nowrap; text-overflow: ellipsis;
    }
    TurnActivity:hover, TurnActivity:focus { background: #03252d; }
    """

    def __init__(self):
        super().__init__(markup=False)
        self.collapsed = True
        self.rows: list[Widget] = []
        self.events: list[dict] = []
        self.earlier = 0
        self.elapsed = ""
        self.tooltip = tr("Click or Space expand / collapse")

    def include(self, row: Widget) -> None:
        self.rows.append(row)
        if isinstance(row, CommandOutputCard):
            row.add_class("work-command")
        row.set_class(self.collapsed, "work-folded")

    def paint_summary(self) -> None:
        from isycode.tui_theme import ascii_only, RED
        arrow = (">" if self.collapsed else "v") if ascii_only() else ("▶" if self.collapsed else "▼")
        if self.earlier:
            label = tr("Earlier tools · {len} · not run again", len=self.earlier)
            self.update(Text(f"{arrow} {label}", style="bold " + CYAN))
            return
        label = tr("Worked for {elapsed}", elapsed=self.elapsed) if self.elapsed else tr("Activity")
        line = Text(f"{arrow} {label}", style="bold " + CYAN)
        count = len(self.events)
        calls = tr("1 call") if count == 1 else tr("{count} calls", count=count)
        line.append("  ·  " + calls, style=TEXT)
        issues = sum(e.get("state") not in {"Completed", "Running", "Exit 0", "ALLOW"} for e in self.events)
        if issues:
            line.append("  ·  " + tr("Issues {count}", count=issues), style=RED)
        running = next((e for e in reversed(self.events) if e.get("state") == "Running"), None)
        if running:
            line.append("  ·  " + str(running["operation"]), style=MUTED)
        self.update(line)

    def expand(self) -> None:
        if self.collapsed:
            self.action_toggle_work()

    def action_toggle_work(self) -> None:
        chat = self.parent
        if isinstance(chat, ChatArea):
            chat.pause_tail()
        self.collapsed = not self.collapsed
        for row in self.rows:
            row.set_class(self.collapsed, "work-folded")
        self.paint_summary()
        if not self.collapsed and isinstance(chat, ChatArea):
            # Leave room below a low disclosure to click its first rows.
            chat.call_after_refresh(chat.scroll_to_widget, self, top=True, animate=False)

    def on_click(self, event: Click) -> None:
        event.stop()
        self.focus(scroll_visible=False)
        if event.button == 1 and event.chain == 1:
            self.action_toggle_work()


class ChatArea(QuietVerticalScroll):
    """Chat with a layout-aware tail anchor that user scrolling can release."""

    DEFAULT_CSS = "ChatArea > .work-folded { display: none; }"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._tail = Static(tr(""), classes="chat-tail")
        # Textual anchors at content height minus viewport height, even for
        # short chats. Fill only the unused rows so the offset stays nonnegative.
        self._tail.styles.height = "1fr"
        self._tail.styles.min_height = 1
        self.begin_turn(active=False)

    def begin_turn(self, *, active=True) -> None:
        self.in_turn = active
        self.activity: TurnActivity | None = None
        self.turn_activities: list[TurnActivity] = []
        self.earlier_activity: TurnActivity | None = None

    def mount_history(self, widget: Widget, count: int):
        # Only adjacent restored entries share a header. A saved assistant
        # message can itself be the anchor of a later interrupted tool.
        if self.earlier_activity is None:
            self.earlier_activity = TurnActivity()
            super().mount(self.earlier_activity, before=self._tail)
        work = self.earlier_activity
        work.earlier += count
        work.include(widget)
        work.paint_summary()
        return super().mount(widget, before=self._tail)

    def mount_call(self, widget: Widget, event: dict):
        """Fold adjacent tool rows. Start a new header after intermediate assistant messages."""
        if not self.in_turn:
            return self.mount(widget)
        if self.activity is None:
            self.activity = TurnActivity()
            self.turn_activities.append(self.activity)
            super().mount(self.activity, before=self._tail)
        work = self.activity
        work.events.append(event)
        work.elapsed = event.get("turn_elapsed", work.elapsed)
        work.include(widget)
        work.paint_summary()
        return super().mount(widget, before=self._tail)

    def reveal_work(self, widget: Widget) -> None:
        for work in self.query(TurnActivity):
            if any(row in work.rows for row in (widget, *widget.ancestors)):
                work.expand()
                return

    def compose(self):
        yield self._tail

    def on_mount(self):
        self.resume_tail()

    def mount(self, *widgets, before=None, after=None):
        if before is None and after is None and self._tail.parent is self:
            before = self._tail
            self.earlier_activity = None
            for row in widgets:
                if row.has_class("user-turn"):
                    self.begin_turn()
                elif (isinstance(row, ThoughtBlock)
                      or row.has_class("assistant-turn")
                      or row.has_class("message-clock")):
                    self.activity = None
        return super().mount(*widgets, before=before, after=after)

    def remove_children(self, selector="*"):
        if selector == "*":
            self.begin_turn(active=False)
            selector = [child for child in self.children if child is not self._tail]
            self.resume_tail()
        return super().remove_children(selector)

    def pause_tail(self):
        if _CHILD_ANCHOR:
            self._clear_anchor()
        else:
            self.anchor(False)

    def _anchor_tail(self):
        if _CHILD_ANCHOR:
            self._tail.anchor(animate=False)
        else:
            self.anchor(True)

    def _following_tail(self) -> bool:
        if _CHILD_ANCHOR:
            return self._anchored is self._tail
        return bool(self._anchored) and not getattr(self, "_anchor_released", False)

    def resume_tail(self):
        self._anchor_tail()
        self.follow_tail()

    def follow_tail(self):
        # Mount/update changes are measured later, so do not scroll to the old
        # extent here. A queued callback must still respect a user's scroll-up.
        self.call_after_refresh(self._follow_measured_tail)

    def _follow_measured_tail(self):
        if self._following_tail():
            self.scroll_end(animate=False, immediate=True)

    def _on_mouse_scroll_up(self, event) -> None:
        self.pause_tail()
        super()._on_mouse_scroll_up(event)

    def action_scroll_up(self) -> None:
        self.pause_tail()
        super().action_scroll_up()

    def action_page_up(self) -> None:
        self.pause_tail()
        super().action_page_up()

    def watch_scroll_y(self, old_value, new_value):
        super().watch_scroll_y(old_value, new_value)
        if not self.is_mounted:
            return
        if new_value >= self.max_scroll_y:
            if _CHILD_ANCHOR:
                self._tail.anchor(animate=False)
            else:
                self.call_later(self._anchor_tail)

    def action_scroll_end(self):
        super().action_scroll_end()
        self.resume_tail()


class SelectableText(Static):
    """Focusable chat text with Ctrl+A/Ctrl+C routed through workspace authority."""

    can_focus = True
    BINDINGS = [
        Binding("ctrl+a", "select_visible_all", "Select all", show=False, priority=True),
        Binding("ctrl+c", "copy_visible_selection", "Copy", show=False, priority=True),
    ]

    def __init__(self, content="", *, selection_text: str | None = None, **kwargs) -> None:
        if isinstance(content, str):
            kwargs.setdefault("markup", False)
        super().__init__(content, **kwargs)
        self.selection_text = (selection_text if selection_text is not None else
                               content.plain if isinstance(content, Text) else
                               content if isinstance(content, str) else "")

    def on_mouse_down(self, event):
        remember_copy_selection(self)
        self._link_press_pos = (event.screen_x, event.screen_y)

    async def _on_click(self, event) -> None:
        event.prevent_default()
        event.stop()
        self.focus(scroll_visible=False)
        if event.chain == 2:
            container = next((parent for parent in self.ancestors if isinstance(parent, (ExpandableBox, CommandOutputCard))), None)
            self.render()
            whole = container.copy_text() if container is not None else self._selection_plain
            open_copy_menu(self, whole)
            return
        if event.chain == 1:
            press_pos = getattr(self, "_link_press_pos", None)
            self._link_press_pos = None
            stationary = press_pos is None or press_pos == (event.screen_x, event.screen_y)
            if stationary and not exact_selected_text(self.screen):
                style = getattr(event, "style", None)
                meta = getattr(style, "meta", None) or {}
                href = meta.get("isy_link") or getattr(style, "link", None)
                if isinstance(href, str) and href:
                    root = getattr(self.app, "_workspace_root", None)
                    if parse_local_file_link(href, root=root) is not None:
                        open_link = getattr(self.app, "_open_file_link", None)
                        if callable(open_link):
                            open_link(href)

    def render(self):
        original = static_content(self)
        content = super().render()
        if isinstance(original, RichMarkdown):
            width = getattr(self, "_markdown_width", None) or self.content_size.width or None
            if (getattr(self, "_markdown_source", None) is not original
                    or getattr(self, "_markdown_rendered_width", None) != width):
                self._markdown_source = original
                self._markdown_rendered_width = width
                self._markdown_text = selectable_markdown(original, width)
            content = self._markdown_text
        self._selection_plain = getattr(content, "plain", str(content))
        return content

    def get_content_height(self, container, viewport, width: int) -> int:
        # Tables and rules are drawn for the content width: when the layout
        # offers a new width, drop the cached visual so the height is measured
        # on the box actually drawn, not on a soft-wrapped older one.
        if isinstance(static_content(self), RichMarkdown) and width and width != getattr(self, "_markdown_width", None):
            self._markdown_width = width
            self._layout_cache.pop("_render.visual", None)
        return super().get_content_height(container, viewport, width)

    def set_selectable_content(self, content, selection_text: str) -> None:
        self.selection_text = selection_text
        self.update(content)

    def get_selection(self, selection):
        self.render()
        return extract_range(self._selection_plain, selection), "\n"

    def action_select_visible_all(self) -> None:
        self.text_select_all()

    def action_copy_visible_selection(self) -> None:
        selected = exact_selected_text(self.screen)
        if selected:
            self.app.run_worker(
                self.app._request_clipboard_copy(selected, "selection"),
                group="clipboard-user")


class CommandOutputCard(VerticalScroll, inherit_bindings=False):
    """Two output rows; Sello cards add focused Enter/c alongside Space."""

    can_focus = True
    BINDINGS = [
        Binding("space", "toggle_output", "Expand output", show=False),
        Binding("enter", "toggle_sello", "Expand / collapse", show=False),
        Binding("c", "copy_sello", "Copy output", show=False),
    ]
    DEFAULT_CSS = """
    CommandOutputCard { height: 4; width: 100%; padding: 0 1; margin: 1 0; border: round #414650; background: #17191f; }
    CommandOutputCard:focus-within { border: round #bb8cff; }
    CommandOutputCard.-expanded { height: auto; min-height: 6; max-height: 18; }
    CommandOutputCard .command-output-body { height: auto; width: 100%; text-wrap: nowrap; text-overflow: ellipsis; }
    CommandOutputCard.-expanded .command-output-body { text-wrap: wrap; text-overflow: clip; }
    """

    def __init__(self, command: str, *, argv: tuple[str, ...] | None = None,
                 program: str | None = None, identification=None) -> None:
        super().__init__()
        self.command = command
        # Notes the owner wrote while a native tool call ran (receipts, grants);
        # shown under the raw result, never parsed.
        self.notes = ""
        self.output = ""
        self.status = "Running"
        self.receipt = ""
        self.output_truncated = False
        self.expanded = False
        # "collapsed" | "structured" | "raw"; structured only exists for a recognised ISyCo tool.
        self.view = "collapsed"
        self._spinner_idx = 0
        self._spinner_timer = None
        self._started: float | None = None
        self._duration: float | None = None
        # Display-only identity of an ISyCo tool, from the approved argv and the
        # resolved program; None keeps the generic card for every other command.
        from isycode.tool_presentation import identify
        self._argv = tuple(argv) if argv else ()
        # A native tool call arrives already identified (``identify_call``).
        self.identification = (identification if identification is not None
                               else identify(argv, program) if argv else None)
        self.presentation = None
        self._body = SelectableText(classes="command-output-body")
        self._paint_title()
        self._paint_output()

    def _paint_title(self) -> None:
        identity = (
            self.identification.identity
            if self.identification is not None
            else getattr(self.presentation, "identity", None)
        )
        if identity is None:
            self.title_text = Text(self.command, style=CYAN)
            self.border_title = self.title_text
            return
        from isycode.tool_presentation.render import mark
        from isycode.tui_theme import ascii_only
        running = self.status == "Running" and self.identification is not None and not self._motion_reduced()
        title = mark(identity, ascii_only=ascii_only(),
                     frame=self._spinner_idx // 3 if running else None)
        title.append("  " + self.command, style=TEXT)
        self.title_text = title
        self.border_title = title

    def _motion_reduced(self) -> bool:
        try:
            return bool(getattr(self.app, "_reduced_motion", False))
        except Exception:  # not attached to an app yet (constructed before mount)
            return False

    def mark_started(self) -> None:
        """The execution owner started the command (time spent queued is not counted)."""
        self._started = _time.monotonic()

    def present(self, output: str, exit_code: int | None, *, truncated: bool = False):
        """Bounded parse of the finished output; safe to call off the UI thread."""
        if self.identification is not None:
            from isycode.tool_presentation import present
            parsed = present(self.identification, output, exit_code, truncated=truncated)
            if parsed is not None:
                return parsed
        from isycode.tool_presentation.formats import present_format
        from isycode.tui_theme import ascii_only
        return present_format(
            output,
            command=self.command,
            argv=self._argv,
            exit_code=exit_code,
            truncated=truncated,
            ascii_only=ascii_only(),
        )

    def on_mount(self) -> None:
        self._check_spinner()

    def _check_spinner(self) -> None:
        if (self.status == "Running" and not self._motion_reduced()
                and self._spinner_timer is None):
            self._spinner_timer = motion_tick(self, self._tick_spinner)
        elif self.status != "Running" or self._motion_reduced():
            self._stop_spinner()
        self._paint_output()

    def on_resize(self, event) -> None:
        self._paint_output()

    def on_unmount(self) -> None:
        self._stop_spinner()

    def _stop_spinner(self) -> None:
        if self._spinner_timer is not None:
            self._spinner_timer.stop()
            self._spinner_timer = None

    def _tick_spinner(self) -> None:
        if self.status != "Running" or self._motion_reduced():
            self._stop_spinner()
            self._paint_output()
            return
        from isycode.tui_theme import ascii_only
        frames = SPINNER_FRAMES_ASCII if ascii_only() else SPINNER_FRAMES
        # A common multiple of the spinner lengths and the 3-frame glyph pulse.
        self._spinner_idx = (self._spinner_idx + 1) % (len(frames) * 3 * len(SPINNER_FRAMES_ASCII))
        if self.identification is not None:
            self._paint_title()
        self._paint_output()

    def compose(self) -> ComposeResult:
        if self.has_class("work-command"):
            self._line = Static(classes="command-line", markup=False)
            yield self._line
        yield self._body

    def append_output(self, chunk: str) -> None:
        self.output += chunk
        self._paint_output()

    def finish(self, status: str, *, output: str | None = None,
               receipt: str = "", truncated: bool = False, presentation=None) -> None:
        self.status = status
        self._stop_spinner()
        if self._started is not None:
            self._duration = _time.monotonic() - self._started
        self.presentation = presentation
        if presentation is None and self.view == "structured":
            self.view = "raw"
        self._paint_title()
        if output is not None:
            self.output = output
        self.receipt = receipt
        self.output_truncated = truncated
        self._paint_output()

    def _paint_output(self) -> None:
        note = " · " + tr("output limit reached") if self.output_truncated else ""
        from isycode.tui_theme import ascii_only
        frames = SPINNER_FRAMES_ASCII if ascii_only() else SPINNER_FRAMES
        frame = frames[self._spinner_idx % len(frames)]
        spinner_prefix = (f"{frame} " if self.status == "Running" and self.identification is None
                          and not self._motion_reduced() else "")
        status = f"{spinner_prefix}{tr(self.status)}{note}"
        if self._duration is not None:
            status += " · " + _elapsed_label(self._duration)
        if self.identification is not None:
            hint = tr("Enter expand / collapse · Space view / raw · c copy")
        elif self.presentation is not None:
            hint = tr("Space view / raw / collapse · double-click copy")
        else:
            hint = tr("Space expand / collapse · double-click copy")
        full_subtitle = f"{status} · {hint}"
        width = self.size.width or self.content_size.width
        if width <= 0:
            subtitle = full_subtitle
        else:
            available = max(0, width - 4)
            if available >= cell_len(full_subtitle):
                subtitle = full_subtitle
            elif available >= cell_len(status):
                subtitle = status
            elif available:
                subtitle = _fit_cells(status, available)
            else:
                subtitle = ""
        self.border_subtitle = Text(subtitle, style=MUTED)
        if hasattr(self, "_line"):
            self.set_class(not self.expanded, "-summary")
            summary = Text("> " if ascii_only() else "▶ ", style=MUTED)
            summary.append_text(self.title_text)
            summary.append(" · " + status, style=MUTED)
            self._line.update(summary)
        if self.presentation is not None and self.view != "raw":
            from isycode.tool_presentation.formats import FormatPresentation
            if isinstance(self.presentation, FormatPresentation):
                rendered = (
                    self.presentation.expanded
                    if self.view == "structured"
                    else self.presentation.collapsed
                )
            else:
                from isycode.tool_presentation.render import render_collapsed, render_expanded
                rendered = (render_expanded if self.view == "structured" else render_collapsed)(
                    self.presentation, ascii_only=ascii_only())
            self._body.set_selectable_content(rendered, rendered.plain)
            return
        if self.expanded:
            shown = self.output or tr("No output.")
            if self.receipt:
                shown += "\n\n" + tr("Receipt · {receipt_id}", receipt_id=self.receipt)
            if self.notes:
                shown += "\n\n" + self.notes
            if self.output_truncated:
                shown += "\n" + tr("Output reached the execution owner's limit; more bytes were not retained.")
        else:
            shown = "\n".join(self.output.splitlines()[-2:])
            if not shown:
                shown = (f"{frame} " + tr("Waiting for output…")
                         if self.status == "Running" and not self._motion_reduced()
                         else tr("Waiting for output…") if self.status == "Running" else tr("No output."))
        app = getattr(self, "app", None)
        self._body.set_selectable_content(
            semantic_plain(shown, root=getattr(app, "_workspace_root", None)), shown)

    def copy_text(self) -> str:
        return self.output

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action in {"toggle_sello", "copy_sello"}:
            # No priority binding: editable fields and real controls retain keys.
            return (self.identification is not None
                    and self.screen.focused in (self, self._body))
        return super().check_action(action, parameters)

    def action_toggle_sello(self) -> None:
        if not self.check_action("toggle_sello", ()):
            return
        if self.expanded:
            self.view = "collapsed"
        else:
            self.view = "structured" if self.presentation is not None else "raw"
        self.expanded = self.view != "collapsed"
        self.set_class(self.expanded, "-expanded")
        self._paint_output()
        self.scroll_home(animate=False)

    def action_copy_sello(self) -> None:
        if self.check_action("copy_sello", ()) and self.copy_text():
            self.app.run_worker(
                self.app._request_clipboard_copy(self.copy_text(), "content_box"),
                group="clipboard-user")

    def action_toggle_output(self) -> None:
        if self.presentation is not None:
            order = ("collapsed", "structured", "raw")
            self.view = order[(order.index(self.view) + 1) % len(order)]
        else:
            self.view = "collapsed" if self.view != "collapsed" else "raw"
        self.expanded = self.view != "collapsed"
        self.set_class(self.expanded, "-expanded")
        self._paint_output()
        self.scroll_home(animate=False)

    def on_mouse_down(self, event):
        if event.widget is self:
            remember_copy_selection(self)

    def on_click(self, event) -> None:
        if self.has_class("work-command") and event.widget is self._line:
            event.stop()
            self.focus(scroll_visible=False)
            if event.button == 1 and event.chain == 1:
                self.action_toggle_output()
            return
        if event.widget is not self:
            return
        self.focus(scroll_visible=False)
        if event.chain == 2:
            event.prevent_default()
            event.stop()
            open_copy_menu(self, self.copy_text())
