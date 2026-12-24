"""Small, manual editor for the currently open local copy."""
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QDialog, QFileDialog, QHBoxLayout, QLineEdit, QListWidget,
                               QListWidgetItem, QSplitter, QVBoxLayout, QWidget)

from core.github_changes import editable
from ui.gh_views import Confirm, DiffPane
from ui.gh_widgets import button, plain
from ui.panels.editor import EditorPanel


class QuickEdit(QDialog):
    refresh = Signal()
    review = Signal(object, str, bool)

    def __init__(self, controller, repo, parent=None):
        super().__init__(parent)
        self.root = controller.working_dir.resolve()
        self.repo = repo
        self.setWindowTitle("Editar y crear commit · " + repo)
        self.resize(1060, 690)
        box = QVBoxLayout(self)
        header = QHBoxLayout()
        header.addWidget(plain(repo, "ghCardTitle"))
        header.addStretch()
        header.addWidget(button("Abrir archivo…", "folder", self.browse))
        header.addWidget(button("Actualizar", "refresh", self.refresh.emit))
        box.addLayout(header)
        split = QSplitter(Qt.Orientation.Horizontal)
        left = QWidget()
        col = QVBoxLayout(left)
        col.setContentsMargins(0, 0, 0, 0)
        col.addWidget(plain("Cambios para el commit", "repoDescription"))
        self.files = QListWidget()
        self.files.setAccessibleName("Archivos modificados. Marca los que quieras incluir.")
        self.files.itemDoubleClicked.connect(lambda item: self.open_path(item.text()))
        col.addWidget(self.files)
        col.addWidget(plain("Doble clic para editar. Marca los archivos que quieras incluir.", "repoMetadata"))
        split.addWidget(left)
        self.editor = EditorPanel(controller)
        split.addWidget(self.editor)
        split.setSizes([270, 760])
        split.setStretchFactor(1, 1)
        box.addWidget(split, 1)
        self.note = plain("Leyendo cambios…", "repoMetadata")
        box.addWidget(self.note)
        actions = QHBoxLayout()
        self.message = QLineEdit()
        self.message.setPlaceholderText("Mensaje del commit")
        self.message.setMaxLength(4000)
        actions.addWidget(self.message, 1)
        actions.addWidget(button("Revisar commit…", "compare", lambda: self.prepare(False)))
        actions.addWidget(button("Commit y push…", "push", lambda: self.prepare(True), variant="primary"))
        box.addLayout(actions)
        self.editor.save_button.clicked.connect(self.after_save)
        self.editor._shortcut_save.activated.connect(self.after_save)
        for child in self.findChildren(type(self.editor.save_button)):
            child.setAutoDefault(False)

    def after_save(self):
        if not self.editor.dirty():
            self.refresh.emit()

    def show_files(self, changes):
        checked = set(self.selection())
        self.files.clear()
        for name, state in changes.items():
            item = QListWidgetItem(name, self.files)
            item.setToolTip("Nuevo" if state == "??" else "Modificado")
            item.setCheckState(Qt.CheckState.Checked if name in checked else Qt.CheckState.Unchecked)
        self.note.setText("Solo se incluyen archivos de texto marcados y guardados. Se omiten archivos sensibles, "
                          "borrados y cambios preparados parcialmente." if changes else
                          "Sin cambios editables. Abre un archivo y guarda con Ctrl+S.")

    def selection(self):
        return [self.files.item(i).text() for i in range(self.files.count())
                if self.files.item(i).checkState() == Qt.CheckState.Checked]

    def browse(self):
        name, _ = QFileDialog.getOpenFileName(self, "Editar un archivo del proyecto", str(self.root))
        if name:
            try:
                self.open_path(str(Path(name).relative_to(self.root)))
            except ValueError:
                self.note.setText("Elige un archivo del proyecto abierto.")

    def open_path(self, name):
        if not editable(self.root, name):
            self.note.setText("Elige un archivo de texto pequeño dentro del proyecto.")
            return
        path = self.root / name
        for i in range(self.editor.file_tabs.count()):
            if self.editor.file_tabs.tabData(i) == str(path):
                self.editor.file_tabs.setCurrentIndex(i)
                return
        if self.editor.open_file(path):
            self.editor.editor.setFocus()

    def prepare(self, push):
        self.editor._sync_current_buffer()
        if any(b["text"] != b["snapshot"] for b in self.editor._buffers.values()):
            self.note.setText("Guarda los cambios abiertos antes de revisar el commit.")
        elif not self.selection() or not self.message.text().strip():
            self.note.setText("Marca al menos un archivo y escribe el mensaje del commit.")
        else:
            self.review.emit(self.selection(), self.message.text().strip(), push)

    def confirm(self, review, message, push):
        dialog = Confirm("Revisar commit", [f"{review.repo} · {review.branch} · {review.head[:8]}", message,
                         "Después podrás confirmar el push por separado." if push else "Se guardará solo en esta PC."],
                         "Crear commit", parent=self)
        pane = DiffPane()
        pane.set_diff(review.diff)
        dialog.box.insertWidget(dialog.box.indexOf(dialog.buttons), pane, 1)
        dialog.resize(960, 620)
        return dialog.exec() == QDialog.DialogCode.Accepted

    def reject(self):
        if self.isEnabled() and self.editor.reset_workspace():
            super().reject()
