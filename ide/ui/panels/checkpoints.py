"""Panel Checkpoints: lo que cambió cada turno, y deshacerlo o rehacerlo."""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (QAbstractItemView, QHBoxLayout, QHeaderView, QLabel,
                               QMessageBox, QPlainTextEdit, QPushButton,
                               QSplitter, QTreeWidget, QTreeWidgetItem,
                               QVBoxLayout, QWidget)

from core import checkpoints

DISCLAIMER = ("Cada turno que cambia archivos deja aquí una copia de cómo estaban. "
              "Solo regresan archivos de este proyecto: no se deshace nada en internet, GitHub, "
              "bases de datos ni programas que ya corrieron. Si un archivo cambió después del turno, "
              "no se toca ninguno.")
STATES = {"applied": "Aplicado", "undone": "Deshecho"}
KINDS = {"created": "nuevo", "modified": "cambiado", "deleted": "borrado"}
OWNERS = {"you": "lo guardaste tú: se queda como está", "both": "lo cambiaron el agente y tú: se queda como está"}


class CheckpointsPanel(QWidget):
    count_changed = Signal(int)

    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.controller = controller
        self.busy_guard = lambda: False
        self._records = []
        layout = QVBoxLayout(self)
        header = QHBoxLayout()
        title = QLabel("Checkpoints")
        title.setObjectName("pageTitle")
        header.addWidget(title)
        header.addStretch()
        self.refresh_button = QPushButton("Actualizar")
        self.refresh_button.clicked.connect(self.refresh)
        header.addWidget(self.refresh_button)
        self.undo_button = QPushButton("Deshacer")
        self.undo_button.setToolTip("Regresa los archivos a como estaban antes de este turno; primero te pregunta")
        self.undo_button.clicked.connect(lambda: self._transition("undo"))
        header.addWidget(self.undo_button)
        self.redo_button = QPushButton("Rehacer")
        self.redo_button.setToolTip("Vuelve a poner los cambios de este turno; primero te pregunta")
        self.redo_button.clicked.connect(lambda: self._transition("redo"))
        header.addWidget(self.redo_button)
        layout.addLayout(header)
        note = QLabel(DISCLAIMER)
        note.setObjectName("pageSubtitle")
        note.setWordWrap(True)
        layout.addWidget(note)
        self.split = QSplitter(Qt.Orientation.Vertical)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Turno", "Estado", "Archivos", "Modelo"])
        self.tree.setRootIsDecorated(False)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        for column in range(3):
            self.tree.header().setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        self.tree.currentItemChanged.connect(self._inspect)
        self.split.addWidget(self.tree)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.split.addWidget(self.details)
        self.split.setStretchFactor(0, 1)
        self.split.setStretchFactor(1, 2)
        layout.addWidget(self.split, 1)
        self._timer = QTimer(self)
        self._timer.setInterval(5000)
        self._timer.timeout.connect(lambda: self.refresh() if self.isVisible() else None)
        self._timer.start()
        self.refresh()

    def _workspace(self):
        return self.controller.working_dir

    @staticmethod
    def _complete(record) -> bool:
        return record.get("completeness") == "complete"

    def refresh(self):
        try:
            records = checkpoints.list_checkpoints(self._workspace())
        except Exception:
            records = []
        if records and records == self._records:
            return          # same list: do not move what the person is reading
        current = self.tree.currentItem()
        selected = current.data(0, Qt.ItemDataRole.UserRole) if current else None
        self._records = records
        self.tree.clear()
        for record in self._records:
            state = STATES.get(record.get("state"), str(record.get("state") or ""))
            if not self._complete(record):
                state = "Incompleto"
            item = QTreeWidgetItem([
                checkpoints.local_time(record.get("started") or record.get("finished") or ""),
                state, str(len(record.get("files", []))), str(record.get("model") or "")])
            item.setData(0, Qt.ItemDataRole.UserRole, record["id"])
            self.tree.addTopLevelItem(item)
            if record["id"] == selected:
                self.tree.setCurrentItem(item)
        if self.tree.currentItem() is None and self.tree.topLevelItemCount():
            self.tree.setCurrentItem(self.tree.topLevelItem(0))
        if not self._records:
            self.details.setPlainText("Todavía no hay ninguno. El próximo turno que cambie archivos aparecerá aquí.")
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
        usable = bool(record) and self._complete(record) and bool(checkpoints.restorable(record))
        self.undo_button.setEnabled(usable and record.get("state") == "applied")
        self.redo_button.setEnabled(usable and record.get("state") == "undone")

    def select_latest(self, state=None):
        """Preselecciona el último checkpoint (opcionalmente por estado)."""
        self.refresh()
        for index in range(self.tree.topLevelItemCount()):
            cid = self.tree.topLevelItem(index).data(0, Qt.ItemDataRole.UserRole)
            record = next((r for r in self._records if r["id"] == cid), None)
            if record and (state is None or record.get("state") == state):
                self.tree.setCurrentItem(self.tree.topLevelItem(index))
                self.tree.scrollToItem(self.tree.topLevelItem(index))
                return record
        return None

    @staticmethod
    def _file_line(entry) -> str:
        owner = OWNERS.get(entry.get("by"))
        return f"- {KINDS.get(entry['kind'], entry['kind'])}: {entry['path']}" + (f"  ({owner})" if owner else "")

    def _inspect(self, current, previous=None):
        self._sync_buttons()
        if current is None:
            return
        cid = current.data(0, Qt.ItemDataRole.UserRole)
        record = next((r for r in self._records if r["id"] == cid), None)
        if record is None:
            return
        lines = []
        if not self._complete(record):
            lines += ["No se puede deshacer: " + checkpoints.explain(record.get("reasons")) + ".", ""]
        lines += [self._file_line(entry) for entry in record.get("files", [])]
        lines.append("")
        try:
            lines.append(checkpoints.diff_preview(self._workspace(), cid))
        except Exception as exc:
            lines.append(f"(no se pudieron leer los cambios: {exc})")
        self.details.setPlainText("\n".join(lines))

    def _transition(self, action):
        record = self._selected()
        if record is None:
            return
        verb = "Deshacer" if action == "undo" else "Rehacer"
        if self.busy_guard():
            QMessageBox.warning(self, "Checkpoints",
                                "El agente está trabajando en este proyecto. Espera a que termine.")
            return
        entries = record.get("files", [])
        files = "\n".join(self._file_line(e) for e in entries[:20])
        if len(entries) > 20:
            files += f"\n… y {len(entries) - 20} más"
        answer = QMessageBox.question(
            self, f"¿{verb} este turno?",
            f"Turno del {checkpoints.local_time(record.get('started') or '')}\n\n{files}\n\n"
            "Si mientras trabajaba el agente cambiaste alguno con otro programa, ese cambio también regresa. "
            "Si alguno cambió después, no se toca ninguno.",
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
