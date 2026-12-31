"""Conversations as visual branches of their folder/repo.

The folder is the repo (trunk), each conversation a branch node hanging
from it. Visual only: no git branch is created per conversation. A PR chip
appears only when the branch/PR association is actually known.
"""

from html import escape
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QEvent, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QKeySequence, QPainter, QPen
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QLineEdit, QMenu,
                               QPushButton, QScrollArea, QSizePolicy, QStyle,
                               QStyleOptionButton, QStylePainter, QVBoxLayout, QWidget)

from .. import theme
from ..icons import icon


def _one_line(text):
    return " ".join(str(text or "").split())


class _ListButton(QPushButton):
    """Elide only the display text. Keep the full name for accessibility."""

    def __init__(self, title, suffix=""):
        super().__init__(title + suffix)
        self.setAccessibleName(self.text())
        self.setShortcut(QKeySequence())  # An ampersand in a prompt is not an accelerator.
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(30)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._label = title
        self._suffix = suffix

    def paintEvent(self, event):
        option = QStyleOptionButton()
        self.initStyleOption(option)
        metrics = self.fontMetrics()
        rect = self.style().subElementRect(QStyle.SubElement.SE_PushButtonContents, option, self)
        available = max(0, rect.width() - metrics.horizontalAdvance(self._suffix) - 4)
        label = metrics.elidedText(self._label, Qt.TextElideMode.ElideRight, available)
        option.text = (label + self._suffix).replace("&", "&&")
        painter = QStylePainter(self)
        painter.drawControl(QStyle.ControlElement.CE_PushButton, option)


class _BranchGlyph(QWidget):
    """Trunk line + node + curve, like a GitHub branch graph in miniature."""

    def __init__(self, *, active=False, running=False, last=False, parent=None):
        super().__init__(parent)
        self.active, self.running, self.last = active, running, last
        self.setFixedSize(24, 32)

    def paintEvent(self, _event):  # noqa: N802 (Qt API)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        trunk = QColor(theme.ACCENT if self.active else theme.BORDER)
        painter.setPen(QPen(trunk, 2))
        painter.drawLine(7, 0, 7, 16 if self.last else 32)
        painter.drawArc(-5, 4, 24, 24, 0, 90 * 16)
        node = QColor(theme.OK if self.running else theme.ACCENT if self.active else theme.TEXT_FAINT)
        painter.setBrush(node)
        painter.setPen(QPen(node, 1))
        radius = 4 if self.active else 3
        painter.drawEllipse(19 - radius, 16 - radius, radius * 2, radius * 2)
        if self.running:
            painter.setBrush(QColor(theme.BG))
            painter.drawEllipse(17, 14, 4, 4)


