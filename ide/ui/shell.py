"""Approved native layout: one chat/editor, persistent rail and full pages."""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal, QSize
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import (QButtonGroup, QFrame, QHBoxLayout, QLabel,
                               QGridLayout, QPushButton, QScrollArea, QSizePolicy, QSplitter,
                               QStackedWidget, QTabWidget, QVBoxLayout, QWidget)

from .icons import icon
from .panels.collapsible import CollapsiblePanel
from .side_panel import DEFAULT_WIDTH, MIN_WIDTH, SIDE_TITLES, SidePanel, SideRail


# Every destination has its own symbol: with the narrow rail the icon is all there is.
NAVIGATION = [
    ("GUS", "GUS", "brain"), ("Conversaciones", "Conversación", "chat"), ("Editor", "Código", "code"),
    ("GitHub", "Git", "github"), ("Procesos", "Procesos", "run"),
    ("Espacios", "Espacios", "find-folder"), ("Plan y cola", "Plan y cola", "ok"),
    ("Subagentes", "Subagentes", "sparkles"),
    ("Modelo", "Modelo", "provider"), ("Sistemas", "Sistemas", "system"),
    ("ISyMCP", "ISyMCP", "mcp"), ("Tool calls", "Herramientas", "tools"),
    ("Navegador", "Navegador", "globe"), ("iPhone", "iPhone", "phone"),
    ("Checkpoints", "Checkpoints", "refresh"),
    ("Tests", "Pruebas", "tests"), ("Evidence", "Evidencia", "evidence"),
    ("Tareas", "Tareas", "fork"), ("Terminal", "Terminal", "terminal"), ("Policy", "Políticas", "lock"),
    ("Status", "Estado", "laptop"),
    ("ishyp", "ishyp", "play"), ("Casos/Audit", "Casos/Audit", "tag"),
    ("Hive/isymem", "Hive/isymem", "book"),
    ("Config", "Conexiones", "user"), ("Ajustes", "Ajustes", "settings"),
]

PRIMARY_TITLES = ("GUS", "Conversaciones", "Editor", "GitHub", "Procesos", "Espacios",
                  "Plan y cola", "Subagentes")
#: Nothing hides behind a drawer: two columns under the chat history, always in sight.
SECTIONS = (
    ("ISyCo", ("Sistemas", "ISyMCP", "ishyp", "Hive/isymem", "Casos/Audit")),
    ("Taller", ("Modelo", "Tool calls", "Tests", "Evidence", "Checkpoints", "Policy", "Status")),
)
SECTION_TITLES = tuple(title for _group, titles in SECTIONS for title in titles)
FOOTER_TITLES = ("Config", "Ajustes")
NAV_SECTIONS = (("Trabajo", set(PRIMARY_TITLES)), ("Secciones", set(SECTION_TITLES)),
                ("Panel derecho", set(SIDE_TITLES)), ("Cuenta", set(FOOTER_TITLES)))
NAV_WIDTH = 264
NAV_COMPACT_WIDTH = 58


class _ConversationTitle(QLabel):
    """Keep the original text accessible even when the window is narrow."""

    def setText(self, text):
        super().setText(" ".join(text.split()))

    def paintEvent(self, event):
        rect = self.contentsRect()
        line = self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, rect.width())
        painter = QPainter(self)
        painter.setPen(self.palette().windowText().color())
        painter.drawText(rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, line)


class _PageStack(QStackedWidget):
    """A hidden tools page must not set the width of the conversation."""

    def minimumSizeHint(self):
        size = super().minimumSizeHint()
        page = self.currentWidget()
        if page is not None:
            size.setWidth(max(page.minimumWidth(), page.minimumSizeHint().width()))
        return size


class _SectionList(QScrollArea):
    """Where the window is too low for every section they scroll inside the rail: the window never grows."""

    def __init__(self, content, parent=None):
        super().__init__(parent)
        self.setObjectName("ideSectionList")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        self.setWidget(content)

    def sizeHint(self):
        return QSize(super().sizeHint().width(), self.widget().sizeHint().height())

    def minimumSizeHint(self):
        return QSize(0, 96)     # about three rows, so what is below still fits


