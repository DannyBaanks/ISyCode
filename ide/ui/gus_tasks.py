"""Task board and single-use delegation choice, shared with the chat."""
import sqlite3

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QComboBox, QLabel,
                               QListWidget, QListWidgetItem, QPushButton, QTextBrowser, QSizePolicy)
from core.gus import choices, task_rows
from . import theme
from .icons import icon

STATUS = {"waiting":"Elige modelo", "queued":"En cola", "running":"En curso", "done":"Entregada",
          "failed":"Falló", "timeout":"Tiempo agotado", "budget":"Límite alcanzado",
          "rejected":"Rechazada", "cancelled":"Detenida", "interrupted":"Interrumpida"}


class ModelChoice(QWidget):
    def __init__(self, connections, accept):
        super().__init__()
        self.pairs = choices({"connections": connections})
        self.provider, self.model = QComboBox(), QComboBox()
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 4, 12, 6)
        for field, label in ((self.provider, "Proveedor"), (self.model, "ID del modelo")):
            field.setAccessibleName(label)
            field.setPlaceholderText(label)
            field.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            field.setToolTip(label)
            field.currentTextChanged.connect(lambda text, f=field, title=label: f.setToolTip(text or title))
            layout.addWidget(field, 2 if field is self.provider else 3)
        self.provider.addItems(sorted({p for p, _ in self.pairs}))
        self.provider.setCurrentIndex(-1)
        def load():
            self.model.clear()
            self.model.addItems(sorted(m for p, m in self.pairs if p == self.provider.currentText()))
            self.model.setCurrentIndex(-1)
        self.provider.currentIndexChanged.connect(load)
        self.model.currentIndexChanged.connect(lambda: accept.setEnabled(self.value() in self.pairs))
        accept.setText("Aceptar y enviar")
        accept.setToolTip("Enviar este encargo una vez al modelo elegido")
        accept.setEnabled(False)
        if not self.pairs:
            layout.addWidget(QLabel("Configura un modelo en Conexiones."))

    def value(self):
        return self.provider.currentText(), self.model.currentText()


class GusTasks(QWidget):
    def __init__(self, window):
        super().__init__()
        self.main = window
        self.rows = []
        self.previous = None
        self.workspace = None
        box = QVBoxLayout(self)
        box.setContentsMargins(14, 10, 14, 12)
        box.setSpacing(10)
        top = QHBoxLayout()
        title = QLabel("GUS")
        theme.set_role(title, "pageTitle")
        top.addWidget(title)
        top.addStretch()
        new = QPushButton("Pedir a GUS")
        new.setIcon(icon("plus"))
        new.clicked.connect(self.create)
        top.addWidget(new)
        box.addLayout(top)
        self.filter = QComboBox()
        self.filter.addItems(["Todas las tareas", "Activas", "Finalizadas"])
        self.filter.currentIndexChanged.connect(self.refresh)
        box.addWidget(self.filter)
        self.listing = QListWidget()
        self.listing.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.listing.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.listing.currentRowChanged.connect(self.select)
        box.addWidget(self.listing, 3)
        self.info = QTextBrowser()
        self.info.setOpenLinks(False)
        box.addWidget(self.info, 2)
        actions = QHBoxLayout()
        self.chat = QPushButton("Abrir chat")
        self.chat.clicked.connect(self.open_chat)
        self.stop = QPushButton("Detener turno")
        self.stop.clicked.connect(self.stop_turn)
        actions.addWidget(self.chat)
        actions.addWidget(self.stop)
        box.addLayout(actions)
        timer = QTimer(self)
        timer.timeout.connect(self.refresh)
        timer.start(1200)

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()

    def create(self):
        # Una sola conversación larga de GUS: pedir otra tarea no crea otro chat.
        self.main._open_gus_home()

    def refresh(self):
        if not self.isVisible():
            return
        try:
            self.workspace = self.main.controller.working_dir
            rows = task_rows(self.main.controller.conversations)
        except (ValueError, OSError, sqlite3.Error):
            self.previous = None
            self.listing.clear()
            self.info.setPlainText("No se pudo leer el historial del proyecto.")
            return
        active = {"running", "queued", "waiting"}
        index = self.filter.currentIndex()
        rows = [r for r in rows if index == 0 or (r["status"] in active) == (index == 1)]
        if (rows,index) == self.previous:
            return
        current = self.selected()
        self.previous = (rows,index)
        self.rows = rows
        self.listing.clear()
        selected = 0
        for i, row in enumerate(rows):
            if current and row["id"] == current["id"]:
                selected = i
            status = row["status"]
            color = theme.WARN if status == "waiting" else theme.ACCENT if status in active else (
                theme.OK if status == "done" else theme.TEXT_FAINT)
            symbol = "ok" if status == "done" else "run" if status in active else "none"
            item = QListWidgetItem(icon(symbol, color), STATUS[status] + "  ·  " +
                                   (row["model"] or row["mode"].upper()) + "\n" + " ".join(row["task"].split()))
            item.setToolTip(row["task"])
            self.listing.addItem(item)
        self.listing.setCurrentRow(selected if rows else -1)
        self.select()

    def selected(self):
        if self.main.controller.working_dir != self.workspace:
            return None
        i = self.listing.currentRow()
        return self.rows[i] if 0 <= i < len(self.rows) else None

    def select(self, *_):
        r = self.selected()
        self.chat.setEnabled(bool(r))
        self.stop.setEnabled(bool(r and r["status"] in {"waiting","running","queued"}))
        if r:
            who = f"{r['provider']} · {r['model']}" if r["provider"] else STATUS[r["status"]]
            self.info.setPlainText(f"GUS · {r['coordinator']}\n{who} · {r['mode'].upper()}\n\n{r['task']}\n\n{r['result']}")
        else:
            self.info.setPlainText("Sin tareas en esta vista.\n\nEscribe tu objetivo en el chat con GUS activado. Antes de cada envío podrás elegir quién se encarga.")

    def open_chat(self):
        r = self.selected()
        if r:
            self.main._select_sidebar_session(str(self.main.controller.working_dir), r["session"])

    def stop_turn(self):
        r = self.selected()
        if r:
            self.main.mobile.stop(str(self.main.controller.working_dir), r["session"])
