"""Panel Sistemas: lo que ISyCode usa de ISyCo, si responde aquí y qué puede hacer."""
from __future__ import annotations

from PySide6.QtWidgets import (QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QScrollArea,
                               QVBoxLayout, QWidget)

from core.malbolgato_states import state_for
from core.systems_registry import DENIED, probe_all

from .. import theme
from ..background import ask

_TONES = {"disponible": "ok", "presente": "warn", "ausente": "neutral", "roto": "err"}



class SystemsPanel(QWidget):
    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.controller = controller
        self.states = []
        self._probed = self._probing = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)
        top = QHBoxLayout()
        self.cat_label = QLabel("")
        self.cat_label.setObjectName("repoMetadata")
        top.addWidget(self.cat_label, 1)
        self.refresh_button = QPushButton("Comprobar de nuevo")
        self.refresh_button.clicked.connect(self.refresh)
        top.addWidget(self.refresh_button)
        layout.addLayout(top)
        note = QLabel(f"Leer es libre; escribir o actuar pide tu aprobación; {DENIED}.")
        note.setWordWrap(True)
        theme.set_role(note, "muted")
        layout.addWidget(note)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.body = QWidget()
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(0, 0, 0, 0)
        self.body_layout.setSpacing(8)
        scroll.setWidget(self.body)
        layout.addWidget(scroll, 1)
        self.set_activity()

    def set_activity(self, event: str = "", tool: str = "") -> None:
        label = state_for(event, tool)[2]
        if label == "en reposo" and event:
            label = "pensando"
        text = f"Malbolgato: {label}"
        if text != self.cat_label.text():
            self.cat_label.setText(text)

    def showEvent(self, event) -> None:  # noqa: N802 (Qt API)
        super().showEvent(event)
        if not self._probed:
            self.refresh()

    def refresh(self) -> None:
        """Ask each program on another thread: one that hangs must not freeze the window."""
        if self._probing:
            return
        self._probed = self._probing = True
        self.refresh_button.setEnabled(False)
        self.refresh_button.setText("Comprobando…")
        ask(self, probe_all, self._show)

    def _show(self, states, _error=None) -> None:
        states = states or []
        self._probing = False
        self.states = states
        self.refresh_button.setEnabled(True)
        self.refresh_button.setText("Comprobar de nuevo")
        while self.body_layout.count():
            item = self.body_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        for state in states:
            spec = state.spec
            card = QFrame()
            card.setObjectName("statusCard")
            grid = QGridLayout(card)
            grid.setContentsMargins(12, 10, 12, 10)
            grid.setVerticalSpacing(3)
            grid.setColumnStretch(0, 1)
            grid.addWidget(QLabel(spec.name), 0, 0)
            pill = QLabel(state.status)
            theme.set_role(pill, "pill", _TONES.get(state.status, "neutral"))
            grid.addWidget(pill, 0, 1)
            for row, text in enumerate((f"{', '.join(spec.capabilities)} · {spec.boundary}", state.detail), 1):
                line = QLabel(text)
                line.setWordWrap(True)
                theme.set_role(line, "muted")
                grid.addWidget(line, row, 0, 1, 2)
            self.body_layout.addWidget(card)
        self.body_layout.addStretch(1)