class DesktopShell(QWidget):
    view_changed = Signal(str)
    gus_requested = Signal()   # GUS no es una página: es la conversación persistente + Tareas
    side_changed = Signal(dict)     # {"side_open", "side_tab", "side_width"}, to remember them

    def __init__(self, parent=None):
        super().__init__(parent)
        self._panels = []
        self._by_title = {}
        self._locations = {}
        self._lent = set()
        self._current = None
        self._ready = False
        self._nav_visible = True
        self.view = "conversation"
        self._tree_in_conversation = False
        self._tree_in_code = None
        self._view_sizes = {}
        self._side_width = DEFAULT_WIDTH
        self._side_quiet = False    # the person closed it during this turn
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.navigation = QFrame()
        self.navigation.setObjectName("ideNavigation")
        self.navigation.setFixedWidth(NAV_WIDTH)
        nav = QVBoxLayout(self.navigation)
        nav.setContentsMargins(10, 12, 10, 12)
        nav.setSpacing(2)
        self._nav_layout = nav
        self.nav_buttons = {}
        self._nav_labels = {title: label for title, label, _ in NAVIGATION}
        self._nav_badges: dict[str, int] = {}
        self._nav_compact = False
        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        symbols = {title: (label, symbol) for title, label, symbol in NAVIGATION}

        def nav_button(title):
            label, symbol = symbols[title]
            button = QPushButton(label)
            button.setObjectName("ideNavigationItem")
            button.setIcon(icon(symbol))
            button.setIconSize(QSize(18, 18))
            button.setCheckable(True)
            button.setToolTip(f"Abrir {label}")
            button.setAccessibleName(label)
            button.setAccessibleDescription(f"Abrir el destino de navegación {label}")
            button.clicked.connect(lambda checked=False, t=title: self.show_title(t))
            if title in SECTION_TITLES or title in FOOTER_TITLES:
                button.setProperty("small", True)
                button.setIconSize(QSize(16, 16))
            self.nav_group.addButton(button)
            self.nav_buttons[title] = button
            return button

        # Main work: chat, code and Git, then the chat history (like Claude or ChatGPT).
        for title in PRIMARY_TITLES:
            nav.addWidget(nav_button(title))
        self.history_slot = QVBoxLayout()
        self.history_slot.setContentsMargins(0, 8, 0, 0)
        nav.addLayout(self.history_slot, 1)
        self._history_stretch = QWidget()
        self._history_stretch.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
        self.history_slot.addWidget(self._history_stretch)

        # The signature of the house stays in sight, in two columns.
        rows = QWidget()
        rows.setObjectName("ideSectionRows")
        sections = QVBoxLayout(rows)
        sections.setContentsMargins(0, 0, 0, 0)
        sections.setSpacing(0)
        self._grids = []
        for group, titles in SECTIONS:
            heading = QLabel(group)
            heading.setObjectName("navigationSection")
            heading.setContentsMargins(12, 6, 0, 2)
            sections.addWidget(heading)
            sections.addLayout(self._grid([nav_button(title) for title in titles]))
        sections.addStretch(1)
        self.section_box = _SectionList(rows)
        nav.addWidget(self.section_box)
        separator = QFrame()
        separator.setObjectName("ideNavigationSeparator")
        separator.setFixedHeight(1)
        nav.addWidget(separator)
        nav.addLayout(self._grid([nav_button(title) for title in FOOTER_TITLES]))
        layout.addWidget(self.navigation)
        self.pages = _PageStack()
        self.pages.currentChanged.connect(self.pages.updateGeometry)
        self.pages.currentChanged.connect(self._fit_navigation)
        self.pages.setObjectName("idePages")
        # What the agent drives live goes at the right of any page, next to the conversation.
        self.body = QSplitter(Qt.Orientation.Horizontal)
        self.body.setObjectName("ideBody")
        self.body.setChildrenCollapsible(False)
        self.body.addWidget(self.pages)
        self.side = SidePanel()
        self.side.hide()
        self.side.closed.connect(lambda: self.close_side(by_person=True))
        self.body.addWidget(self.side)
        self.body.setStretchFactor(0, 1)
        self.body.setStretchFactor(1, 0)
        self.body.splitterMoved.connect(self._side_resized)
        layout.addWidget(self.body, 1)
        self.side_rail = SideRail()
        self.side_rail.picked.connect(self.toggle_side)
        layout.addWidget(self.side_rail)

    def _grid(self, buttons):
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(1)
        self._grids.append((grid, buttons))
        self._fill_grid(grid, buttons, 2)
        return grid

    @staticmethod
    def _fill_grid(grid, buttons, columns):
        for button in buttons:
            grid.removeWidget(button)
        for i, button in enumerate(buttons):
            grid.addWidget(button, i // columns, i % columns)
        for column in range(2):
            grid.setColumnStretch(column, 1 if column < columns else 0)

    # --- right panel ---------------------------------------------------------

    def side_open(self) -> bool:
        return not self.side.isHidden()

    def open_side(self, title, *, remember=True) -> None:
        first = self.side.isHidden()
        self.side.show_title(title)
        self.side_rail.set_current(title)
        if first:
            self.side.show()
            self._place_side()
            self._fit_navigation()
        content = self.side.contents[title]
        if title not in self._lent and hasattr(content, "ensure_started"):
            content.ensure_started()
        if remember:
            self._side_quiet = False
            self._side_moved()

    def close_side(self, *, by_person=False) -> None:
        if self.side.isHidden():
            return
        self.side.hide()
        self.side_rail.set_current(None)
        self._side_quiet = self._side_quiet or by_person
        self._fit_navigation()
        self._side_moved()

    def toggle_side(self, title=None) -> None:
        """The same icon closes it; another one changes what it shows. Without a title, the last one."""
        title = title or self.side.current or SIDE_TITLES[0]
        if self.side_open() and self.side.current == title:
            self.close_side(by_person=True)
        else:
            self.open_side(title)

    def reveal_side(self, title, text="") -> bool:
        """The agent starts using it: bring it into view unless the person said no or is busy there."""
        self.side.say(title, text)
        if title in self._lent or (self.side_open() and self.side.current == title):
            return True
        here = self.side.contents.get(self.side.current or "")
        busy = self.side_open() and hasattr(here, "in_use") and here.in_use()
        if self._side_quiet or busy:
            self.side_rail.set_busy(title, True)
            return False
        self.open_side(title, remember=False)
        return True

    def turn_started(self) -> None:
        self._side_quiet = False
        for title in SIDE_TITLES:
            self.side_rail.set_busy(title, False)

    def set_side_width(self, width) -> None:
        self._side_width = max(MIN_WIDTH, int(width))
        if self.side_open():
            self._place_side()

    def _place_side(self) -> None:
        whole = self.body.width()
        width = min(self._side_width, max(MIN_WIDTH, whole - 560)) if whole > MIN_WIDTH else self._side_width
        self.body.setSizes([max(1, whole - width), width])

    def _side_resized(self, *_):
        self._side_width = self.side.width()
        self._fit_navigation()
        self._side_moved()

    def _side_moved(self) -> None:
        self.side_changed.emit({"side_open": self.side_open(), "side_tab": self.side.current or SIDE_TITLES[0],
                                "side_width": self._side_width})

    def add_panel(self, title, content, status=""):
        panel = CollapsiblePanel(title, content, self)
        self._panels.append(panel)
        self._by_title[title] = panel
        if title in SIDE_TITLES:
            self.side.add(title, content)
            self._locations[title] = ("side", None)
        else:
            self.pages.addWidget(content)
            self._locations[title] = ("page", None)
        if status:
            panel.set_status(status)
        return panel

    def build_workspace(self, chat, workspace, conversations, editor, changes, diff, *, title="Conversación"):
        self.chat = chat
        self.workspace = workspace
        self.conversations = conversations
        self.editor = editor
        self.work_page = QWidget()
        self.work_page.setObjectName("ideWorkPage")
        whole = QVBoxLayout(self.work_page)
        whole.setContentsMargins(0, 0, 0, 0)
        whole.setSpacing(0)
        top = QHBoxLayout()
        top.setContentsMargins(18, 10, 18, 10)
        top.setSpacing(10)
        self.conversation_title = _ConversationTitle(title)
        self.conversation_title.setObjectName("conversationTitle")
        self.conversation_title.setTextFormat(Qt.TextFormat.PlainText)
        self.conversation_title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.tree_button = QPushButton("Archivos")
        self.tree_button.setIcon(icon("folder"))
        self.tree_button.setToolTip("Mostrar u ocultar archivos · Ctrl+B")
        self.tree_button.setCheckable(True)
        self.tree_button.clicked.connect(self.toggle_code_tree)
        top.addWidget(self.tree_button)
        top.addWidget(self.conversation_title, 1)
        top.addSpacing(10)
        group = QButtonGroup(self)
        group.setExclusive(True)
        self.conversation_button = QPushButton("Conversación")
        self.code_button = QPushButton("Código + chat")
        for button, view in ((self.conversation_button, "conversation"), (self.code_button, "code")):
            button.setCheckable(True)
            button.setObjectName("viewSwitch")
            button.clicked.connect(lambda checked=False, v=view: self.set_view(v))
            group.addButton(button)
            top.addWidget(button)
        whole.addLayout(top)
        self.columns = QSplitter(Qt.Orientation.Horizontal)
        self.columns.setChildrenCollapsible(False)
        self.project_rail = QSplitter(Qt.Orientation.Vertical)
        self.project_rail.setObjectName("projectRail")
        self.project_rail.setMinimumWidth(170)
        self.project_rail.setMaximumWidth(340)
        workspace.setMinimumWidth(150)
        workspace.setMaximumWidth(16777215)
        self.project_rail.addWidget(workspace)
        self.pages.removeWidget(conversations)
        self.history_slot.insertWidget(0, conversations, 1)
        self._history_stretch.hide()
        conversations.show()  # removeWidget preserves the stacked page's hidden flag.
        self._locations["Conversaciones"] = ("rail", self.history_slot)
        self.columns.addWidget(self.project_rail)
        self.work_split = QSplitter(Qt.Orientation.Horizontal)
        self.work_split.setChildrenCollapsible(False)
        chat.setMinimumWidth(300)
        self.work_split.addWidget(chat)
        self.inspector = QTabWidget()
        self.inspector.setObjectName("ideInspector")
        self.inspector.setDocumentMode(True)
        self.inspector.setMinimumWidth(280)
        self.inspector.tabBar().setExpanding(False)
        for panel_title, content, label in (("Editor", editor, "Editor"), ("Cambios", changes, "Cambios"), ("Diff", diff, "Diff")):
            self.pages.removeWidget(content)
            self.inspector.addTab(content, label)
            self._locations[panel_title] = ("inspector", self.inspector)
        self.work_split.addWidget(self.inspector)
        self.columns.addWidget(self.work_split)
        self.columns.setStretchFactor(0, 0)
        self.columns.setStretchFactor(1, 1)
        self.columns.setSizes([250, 1050])
        whole.addWidget(self.columns, 1)
        self.pages.addWidget(self.work_page)
        self._ready = True
        self.set_view("conversation", notify=False)
        self.show_title("Conversaciones")

    def set_view(self, view, *, notify=True):
        if not self._ready or view not in {"conversation", "code"}:
            return
        if self.inspector.isVisibleTo(self.work_page) and all(self.work_split.sizes()):
            self._view_sizes[self.view] = self.work_split.sizes()
        self.view = view
        self.pages.setCurrentWidget(self.work_page)
        self.nav_buttons["Conversaciones" if view == "conversation" else "Editor"].setChecked(True)
        self.conversation_button.setChecked(view == "conversation")
        self.code_button.setChecked(view == "code")
        self.chat.setMaximumWidth(500 if view == "code" else 16777215)
        self.chat.set_compact(view == "code")
        self.work_split.insertWidget(0, self.inspector if view == "code" else self.chat)
        # An unopened editor is not a useful inspector for a conversation.
        self.inspector.setVisible(view == "code" or self.editor.current_path is not None)
        # Conversation: chat history in the sidebar and the chat centred. Code: the file tree.
        self._fit_navigation()
        if view == "conversation":
            self.project_rail.setVisible(self._tree_in_conversation)
        self.workspace.show()
        self.conversations.setVisible(view == "conversation" and not self._nav_compact)
        self._history_stretch.setVisible(not self.conversations.isVisibleTo(self.navigation))
        default = [800, 500] if view == "code" else [760, 490]
        self.work_split.setSizes(self._view_sizes.get(view, default))
        if notify:
            self.view_changed.emit(view)

    def display_name(self, title):
        return self._nav_labels.get(title, "Memoria local" if title == "Resident" else title)

    def show_title(self, title):
        if title == "GUS":
            # Tercera captura como principal: chat de GUS con Tareas a la derecha,
            # nunca primero la página de tareas (queda secundaria en el panel derecho).
            if "GUS" in self.nav_buttons:
                self.nav_buttons["GUS"].setChecked(True)
            self.gus_requested.emit()
            return
        panel = self._by_title.get(title)
        if panel is not None:
            self.show_panel(panel)

    def show_panel(self, panel):
        title = panel.title()
        if title in self._lent:
            # MainWindow opens the already lent widget's window through its menu.
            return
        if title in SIDE_TITLES:
            self.open_side(title)
            panel.toggled.emit(True)
            return
        previous = self._current
        self._current = panel
        location = self._locations[title][0]
        if self._ready and title in {"Conversaciones", "Editor"}:
            self.set_view("conversation" if title == "Conversaciones" else "code")
            if title == "Editor":
                self.inspector.setCurrentWidget(panel.content())
        elif location == "group":
            tabs = self._locations[title][1]
            self.pages.setCurrentWidget(tabs)
            tabs.setCurrentWidget(panel.content())
        elif self._ready and location in {"rail", "inspector"}:
            self.pages.setCurrentWidget(self.work_page)
            if location == "inspector":
                self.inspector.show()
                self.inspector.setCurrentWidget(panel.content())
            else:
                self.project_rail.show()
        else:
            self.pages.setCurrentWidget(self._locations[title][1] or panel.content())
            panel.content().show()
            if title == "Evidence" and hasattr(panel.content(), "refresh_receipts"):
                panel.content().refresh_receipts()
            elif title == "Tests" and hasattr(panel.content(), "refresh_discovery"):
                panel.content().refresh_discovery()
            elif title == "GitHub" and hasattr(panel.content(), "maybe_auto_verify"):
                panel.content().maybe_auto_verify()
        if title in self.nav_buttons:
            self.nav_buttons[title].setChecked(True)
            if title in SECTION_TITLES:
                self.section_box.ensureWidgetVisible(self.nav_buttons[title], 0, 24)
        elif location == "group":
            self.nav_buttons["Status"].setChecked(True)
        if previous and previous is not panel:
            previous.toggled.emit(False)
        panel.toggled.emit(True)

    def group_pages(self, entries):
        tabs = QTabWidget()
        tabs.setDocumentMode(True)
        for title, label in entries:
            panel = self._by_title[title]
            self.pages.removeWidget(panel.content())
            tabs.addTab(panel.content(), label)
            self._locations[title] = ("group", tabs)
        self.pages.addWidget(tabs)

    def panels(self):
        return list(self._panels)

    def finish_pages(self):
        """Give technical pages consistent, spacious native headers."""
        captions = {"Tool calls": ("Herramientas", "Lo que el agente puede usar y lo que ya usó"),
                    "Tests": ("Pruebas", "Resultados y salida del proyecto"),
                    "Evidence": ("Evidencia", "El registro de cada cambio y prueba, para revisarlo después")}
        for title, (caption, subtitle) in captions.items():
            panel = self._by_title[title]
            self.pages.removeWidget(panel.content())
            page = QWidget()
            layout = QVBoxLayout(page)
            layout.setContentsMargins(22, 20, 22, 20)
            heading = QLabel(caption)
            heading.setObjectName("pageTitle")
            layout.addWidget(heading)
            description = QLabel(subtitle)
            description.setObjectName("pageSubtitle")
            description.setWordWrap(True)
            layout.addWidget(description)
            layout.addWidget(panel.content(), 1)
            panel.content().show()  # removeWidget preserves the stacked page's hidden flag.
            self.pages.addWidget(page)
            self._locations[title] = ("page", page)

    def current_panel(self):
        return self._current

    def drawer_visible(self):
        return self._nav_visible

    def set_drawer_visible(self, visible):
        self._nav_visible = bool(visible)
        self.navigation.setVisible(visible)

    def collapse_all(self):
        self.set_drawer_visible(False)

    def label_for(self, panel):
        return panel.title() + (" · " + panel.status() if panel.status() else "")

    def refresh_label(self, panel):
        button = self.nav_buttons.get(panel.title())
        if button:
            button.setToolTip(self.label_for(panel))

    def is_reachable(self, panel):
        return panel in self._panels

    def detach(self, panel):
        title = panel.title()
        kind, container = self._locations[title]
        if kind == "page":
            if container is not None:
                container.layout().removeWidget(panel.content())
            else:
                self.pages.removeWidget(panel.content())
        elif kind == "side":
            self.side.lend(title)
        elif kind in {"inspector", "group"}:
            container.removeTab(container.indexOf(panel.content()))
        self._lent.add(title)
        button = self.nav_buttons.get(title)
        if button:
            button.setEnabled(False)

    def reattach(self, panel):
        title = panel.title()
        if title not in self._lent:
            return
        kind, container = self._locations[title]
        if kind == "page":
            if container is not None:
                container.layout().addWidget(panel.content())
            else:
                self.pages.addWidget(panel.content())
        elif kind == "side":
            self.side.take_back(title)
        elif kind in {"inspector", "group"}:
            container.addTab(panel.content(), title)
        elif kind == "rail":
            self.history_slot.insertWidget(0, panel.content(), 1)
        self._lent.remove(title)
        button = self.nav_buttons.get(title)
        if button:
            button.setEnabled(True)

    def _format_nav_text(self, title: str, *, compact: bool) -> str:
        count = self._nav_badges.get(title, 0)
        label = self._nav_labels.get(title, title)
        if compact:
            return str(count) if count > 0 else ""
        return f"{label} ({count})" if count > 0 else label

    def set_nav_badge(self, title: str, count: int) -> None:
        button = self.nav_buttons.get(title)
        if button is None:
            return
        normalized = max(0, int(count))
        if normalized > 0:
            self._nav_badges[title] = normalized
        else:
            self._nav_badges.pop(title, None)
        button.setText(self._format_nav_text(title, compact=self._nav_compact))
        button.setProperty("hasBadge", normalized > 0)
        label = self._nav_labels.get(title, title)
        button.setToolTip(f"Abrir {label} ({normalized})" if normalized > 0 else f"Abrir {label}")

    def set_tree_visible_in_conversation(self, visible: bool) -> None:
        """Ctrl+B: show the file tree next to the chat too."""
        self._tree_in_conversation = bool(visible)
        if self._ready and self.view == "conversation":
            self.project_rail.setVisible(self._tree_in_conversation)
            self.workspace.setVisible(True)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_navigation()
        if self.side_open():
            QTimer.singleShot(0, self, self._place_side)

    def toggle_code_tree(self):
        self._tree_in_code = self.project_rail.isHidden()
        self._fit_navigation()
        self.workspace.show()

    def _room(self) -> int:
        """Width left for the navigation and the page once the right panel takes its own."""
        return self.width() - (max(MIN_WIDTH, self.body.sizes()[1]) if self.side_open() else 0)

    def _fit_navigation(self):
        if not hasattr(self, "side"):
            return
        # Keep enough room for both the code and the composer on laptops.
        code = self._ready and self.view == "code" and self.pages.currentWidget() is self.work_page
        room = self._room()
        compact = room < (1440 if code else 1000)
        if self._ready:
            self.tree_button.setVisible(code and (room < 1150 or self._tree_in_code is False))
            if code:
                tree = room >= 1150 if self._tree_in_code is None else self._tree_in_code
                self.project_rail.setVisible(tree)
                self.tree_button.setChecked(tree)
        self._nav_compact = compact
        # Reserve room for the composer before growing the history rail.
        width = NAV_COMPACT_WIDTH if compact else min(NAV_WIDTH, max(232, room - 780))
        if self.navigation.width() != width:
            self.navigation.setFixedWidth(width)
            for heading in self.navigation.findChildren(QLabel, "navigationSection"):
                heading.setVisible(not compact)
            for grid, buttons in self._grids:
                self._fill_grid(grid, buttons, 1 if compact else 2)
            self.section_box.updateGeometry()
            for title, button in self.nav_buttons.items():
                button.setText(self._format_nav_text(title, compact=compact))
                button.setAccessibleDescription(
                    f"Abrir el destino de navegación {self._nav_labels[title]}"
                    + (" (modo compacto; usa el icono)" if compact else "")
                )
            if self._ready:
                self.conversations.setVisible(self.view == "conversation" and not compact)
                self._history_stretch.setVisible(not self.conversations.isVisibleTo(self.navigation))