class ConversationsPanel(QWidget):
    session_selected = Signal(str)
    session_selected_in = Signal(str, str)   # folder, session
    new_requested = Signal()
    new_in_folder = Signal(str)
    pr_requested = Signal(str, int)          # folder, PR number
    add_folder_requested = Signal()
    folder_open_requested = Signal(str)      # folder
    folder_remove_requested = Signal(str)    # folder: sidebar registry only
    rename_requested = Signal(str, str)      # folder, session
    duplicate_requested = Signal(str, str)   # folder, session
    delete_requested = Signal(str, str)      # folder, session

    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.controller = controller
        self.groups_provider = None  # callable -> list[dict], set by main window
        self._current: str | None = None
        self._current_folder: str | None = None
        self._collapsed: set[str] = set()
        self._filtered_collapsed: set[str] = set()
        self._draft = False
        self._snapshot = []
        self._boxes = {}
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(180)
        self._search_timer.timeout.connect(lambda: self._render(reset=True))
        self._restore = QTimer(self)
        self._restore.setSingleShot(True)
        self._restore.timeout.connect(self._restore_position)
        self._position = 0
        self._reveal = False
        self.setStyleSheet(f"""
            QPushButton#ideAddFolder, QPushButton#newInFolder {{
                padding: 0; border: none; background: transparent; border-radius: 6px;
            }}
            QPushButton#ideAddFolder:hover, QPushButton#newInFolder:hover,
            QPushButton#newInFolder:focus {{ background: {theme.SURFACE_3}; }}
            QPushButton#repoBranchHeader[active="true"] {{ color: {theme.ACCENT}; }}
            QFrame#conversationBranchActive {{ background: {theme.ACCENT_DIM}; }}
            QPushButton#conversationBranchTitle {{ font-size: {theme.FONT_SM}px; }}
            QPushButton#conversationBranchTitle:focus {{ color: {theme.ACCENT}; }}
            QLineEdit#conversationFilter {{ font-size: {theme.FONT_SM}px; padding: 4px; }}
        """)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 6, 0, 0)
        layout.setSpacing(4)
        self.new_button = QPushButton("Nueva conversación")
        self.new_button.setObjectName("ideNewConversation")
        self.new_button.setIcon(icon("plus"))
        self.new_button.setIconSize(QSize(16, 16))
        self.new_button.setToolTip("Nueva conversación · Ctrl+N")
        self.new_button.clicked.connect(self.new_requested.emit)
        layout.addWidget(self.new_button)
        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 6, 0, 4)
        title_row.setSpacing(4)
        self.search = QLineEdit()
        self.search.setObjectName("conversationFilter")
        self.search.setPlaceholderText("Buscar título o transcript · Ctrl+Shift+F")
        self.search.setAccessibleName("Buscar por proyecto, conversación, rama, PR o texto del transcript")
        self.search.addAction(icon("search"), QLineEdit.ActionPosition.LeadingPosition)
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter_changed)
        title_row.addWidget(self.search, 1)
        self.add_folder_button = QPushButton()
        self.add_folder_button.setIcon(icon("folder"))
        self.add_folder_button.setObjectName("ideAddFolder")
        self.add_folder_button.setFixedSize(30, 30)
        self.add_folder_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.add_folder_button.setToolTip("Abrir carpeta · Ctrl+O")
        self.add_folder_button.setAccessibleName("Agregar carpeta")
        self.add_folder_button.clicked.connect(self.add_folder_requested.emit)
        title_row.addWidget(self.add_folder_button)
        layout.addLayout(title_row)
        self.hint = QLabel("Aún no hay conversaciones.")
        self.hint.setWordWrap(True)
        self.hint.setContentsMargins(10, 0, 10, 0)
        self.hint.setObjectName("repoMetadata")
        layout.addWidget(self.hint)
        self.scroll = QScrollArea()
        self.scroll.setObjectName("conversationList")
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._body = QWidget()
        self._body_layout = QVBoxLayout(self._body)
        self._body_layout.setContentsMargins(4, 2, 4, 8)
        self._body_layout.setSpacing(2)
        self._body_layout.addStretch(1)
        self.scroll.setWidget(self._body)
        layout.addWidget(self.scroll, 1)
        # Compatibility for tests/callers that poked the old list widget.
        self.list_widget = self.scroll
        self.refresh()

    def set_current(self, session_id: str | None, folder: str | None = None,
                    *, draft=False, reveal=False) -> None:
        self._draft = draft
        self._current = session_id
        if folder is not None:
            self._current_folder = folder
        if reveal:
            self._collapsed.discard(self._current_folder)
            self.search.blockSignals(True)
            self.search.clear()
            self.search.blockSignals(False)
        self.refresh(reveal=reveal)

    def _groups(self) -> list[dict]:
        if self.groups_provider is not None:
            try:
                return list(self.groups_provider() or [])
            except Exception:
                pass
        folder = str(self.controller.working_dir)
        return [{"folder": folder, "label": Path(folder).name or folder,
                 "sessions": self.controller.conversations.list(creation_order=True),
                 "current": True, "running": set()}]

    def refresh(self, *, reveal=False):
        self._snapshot = self._groups()
        self._render(reveal=reveal)

    def _filter_changed(self):
        self._filtered_collapsed.clear()
        self._search_timer.start()

    def _transcript_hits(self, folder, query):
        if len(query) < 2:
            return {}
        try:
            from core.conversations import ConversationStore
            return {hit["session"]: hit for hit in ConversationStore(folder).search_transcripts(query)}
        except Exception:
            return {}

    @staticmethod
    def _pr_label(session):
        return f"PR #{session['pr_number']}" if session.get("pr_number") else ""

    def _render(self, *, reveal=False, reset=False):
        if reset or not self._restore.isActive():
            self._position = 0 if reset else self.scroll.verticalScrollBar().value()
        self._reveal = reveal or (self._reveal and not reset)
        query = self.search.text().strip().casefold()
        previous, self._boxes = self._boxes, {}
        insertions = []
        for group in self._snapshot:
            folder = group["folder"]
            current = folder == self._current_folder
            sessions = list(group.get("sessions") or [])
            if current and self._draft:
                sessions.append({"id": None, "title": "Nueva conversación"})
            if query:
                hits = self._transcript_hits(folder, query)
                group_match = query in str(group.get("label", "")).casefold()
                filtered = []
                for session in sessions:
                    metadata = query in f"{_one_line(session.get('title'))} {session.get('branch', '')} {self._pr_label(session)}".casefold()
                    hit = hits.get(session.get("id"))
                    if group_match or metadata or hit:
                        item = dict(session)
                        if hit:
                            item["_transcript_snippet"] = hit["snippet"]
                            item["_transcript_role"] = hit["role"]
                        filtered.append(item)
                sessions = filtered
                if not sessions:
                    continue
            collapsed = folder in (self._filtered_collapsed if query else self._collapsed)
            visible = dict(group, sessions=sessions)
            key = (visible, collapsed, self._current if current else None)
            old = previous.get(folder)
            if old and old[0] == key:
                _, box = previous.pop(folder)
            else:
                box = self._group_widget(visible, collapsed)
                insertions.append((len(self._boxes), box))
            self._boxes[folder] = (key, box)
        for _, box in previous.values():
            box.hide()
            box.setParent(None)
            box.deleteLater()
        # Discard stale widgets before indexing into the surviving layout.
        for index, box in insertions:
            self._body_layout.insertWidget(index, box)
        if insertions:
            for _, box in self._boxes.values():
                box.raise_()
        self.hint.setText("Sin coincidencias" if query else "Aún no hay proyectos.")
        self.hint.setVisible(not self._boxes)
        self._restore.start(0)

    def _restore_position(self):
        # Rows shown a moment ago still owe the scroll area their height: moving the bar
        # before it is measured clamps the position and leaves a new last row out of view.
        self._body_layout.activate()
        QCoreApplication.sendEvent(self.scroll, QEvent(QEvent.Type.LayoutRequest))
        self.scroll.verticalScrollBar().setValue(self._position)
        if self._reveal:
            self._reveal = False
            active = self._body.findChild(QFrame, "conversationBranchActive")
            if active is not None:
                self.scroll.ensureWidgetVisible(active, 0, 6)

    def _group_widget(self, group: dict, collapsed: bool) -> QWidget:
        folder = str(group.get("folder") or "")
        sessions = list(group.get("sessions") or [])
        running = set(group.get("running") or set())
        box = QFrame()
        box.setObjectName("repoBranchGroup")
        layout = QVBoxLayout(box)
        layout.setContentsMargins(2, 2, 2, 4)
        layout.setSpacing(0)
        heading = QHBoxLayout()
        heading.setSpacing(2)
        label = _one_line(group.get("label") or Path(folder).name or "Sin carpeta")
        marker = "▸" if collapsed else "▾"
        live = f" · {len(running)} corriendo" if running else ""
        total = sum(s["id"] is not None for s in sessions)
        header = _ListButton(f"{marker}  {label}", f"  ·  {total}{live}")
        header.setObjectName("repoBranchHeader")
        header.setProperty("active", bool(group.get("current")))
        header.setToolTip(folder or "Conversaciones sin carpeta")
        header.clicked.connect(lambda _=False, f=folder: self._toggle(f))
        header.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        header.customContextMenuRequested.connect(
            lambda pos: self._popup(self._folder_menu(group), header.mapToGlobal(pos)))
        heading.addWidget(header, 1)
        new = QPushButton()
        new.setObjectName("newInFolder")
        new.setIcon(icon("plus"))
        new.setFixedSize(28, 28)
        new.setCursor(Qt.CursorShape.PointingHandCursor)
        new.setAccessibleName(f"Nueva conversación en {label}")
        new.setToolTip(new.accessibleName())
        new.clicked.connect(lambda: self.new_in_folder.emit(folder))
        heading.addWidget(new)
        layout.addLayout(heading)
        if collapsed:
            return box
        for index, session in enumerate(sessions):
            layout.addWidget(self._branch_row(group, session,
                                              running=session["id"] in running,
                                              last=index == len(sessions) - 1))
        return box

    def _toggle(self, folder: str) -> None:
        collapsed = self._filtered_collapsed if self.search.text().strip() else self._collapsed
        collapsed.symmetric_difference_update({folder})
        self._render()

    @staticmethod
    def _popup(menu, position):
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(position)

    def _branch_row(self, group: dict, session: dict, *, running: bool, last: bool) -> QWidget:
        folder = str(group.get("folder") or "")
        active = session["id"] == self._current and (
            self._current_folder is None or folder == self._current_folder)
        row = QFrame()
        row.setObjectName("conversationBranchActive" if active else "conversationBranch")
        layout = QHBoxLayout(row)
        layout.setContentsMargins(6, 0, 4, 0)
        layout.setSpacing(4)
        layout.addWidget(_BranchGlyph(active=active, running=running, last=last))
        title = _one_line(session.get("title")) or "Sin título"
        button = _ListButton(title)
        button.setObjectName("conversationBranchTitle")
        text_box = QVBoxLayout(); text_box.setContentsMargins(0,0,0,0); text_box.setSpacing(0)
        text_box.addWidget(button)
        snippet = _one_line(session.get("_transcript_snippet"))
        if snippet:
            role = "Tú" if session.get("_transcript_role") == "user" else "Agente"
            label = QLabel(f"{role}: {snippet}")
            label.setObjectName("conversationTranscriptSnippet")
            label.setWordWrap(True)
            label.setStyleSheet(f"color:{theme.TEXT_FAINT};font-size:{theme.FONT_SM}px;padding:0 4px 4px 4px;")
            label.setAccessibleName(f"Coincidencia en transcript: {snippet}")
            text_box.addWidget(label)
        layout.addLayout(text_box, 1)
        if session["id"] is None:
            button.setToolTip("Borrador · se guarda al enviar")
            button.clicked.connect(lambda: self.new_in_folder.emit(folder))
            return row
        branch = _one_line(session.get("branch"))
        pr = session.get("pr_number")
        when = str(session.get("updated") or "")[:16].replace("T", " ")
        model = " · ".join(filter(None, (session.get("provider"), session.get("model"))))
        details = " · ".join(filter(None, (when, "En curso" if running else "", model)))
        lines = (title, branch, details)
        button.setToolTip("<qt>" + "<br>".join(escape(line) for line in lines if line) + "</qt>")
        button.clicked.connect(lambda: self._select(folder, session["id"]))
        for widget in (row, button):
            widget.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            widget.customContextMenuRequested.connect(
                lambda pos, w=widget: self._popup(self._conversation_menu(group, session, running=running),
                                                 w.mapToGlobal(pos)))
        if pr:
            chip = QPushButton(self._pr_label(session))
            chip.setObjectName("conversationPrChip")
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.setToolTip(f"{branch} · PR #{pr} {session.get('pr_state', '')}")
            chip.clicked.connect(lambda: self.pr_requested.emit(folder, int(pr)))
            layout.addWidget(chip)
        return row

    def _conversation_menu(self, group: dict, session: dict, *, running: bool = False) -> QMenu:
        folder = str(group.get("folder") or "")
        session_id = str(session["id"])
        menu = QMenu(self)
        menu.addAction("Abrir", lambda: self._select(folder, session_id))
        menu.addAction("Renombrar…", lambda: self.rename_requested.emit(folder, session_id))
        menu.addAction("Duplicar", lambda: self.duplicate_requested.emit(folder, session_id))
        menu.addSeparator()
        delete = menu.addAction("Eliminar…", lambda: self.delete_requested.emit(folder, session_id))
        if running:
            delete.setEnabled(False)
            delete.setToolTip("Tiene un turno corriendo; espera a que termine o cancélalo.")
        return menu

    def _folder_menu(self, group: dict) -> QMenu:
        folder = str(group.get("folder") or "")
        menu = QMenu(self)
        menu.addAction("Nueva conversación aquí", lambda: self.new_in_folder.emit(folder))
        menu.addAction("Abrir carpeta", lambda: self.folder_open_requested.emit(folder))
        menu.addSeparator()
        remove = menu.addAction("Quitar del sidebar…",
                                lambda: self.folder_remove_requested.emit(folder))
        if group.get("current"):
            # The current workspace always stays in the sidebar; removing its
            # registry link would not hide it, so say so instead of faking it.
            remove.setEnabled(False)
            remove.setToolTip("Es la carpeta abierta ahora; abre otra para poder quitar esta del sidebar.")
        return menu

    def _select(self, folder: str, session_id: str) -> None:
        self.session_selected_in.emit(folder, session_id)
        self.session_selected.emit(session_id)
