"""Monitor de procesos: todo lo que el IDE lanza, bonito y en vivo.

Lee el registro central de ``core.processes``; no lanza nada por su cuenta.
Cada tarjeta es un proceso u operación: qué es, en qué carpeta, cuánto lleva,
cómo terminó y su log. Cancelar solo toca procesos que lanzó el IDE.
"""
from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (QComboBox, QFrame, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
                               QPlainTextEdit, QPushButton, QScrollArea, QVBoxLayout, QWidget)

from core.processes import REGISTRY

from .. import theme
from ..gh_widgets import plain
from ..icons import icon

STATES = {"queued": ("en cola", "warn"), "running": ("corriendo", "run"), "done": ("terminado", "ok"),
          "error": ("error", "err"), "cancelled": ("cancelado", "neutral")}
EDGE = {"queued": theme.WARN, "running": theme.ACCENT, "done": theme.OK,
        "error": theme.ERR, "cancelled": theme.BORDER}
TOOL_ICON = {"Git": "branch", "gh": "github", "Terminal": "terminal"}
HUNG_AFTER = 15        # seconds without output before it looks hung, not busy


def _clock(seconds: float) -> str:
    seconds = max(0, int(seconds))
    return f"{seconds // 60}:{seconds % 60:02d}" if seconds >= 60 else f"{seconds} s"


class _Card(QFrame):
    def __init__(self, record, panel):
        super().__init__()
        self.setObjectName("ghCard")
        self.record_id = record.id
        self.panel = panel
        box = QVBoxLayout(self)
        box.setContentsMargins(14, 10, 14, 10)
        box.setSpacing(4)
        top = QHBoxLayout()
        top.setSpacing(8)
        self.mark = QLabel()
        top.addWidget(self.mark)
        self.title = plain("", "ghCardTitle")
        top.addWidget(self.title, 1)
        self.pill = QLabel("")
        top.addWidget(self.pill)
        self.cancel = QPushButton("Cancelar")
        self.cancel.setProperty("variant", "ghost")
        self.cancel.clicked.connect(lambda: panel.cancel(self.record_id))
        top.addWidget(self.cancel)
        box.addLayout(top)
        self.detail = plain("", "repoMetadata")
        box.addWidget(self.detail)
        self.toggle = QPushButton("Ver log")
        self.toggle.setProperty("variant", "ghost")
        self.toggle.clicked.connect(self._toggle)
        box.addWidget(self.toggle, 0)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(400)
        self.log.setStyleSheet(f"background: {theme.BG}; color: {theme.TEXT_DIM}; border: 1px solid {theme.BORDER_SOFT};"
                               f" border-radius: 8px; font-family: {theme.MONO}; font-size: {theme.FONT_XS}px;")
        self.log.hide()
        box.addWidget(self.log)
        self._shown_log = None
        self._look = None

    def _toggle(self):
        self.log.setVisible(not self.log.isVisible())
        self.toggle.setText("Ocultar log" if self.log.isVisible() else "Ver log")

    def show_record(self, record, now: float) -> None:
        word, tone = STATES.get(record.state, (record.state, "neutral"))
        hung = record.state == "running" and record.silent_for(now) > HUNG_AFTER
        if hung:
            word, tone = f"sin salida hace {_clock(record.silent_for(now))}", "warn"
        look = (record.state, hung, tone, record.tool, record.label, theme.BG)
        if look != self._look:  # a new style sheet costs about 2 ms a card; most cards are finished and never change
            self._look = look
            self.setStyleSheet(f"QFrame#ghCard {{ border-left: 3px solid {theme.WARN if hung else EDGE.get(record.state, theme.BORDER)}; }}")
            self.mark.setPixmap(icon(TOOL_ICON.get(record.tool, "run"),
                                     theme.SYN_KEYWORD if record.tool == "gh" else theme.OK if record.tool == "Git" else theme.TEXT_DIM,
                                     20).pixmap(20, 20))
            self.title.setText(record.label)
            theme.set_role(self.pill, "pill", tone)
        self.pill.setText(f"  {word}  ")
        where = record.repo
        home = str(Path.home())
        if where.startswith(home + "/"):
            where = "~" + where[len(home):]
        bits = [where or "sin carpeta", f"lleva {_clock(record.elapsed(now))}" if record.active
                else f"duró {_clock(record.elapsed(now))}"]
        if record.pid:
            bits.append(f"pid {record.pid}")
        if record.exit_code is not None and not record.active:
            bits.append(f"salida {record.exit_code}")
        bits.append(time.strftime("%H:%M:%S", time.localtime(time.time() - record.elapsed(now))))
        self.detail.setText(" · ".join(bits))
        self.cancel.setVisible(record.active)
        self.toggle.setVisible(bool(record.log))
        if record.log != self._shown_log:
            self._shown_log = record.log
            self.log.setPlainText(record.log.rstrip() or "(sin salida todavía)")
            bar = self.log.verticalScrollBar()
            bar.setValue(bar.maximum())


