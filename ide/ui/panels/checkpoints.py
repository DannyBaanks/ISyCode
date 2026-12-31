"""Panel Checkpoints: timeline por turno con undo/redo fail-closed."""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (QAbstractItemView, QHBoxLayout, QLabel,
                               QMessageBox, QPlainTextEdit, QPushButton,
                               QSplitter, QTreeWidget, QTreeWidgetItem,
                               QVBoxLayout, QWidget)

from core import checkpoints

DISCLAIMER = ("Solo se deshacen archivos capturados de este workspace. "
              "NO deshace red, GitHub, bases de datos, procesos ni efectos "
              "externos, ni archivos excluidos (sensibles, .git, generados, "
              "symlinks, binarios/grandes). Si un archivo cambio despues "
              "del turno, undo/redo se niega sin tocar nada.")


class CheckpointsPanel(QWidget):
    count_changed = Signal(int)

    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.controller = controller
        self.busy_guard = lambda: False
        self._records = []
        layout = QVBoxLayout(self)
        header = QHBoxLayout()
        header.addWidget(QLabel("CHECKPOINTS · UNDO/REDO POR TURNO"))
        header.addStretch()
        self.refresh_button = QPushButton("Actualizar")
        self.refresh_button.clicked.connect(self.refresh)
        header.addWidget(self.refresh_button)
        self.undo_button = QPushButton("Undo")
        self.undo_button.setToolTip("Deshacer el checkpoint seleccionado (con aprobacion)")
        self.undo_button.clicked.connect(lambda: self._transition("undo"))
        header.addWidget(self.undo_button)
        self.redo_button = QPushButton("Redo")
        self.redo_button.setToolTip("Rehacer el checkpoint seleccionado (con aprobacion)")
        self.redo_button.clicked.connect(lambda: self._transition("redo"))
        header.addWidget(self.redo_button)
        layout.addLayout(header)
        note = QLabel(DISCLAIMER)
        note.setWordWrap(True)
        layout.addWidget(note)
        self.split = QSplitter(Qt.Orientation.Vertical)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Turno", "Estado", "Archivos", "Sesion", "Modelo"])
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tree.currentItemChanged.connect(self._inspect)
        self.split.addWidget(self.tree)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.split.addWidget(self.details)
        layout.addWidget(self.split, 1)
        self._timer = QTimer(self)
        self._timer.setInterval(5000)
        self._timer.timeout.connect(lambda: self.refresh() if self.isVisible() else None)
        self._timer.start()
        self.refresh()

    def _workspace(self):
        return self.controller.working_dir

    def refresh(self):
        current = self.tree.currentItem()
        selected = current.data(0, Qt.ItemDataRole.UserRole) if current else None
        try:
            self._records = checkpoints.list_checkpoints(self._workspace())
        except Exception:
            self._records = []
        self.tree.clear()
        for record in self._records:
            estado = record.get("state", "")
            if record.get("completeness") != "complete":
                estado += " · PARTIAL"
            item = QTreeWidgetItem([
                str(record.get("title") or record.get("finished") or record["id"]),
                estado, str(len(record.get("files", []))),
                str(record.get("session") or "")[:12],
                str(record.get("model") or "")])
            item.setData(0, Qt.ItemDataRole.UserRole, record["id"])
            item.setToolTip(0, record["id"])
            self.tree.addTopLevelItem(item)
            if record["id"] == selected:
                self.tree.setCurrentItem(item)
        if self.tree.currentItem() is None and self.tree.topLevelItemCount():
            self.tree.setCurrentItem(self.tree.topLevelItem(0))
        if not self._records:
            self.details.setPlainText(
                "Todavia no hay checkpoints. Cada turno que cree, modifique o "
                "borre archivos capturados dejara uno aqui.")
        self.count_changed.emit(sum(1 for r in self._records
                                    if r.get("state") == "applied"))
        self._sync_buttons()

    def _selected(self):
        item = self.tree.currentItem()
        if item is None:
            return None
        cid = item.data(0, Qt.ItemDataRole.UserRole)
        return next((r for r in self._records if r["id"] == cid), None)

    def _sync_buttons(self):
        record = self._selected()
        complete = bool(record) and record.get("completeness") == "complete"
        self.undo_button.setEnabled(complete and record.get("state") == "applied")
        self.redo_button.setEnabled(complete and record.get("state") == "undone")

    def select_latest(self, state=None):
        """Preselecciona el ultimo checkpoint (opcionalmente por estado)."""
        self.refresh()
        for index in range(self.tree.topLevelItemCount()):
            cid = self.tree.topLevelItem(index).data(0, Qt.ItemDataRole.UserRole)
            record = next((r for r in self._records if r["id"] == cid), None)
            if record and (state is None or record.get("state") == state):
                self.tree.setCurrentItem(self.tree.topLevelItem(index))
                self.tree.scrollToItem(self.tree.topLevelItem(index))
                return record
        return None

    def _inspect(self, current, previous=None):
        self._sync_buttons()
        if current is None:
            return
        cid = current.data(0, Qt.ItemDataRole.UserRole)
        record = next((r for r in self._records if r["id"] == cid), None)
        if record is None:
            return
        lines = [f"Checkpoint {record['id']}",
                 f"Estado: {record.get('state')} · {record.get('completeness')}",
                 f"Turno: {record.get('started')} -> {record.get('finished')}",
                 f"Sesion: {record.get('session') or '-'} · "
                 f"{record.get('provider') or '-'} / {record.get('model') or '-'}",
                 f"Prompt: hash {str(record.get('prompt_hash') or '')[:12]} "
                 f"({record.get('prompt_len', 0)} caracteres, no se guarda)"]
        if record.get("reasons"):
            lines.append("PARTIAL/UNAVAILABLE, undo denegado: "
                         + "; ".join(record["reasons"]))
        for entry in record.get("files", []):
            lines.append(f"- {entry['kind']}: {entry['path']}")
        lines.append("")
        try:
            lines.append(checkpoints.diff_preview(self._workspace(), cid))
        except Exception as exc:
            lines.append(f"(diff no disponible: {exc})")
        self.details.setPlainText("\n".join(lines))

    def _transition(self, action):
        record = self._selected()
        if record is None:
            return
        if self.busy_guard():
            QMessageBox.warning(self, "Checkpoints",
                                "Hay un turno corriendo en este workspace; "
                                "espera a que termine para undo/redo.")
            return
        files = "\n".join(f"- {e['kind']}: {e['path']}"
                          for e in record.get("files", [])[:20])
        answer = QMessageBox.question(
            self, f"¿{action.capitalize()} de este turno?",
            f"Checkpoint {record['id']}\n{record.get('title', '')}\n\n"
            f"Archivos:\n{files}\n\n{DISCLAIMER}\n\n"
            "Solo aplica si el estado actual coincide exacto con el "
            "esperado en todos los archivos.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel)
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            fn = checkpoints.undo if action == "undo" else checkpoints.redo
            fn(self._workspace(), record["id"], approved=True)
        except checkpoints.CheckpointError as exc:
            QMessageBox.warning(self, "Checkpoints", str(exc))
        self.refresh()
