"""Small, manual editor for the currently open local copy."""
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QDialog, QFileDialog, QHBoxLayout, QListWidget,
                               QListWidgetItem, QSplitter, QVBoxLayout, QWidget)

from core.github_changes import editable
from ui.gh_commit import WORDS
from ui.gh_widgets import button, plain
from ui.panels.editor import EditorPanel


class QuickEdit(QDialog):
    refresh = Signal()
    commit = Signal()

    def __init__(self, controller, repo, parent=None):
        super().__init__(parent)
        self.root = controller.working_dir.resolve()
        self.repo = repo
        self.setWindowTitle("Editar archivos · " + repo)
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
        col.addWidget(plain("Archivos con cambios", "repoDescription"))
        self.files = QListWidget()
        self.files.setAccessibleName("Archivos con cambios")
        self.files.itemDoubleClicked.connect(lambda item: self.open_path(item.text()))
        col.addWidget(self.files)
        col.addWidget(plain("Doble clic para editar.", "repoMetadata"))
        split.addWidget(left)
        self.editor = EditorPanel(controller)
        split.addWidget(self.editor)
        split.setSizes([270, 760])
        split.setStretchFactor(1, 1)
        box.addWidget(split, 1)
        actions = QHBoxLayout()
        self.note = plain("Leyendo cambios…", "repoMetadata")
        actions.addWidget(self.note, 1)
        self.commit_button = button("Crear commit…", "commit", self.finish, variant="primary")
        self.commit_button.setEnabled(False)
        actions.addWidget(self.commit_button)
        box.addLayout(actions)
        self.editor.save_button.clicked.connect(self.after_save)
        self.editor._shortcut_save.activated.connect(self.after_save)
        for child in self.findChildren(type(self.editor.save_button)):
            child.setAutoDefault(False)

    def after_save(self):
        if not self.editor.dirty():
            self.refresh.emit()

    def show_files(self, changes):
        self.files.clear()
        for name, state in changes.items():
            QListWidgetItem(name, self.files).setToolTip(WORDS.get(state, "cambia"))
        self.commit_button.setEnabled(bool(changes))
        self.note.setText("Abre cualquier archivo de texto y guarda con Ctrl+S.")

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

    def finish(self):
        """Leave the editor for the window of the commit, after the usual question about unsaved files."""
        if self.editor.reset_workspace():
            super().reject()
            self.commit.emit()

    def reject(self):
        if self.isEnabled() and self.editor.reset_workspace():
            super().reject()