class ProcessesPanel(QWidget):
    def __init__(self, controller=None, parent=None):
        super().__init__(parent)
        self.controller = controller
        self.registry = REGISTRY
        self._cards: dict[int, _Card] = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(10)
        head = QHBoxLayout()
        title = QLabel("Procesos")
        title.setObjectName("pageTitle")
        head.addWidget(title)
        self.summary = plain("", "repoMetadata")
        head.addWidget(self.summary, 1)
        self.clear = QPushButton("Limpiar terminados")
        self.clear.clicked.connect(lambda: (self.registry.clear_finished(), self.refresh()))
        head.addWidget(self.clear)
        layout.addLayout(head)
        note = plain("Malbolgato vigila: cada llamada del IDE corre en su propio proceso y queda aquí, "
                     "con su log y sin secretos. Cancelar solo toca lo que lanzó el IDE.", "repoMetadata")
        layout.addWidget(note)
        filters = QHBoxLayout()
        self.state_filter = QComboBox()
        self.state_filter.addItem("Todos", "")
        self.state_filter.addItem("Activos", "active")
        for key, (word, _tone) in STATES.items():
            self.state_filter.addItem(word.capitalize(), key)
        self.state_filter.currentIndexChanged.connect(lambda _i: self.refresh())
        filters.addWidget(self.state_filter)
        self.repo_filter = QLineEdit()
        self.repo_filter.setPlaceholderText("Filtrar por carpeta o herramienta…")
        self.repo_filter.setClearButtonEnabled(True)
        self.repo_filter.textChanged.connect(lambda _t: self.refresh())
        filters.addWidget(self.repo_filter, 1)
        layout.addLayout(filters)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.body = QWidget()
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(0, 0, 6, 0)
        self.body_layout.setSpacing(8)
        self.empty = plain("Todavía no corre nada. Cuando el IDE llame a Git, gh o una herramienta, saldrá aquí.", "repoMetadata")
        self.body_layout.addWidget(self.empty)
        self.body_layout.addStretch(1)
        scroll.setWidget(self.body)
        layout.addWidget(scroll, 1)
        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self.refresh)  # the cards are made when it is first shown

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh()
        self._timer.start()

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self._timer.stop()  # nobody is looking: 120 cards twice a second made the whole window heavy

    def _passes(self, record) -> bool:
        wanted = self.state_filter.currentData()
        if wanted == "active" and not record.active:
            return False
        if wanted and wanted != "active" and record.state != wanted:
            return False
        needle = self.repo_filter.text().strip().casefold()
        return not needle or needle in (record.repo + " " + record.tool + " " + record.label).casefold()

    def refresh(self) -> None:
        records = self.registry.snapshot()
        now = time.monotonic()
        active = sum(1 for record in records if record.active)
        self.summary.setText(f"{active} activo{'s' if active != 1 else ''} · {len(records)} en el registro")
        self.clear.setEnabled(any(not record.active for record in records))
        seen = set()
        for record in records:
            seen.add(record.id)
            card = self._cards.get(record.id)
            if card is None:
                card = self._cards[record.id] = _Card(record, self)
                self.body_layout.insertWidget(self.body_layout.count() - 1, card)
            card.show_record(record, now)
            card.setVisible(self._passes(record))
        for gone in [key for key in self._cards if key not in seen]:
            self._cards.pop(gone).deleteLater()
        self.empty.setVisible(not records)

    def cancel(self, record_id: int) -> None:
        record = next((r for r in self.registry.snapshot() if r.id == record_id), None)
        if record is None or not record.active:
            return
        if record.mutating:
            answer = QMessageBox.question(
                self, "Cancelar proceso",
                f"«{record.label}» está escribiendo en {record.repo or 'GitHub'}. "
                "Cancelarlo puede dejar la operación a medias. ¿Cancelarlo de todos modos?")
            if answer != QMessageBox.StandardButton.Yes:
                return
        self.registry.cancel(record_id)
        self.refresh()
