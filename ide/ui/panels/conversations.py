"""Conversations as visual branches of their folder/repo.

The folder is the repo (trunk), each conversation a branch node hanging
from it. Visual only: no git branch is created per conversation. A PR chip
appears only when the branch/PR association is actually known.
"""

from pathlib import Path

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QMenu, QPushButton,
                               QScrollArea, QVBoxLayout, QWidget)

from .. import theme
from ..icons import icon


class _BranchGlyph(QWidget):
    """Trunk line + node + curve, like a GitHub branch graph in miniature."""

    def __init__(self, *, active=False, running=False, last=False, parent=None):
        super().__init__(parent)
        self.active, self.running, self.last = active, running, last
        self.setFixedSize(22, 30)

    def paintEvent(self, _event):  # noqa: N802 (Qt API)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        trunk = QColor(theme.ACCENT if self.active else theme.BORDER)
        painter.setPen(QPen(trunk, 2))
        painter.drawLine(7, 0, 7, 15 if self.last else 30)
        painter.drawArc(7, 3, 12, 24, 0, 90 * 16)
        node = QColor(theme.ACCENT if (self.active or self.running) else theme.TEXT_FAINT)
        painter.setBrush(node)
        painter.setPen(QPen(node, 1))
        radius = 4 if self.active else 3
        painter.drawEllipse(19 - radius, 15 - radius, radius * 2, radius * 2)
        if self.running:
            painter.setBrush(QColor(theme.BG))
            painter.drawEllipse(17, 13, 4, 4)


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
        title_row.setContentsMargins(10, 10, 6, 2)
        title_row.setSpacing(4)
        title = QLabel("Repos · conversaciones")
        title.setObjectName("sectionTitle")
        title_row.addWidget(title, 1)
        self.add_folder_button = QPushButton("+")
        self.add_folder_button.setObjectName("ideAddFolder")
        self.add_folder_button.setFixedSize(24, 24)
        self.add_folder_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.add_folder_button.setToolTip("Agregar una carpeta al sidebar")
        self.add_folder_button.setAccessibleName("Agregar carpeta")
        self.add_folder_button.clicked.connect(self.add_folder_requested.emit)
        title_row.addWidget(self.add_folder_button)
        layout.addLayout(title_row)
        self.title = title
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
        self.scroll.setWidget(self._body)
        layout.addWidget(self.scroll, 1)
        # Compatibility for tests/callers that poked the old list widget.
        self.list_widget = self.scroll
        self.refresh()

    def set_current(self, session_id: str | None, folder: str | None = None) -> None:
        self._current = session_id
        if folder is not None:
            self._current_folder = folder
        self.refresh()

    def _groups(self) -> list[dict]:
        if self.groups_provider is not None:
            try:
                return list(self.groups_provider() or [])
            except Exception:
                pass
        folder = str(self.controller.working_dir)
        return [{"folder": folder, "label": Path(folder).name or folder,
                 "sessions": self.controller.conversations.list(),
                 "current": True, "running": set()}]

    def refresh(self):
        bar = self.scroll.verticalScrollBar()
        scroll = bar.value()
        while self._body_layout.count():
            item = self._body_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                # Unparent now: deleteLater alone leaves ghost rows visible
                # (and findable) until Qt processes the deferred delete.
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
        groups = self._groups()
        total = sum(len(g.get("sessions") or []) for g in groups)
        self.hint.setVisible(total == 0)
        for group in groups:
            self._body_layout.addWidget(self._group_widget(group))
        self._body_layout.addStretch(1)
        if scroll:
            # Rebuilding the rows must not throw the list back to the top.
            QTimer.singleShot(0, lambda: bar.setValue(min(scroll, bar.maximum())))

    def _group_widget(self, group: dict) -> QWidget:
        folder = str(group.get("folder") or "")
        sessions = list(group.get("sessions") or [])
        running = set(group.get("running") or set())
        box = QFrame()
        box.setObjectName("repoBranchGroup")
        layout = QVBoxLayout(box)
        layout.setContentsMargins(2, 2, 2, 4)
        layout.setSpacing(1)
        collapsed = folder in self._collapsed
        header = QPushButton()
        header.setObjectName("repoBranchHeader")
        label = group.get("label") or Path(folder).name or "Sin carpeta"
        marker = "▸" if collapsed else "▾"
        live = f" · {len(running)} corriendo" if running else ""
        header.setText(f"{marker}  {label}  ·  {len(sessions)}{live}")
        header.setToolTip(folder or "Conversaciones sin carpeta")
        header.setCursor(Qt.CursorShape.PointingHandCursor)
        header.clicked.connect(lambda _=False, f=folder: self._toggle(f))
        header.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        header.customContextMenuRequested.connect(
            lambda pos, g=group, h=header: self._folder_menu(g).exec(h.mapToGlobal(pos)))
        layout.addWidget(header)
        if collapsed:
            return box
        if not sessions:
            empty = QLabel("    sin conversaciones")
            empty.setObjectName("repoMetadata")
            layout.addWidget(empty)
        for index, session in enumerate(sessions):
            layout.addWidget(self._branch_row(group, session,
                                              running=session["id"] in running,
                                              last=index == len(sessions) - 1))
        return box

    def _toggle(self, folder: str) -> None:
        self._collapsed.symmetric_difference_update({folder})
        self.refresh()

    def _branch_row(self, group: dict, session: dict, *, running: bool, last: bool) -> QWidget:
        folder = str(group.get("folder") or "")
        active = session["id"] == self._current and (
            self._current_folder is None or folder == self._current_folder)
        row = QFrame()
        row.setObjectName("conversationBranchActive" if active else "conversationBranch")
        layout = QHBoxLayout(row)
        layout.setContentsMargins(6, 1, 4, 1)
        layout.setSpacing(4)
        layout.addWidget(_BranchGlyph(active=active, running=running, last=last))
        title = (session.get("title") or "Sin título").strip()
        button = QPushButton(title)
        button.setObjectName("conversationBranchTitle")
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        when = str(session.get("updated") or "")[:16].replace("T", " ")
        state = "corriendo" if running else ""
        button.setToolTip("\n".join(x for x in (title, folder, when, state,
                            f"{session.get('provider','')} · {session.get('model','')}") if x.strip(" ·")))
        button.clicked.connect(lambda _=False, f=folder, s=session["id"]: self._select(f, s))
        for widget in (row, button):
            widget.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            widget.customContextMenuRequested.connect(
                lambda pos, g=group, ses=session, r=running, w=widget:
                self._conversation_menu(g, ses, running=r).exec(w.mapToGlobal(pos)))
        layout.addWidget(button, 1)
        branch = str(session.get("branch") or "").strip()
        pr = session.get("pr_number")
        if branch or pr:
            chip_text = f"{branch} · PR #{pr}" if branch and pr else (f"PR #{pr}" if pr else branch)
            chip = QPushButton(chip_text)
            chip.setObjectName("conversationPrChip")
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            state_text = str(session.get("pr_state") or "")
            chip.setToolTip(f"Rama {branch}" + (f" · PR #{pr} {state_text}" if pr else ""))
            if pr:
                chip.clicked.connect(lambda _=False, f=folder, n=int(pr): self.pr_requested.emit(f, n))
            else:
                chip.setEnabled(False)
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
            # The current workspace always heads the sidebar; removing its
            # registry link would not hide it, so say so instead of faking it.
            remove.setEnabled(False)
            remove.setToolTip("Es la carpeta abierta ahora; abre otra para poder quitar esta del sidebar.")
        return menu

    def _select(self, folder: str, session_id: str) -> None:
        self.session_selected_in.emit(folder, session_id)
        self.session_selected.emit(session_id)
