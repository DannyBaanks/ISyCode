"""Panel Sistemas: ISyCo de primera clase, con su frontera y su Malbolgato."""
from __future__ import annotations

from PySide6.QtWidgets import (QHBoxLayout, QLabel, QPushButton, QScrollArea,
                               QVBoxLayout, QWidget, QFrame)

from core.malbolgato_states import state_for
from core.systems_registry import DENIED, probe_all

_DOT = {"disponible": "●", "presente": "◐", "ausente": "○", "roto": "✕"}


class SystemsPanel(QWidget):
    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.controller = controller
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        top = QHBoxLayout()
        self.cat_label = QLabel("Malbolgato: en reposo")
        self.cat_label.setObjectName("repoMetadata")
        top.addWidget(self.cat_label)
        top.addStretch(1)
        refresh = QPushButton("Sondear sistemas")
        refresh.clicked.connect(self.refresh)
        top.addWidget(refresh)
        layout.addLayout(top)
        layout.addWidget(QLabel(
            f"Lectura libre · acción con aprobación explícita · {DENIED}. "
            "Lo ausente se muestra ausente."))
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.body = QWidget()
        self.body_layout = QVBoxLayout(self.body)
        scroll.setWidget(self.body)
        layout.addWidget(scroll, 1)
        self.states = []

    def set_activity(self, event: str = "", tool: str = "") -> None:
        pose, system, label = state_for(event, tool)
        self.cat_label.setText(f"Malbolgato [{pose}]: {label}")

    def refresh(self) -> None:
        self.states = probe_all()
        while self.body_layout.count():
            item = self.body_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        for state in self.states:
            spec = state.spec
            caps = ", ".join(spec.capabilities)
            text = (f"{_DOT.get(state.status, '?')} {spec.name} — {state.status}"
                    f"\n    {caps}\n    Frontera: {spec.boundary} · {DENIED}"
                    f"\n    {state.detail}")
            label = QLabel(text)
            label.setWordWrap(True)
            self.body_layout.addWidget(label)
        self.body_layout.addStretch(1)
        alive = sum(1 for s in self.states if s.available)
        self.set_activity(tool="isymcp" if alive else "")
