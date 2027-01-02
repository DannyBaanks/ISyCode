"""El panel de la derecha: navegador, iPhone, terminal y tareas junto a la conversación.

Un riel con los cuatro iconos siempre a la vista lo abre y lo cierra. Cada herramienta vive una sola
vez en la ventana: aquí. El agente puede pedir que se abra para que la persona vea lo que hace,
pero no si ella lo cerró en ese turno ni si tapa una terminal que está usando.
"""
from __future__ import annotations

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QStackedWidget, QToolButton,
                               QVBoxLayout, QWidget)

from . import theme
from .icons import icon

SIDE_TITLES = ("Navegador", "iPhone", "Terminal", "Tareas")
_ICONS = {"Navegador": "globe", "iPhone": "phone", "Terminal": "terminal", "Tareas": "fork"}
SHORTCUTS = {"Navegador": "Ctrl+3", "iPhone": "Ctrl+4", "Terminal": "Ctrl+5", "Tareas": "Ctrl+6"}
TOGGLE_SHORTCUT = "Ctrl+Shift+B"
RAIL_WIDTH = 76
MIN_WIDTH = 360
DEFAULT_WIDTH = 480


class SideRail(QFrame):
    """Los cuatro iconos con su nombre. El punto dice que el agente está usando esa herramienta."""

    picked = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("sideRail")
        self.setFixedWidth(RAIL_WIDTH)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 10, 4, 10)
        layout.setSpacing(4)
        self.buttons: dict[str, QToolButton] = {}
        for title in SIDE_TITLES:
            button = QToolButton()
            button.setObjectName("sideRailButton")
            button.setText(title)
            button.setIcon(icon(_ICONS[title]))
            button.setIconSize(QSize(20, 20))
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            button.setCheckable(True)
            button.setToolTip(f"Abrir o cerrar {title} a la derecha · {SHORTCUTS[title]}")
            button.setAccessibleName(title)
            button.clicked.connect(lambda _checked=False, t=title: self.picked.emit(t))
            self.buttons[title] = button
            layout.addWidget(button)
        layout.addStretch(1)

    def set_current(self, title: str | None) -> None:
        for name, button in self.buttons.items():
            button.setChecked(name == title)

    def set_busy(self, title: str, busy: bool) -> None:
        button = self.buttons[title]
        if button.property("busy") != busy:
            button.setProperty("busy", busy)
            button.setIcon(icon(_ICONS[title], "#a78bfa") if busy else icon(_ICONS[title]))
            theme.repolish(button)


class SidePanel(QFrame):
    closed = Signal()               # la persona lo cerró con la X

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("sidePanel")
        self.setMinimumWidth(MIN_WIDTH)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        head = QHBoxLayout()
        head.setContentsMargins(12, 8, 8, 4)
        self.title = QLabel()
        self.title.setObjectName("sideTitle")
        self.activity = QLabel()
        self.activity.setObjectName("sideActivity")
        self.activity.setTextFormat(Qt.TextFormat.PlainText)
        self.activity.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.close_button = QPushButton()
        self.close_button.setObjectName("browserSmall")
        self.close_button.setIcon(icon("close"))
        self.close_button.setToolTip(f"Cerrar el panel · {TOGGLE_SHORTCUT}")
        self.close_button.setAccessibleName("Cerrar el panel derecho")
        self.close_button.clicked.connect(self.closed)
        head.addWidget(self.title)
        head.addWidget(self.activity, 1)
        head.addWidget(self.close_button)
        layout.addLayout(head)
        self.stack = QStackedWidget()
        layout.addWidget(self.stack, 1)
        self.contents: dict[str, QWidget] = {}
        self.current: str | None = None
        self._away: dict[str, QLabel] = {}
        self._texts: dict[str, str] = {}
        self._quiet = QTimer(self)
        self._quiet.setSingleShot(True)
        self._quiet.setInterval(5000)
        self._quiet.timeout.connect(lambda: [self.say(title, "") for title in list(self._texts)])

    def add(self, title: str, content: QWidget) -> None:
        self.contents[title] = content
        self.stack.addWidget(content)

    def show_title(self, title: str) -> None:
        self.current = title
        self.title.setText(title)
        self.activity.setText(self._texts.get(title, ""))
        self.stack.setCurrentWidget(self._away.get(title) or self.contents[title])

    def say(self, title: str, text: str) -> None:
        """Lo que hace el agente ahora mismo; se borra solo cuando deja de hacer cosas."""
        self._texts[title] = f"El agente: {text}" if text else ""
        if title == self.current:
            self.activity.setText(self._texts[title])
            self.activity.setToolTip(text)
        if text:
            self._quiet.start()

    def lend(self, title: str) -> None:
        """Está en su propia ventana: aquí queda dicho, no un hueco."""
        self.stack.removeWidget(self.contents[title])
        note = QLabel(f"{title} está en su propia ventana.\nCiérrala para que vuelva aquí.")
        note.setAlignment(Qt.AlignmentFlag.AlignCenter)
        theme.set_role(note, "muted")
        self._away[title] = note
        self.stack.addWidget(note)
        if self.current == title:
            self.stack.setCurrentWidget(note)

    def take_back(self, title: str) -> None:
        note = self._away.pop(title, None)
        self.stack.addWidget(self.contents[title])
        if note is not None:
            self.stack.removeWidget(note)
            note.deleteLater()
        if self.current == title:
            self.stack.setCurrentWidget(self.contents[title])
            self.contents[title].show()
