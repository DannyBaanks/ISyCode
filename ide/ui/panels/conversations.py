"""Conversation selection; technical resident sessions are shown elsewhere."""

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import QLabel, QListWidget, QListWidgetItem, QPushButton, QVBoxLayout, QWidget

from ..icons import icon


class ConversationsPanel(QWidget):
    session_selected = Signal(str)
    new_requested = Signal()

    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.controller = controller
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 6, 0, 0)
        layout.setSpacing(4)
        # Lives in the sidebar, like the chat history in Claude or ChatGPT.
        self.new_button = QPushButton("Nueva conversación")
        self.new_button.setObjectName("ideNewConversation")
        self.new_button.setIcon(icon("plus"))
        self.new_button.setIconSize(QSize(16, 16))
        self.new_button.setToolTip("Nueva conversación · Ctrl+N")
        self.new_button.clicked.connect(self.new_requested.emit)
        layout.addWidget(self.new_button)
        title = QLabel("Recientes")
        title.setObjectName("sectionTitle")
        title.setContentsMargins(10, 10, 0, 2)
        layout.addWidget(title)
        self.title = title
        self._current: str | None = None
        self.list_widget = QListWidget()
        self.list_widget.setObjectName("conversationList")
        self.list_widget.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.list_widget.setWordWrap(False)
        self.list_widget.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list_widget.setSpacing(2)
        self.list_widget.itemActivated.connect(lambda item: self.session_selected.emit(item.data(Qt.ItemDataRole.UserRole)))
        self.list_widget.itemClicked.connect(lambda item: self.session_selected.emit(item.data(Qt.ItemDataRole.UserRole)))
        self.hint = QLabel("Aún no hay conversaciones en este proyecto.")
        self.hint.setWordWrap(True)
        self.hint.setContentsMargins(10, 0, 10, 0)
        self.hint.setObjectName("repoMetadata")
        layout.addWidget(self.hint)
        layout.addWidget(self.list_widget, 1)
        self.refresh()

    def set_current(self, session_id: str | None) -> None:
        """Mark the open conversation so the list shows where the user is."""
        self._current = session_id
        self.list_widget.clearSelection()
        for row in range(self.list_widget.count()):
            item = self.list_widget.item(row)
            if session_id and item.data(Qt.ItemDataRole.UserRole) == session_id:
                self.list_widget.setCurrentItem(item)
                return
        self.list_widget.setCurrentRow(-1)

    def refresh(self):
        self.list_widget.blockSignals(True)
        self.list_widget.clear()
        for session in self.controller.conversations.list():
            title = (session["title"] or "Sin título").strip()
            item = QListWidgetItem(title)
            item.setData(Qt.ItemDataRole.UserRole, session["id"])
            when = session["updated"][:16].replace("T", " ")
            item.setToolTip(f"{title}\n{when} · {session['provider']} · {session['model']}")
            self.list_widget.addItem(item)
        self.list_widget.blockSignals(False)
        self.hint.setVisible(self.list_widget.count() == 0)
        self.set_current(self._current)
