"""The commit of a folder in one window: what goes in, what changes, its name and where it goes."""
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import QComboBox, QDialog, QHBoxLayout, QListWidget, QListWidgetItem, QSplitter, QVBoxLayout, QWidget

from ui.gh_views import many
from ui.gh_widgets import DiffView, button, plain, split_diff

WORDS = {"??": "nuevo", "A ": "nuevo", " D": "borrado", "D ": "borrado"}


class CommitDialog(QDialog):
    """It is also the confirmation: nothing is written until one of the two last buttons is pressed."""

    review_needed = Signal(object)          # paths
    names_needed = Signal()
    accepted_with = Signal(object, str, bool)   # review, message, push
    ignore_requested = Signal(object, str)      # excluded paths, "gitignore" | "exclude"

    def __init__(self, repo: str, folder: str, *, who="", main=False, waiting=0, can_push=True, model="", parent=None):
        super().__init__(parent)
        self.setWindowTitle("Crear commit · " + repo)
        self.resize(1040, 680)
        self.repo, self.who, self.main, self.waiting = repo, who, main, waiting
        self.review = None
        self._failure = ""
        self.offered = ""
        self._parts: dict[str, str] = {}
        box = QVBoxLayout(self)
        box.setContentsMargins(24, 20, 24, 18)
        box.setSpacing(12)
        box.addWidget(plain(repo, "ghCardTitle"))
        self.where = plain(folder, "repoMetadata")
        box.addWidget(self.where)
        split = QSplitter(Qt.Orientation.Horizontal)
        split.setChildrenCollapsible(False)
        left = QWidget()
        column = QVBoxLayout(left)
        column.setContentsMargins(0, 0, 8, 0)
        self.count = plain("Leyendo los cambios…", "repoDescription")
        column.addWidget(self.count)
        pick = QHBoxLayout()
        self.all_button = button("Seleccionar todos", "check", lambda: self._pick(True), variant="ghost",
                                 tip="Marca todos los archivos que sí caben en el commit")
        self.none_button = button("Ninguno", action=lambda: self._pick(False), variant="ghost")
        pick.addWidget(self.all_button)
        pick.addWidget(self.none_button)
        pick.addStretch(1)
        column.addLayout(pick)
        self.files = QListWidget()
        self.files.setObjectName("ghFolders")
        self.files.setAccessibleName("Archivos con cambios. Los marcados entran en el commit.")
        self.files.currentItemChanged.connect(lambda item, _old: self._show_file(item))
        self.files.itemChanged.connect(self._checked)
        column.addWidget(self.files, 1)
        self.left_out = plain("", "repoMetadata")
        self.left_out.hide()
        column.addWidget(self.left_out)
        self.left: dict[str, str] = {}
        self.excluded = QListWidget()
        self.excluded.setObjectName("ghFolders")
        self.excluded.setAccessibleName("Archivos que no caben en un commit. Selecciona para ignorarlos.")
        self.excluded.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        self.excluded.setMaximumHeight(110)
        self.excluded.hide()
        column.addWidget(self.excluded)
        ignore_row = QHBoxLayout()
        self.ignore_all = button("Añadir a .gitignore…", "eye", lambda: self._ignore("gitignore"), variant="ghost",
                                 tip="Ignora lo seleccionado (o todo lo excluido) para todos: se commitea el .gitignore")
        self.ignore_local = button("Solo en esta PC…", action=lambda: self._ignore("exclude"), variant="ghost",
                                   tip="Ignora solo aquí, en .git/info/exclude, sin tocar el repositorio")
        for made in (self.ignore_all, self.ignore_local):
            made.hide()
            ignore_row.addWidget(made)
        column.addLayout(ignore_row)
        split.addWidget(left)
        self.view = DiffView()
        split.addWidget(self.view)
        split.setSizes([320, 700])
        split.setStretchFactor(1, 1)
        box.addWidget(split, 1)
        row = QHBoxLayout()
        self.message = QComboBox()
        self.message.setEditable(True)
        self.message.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.message.setAccessibleName("Nombre del commit")
        self.message.lineEdit().setPlaceholderText("Nombre del commit")
        self.message.lineEdit().setMaxLength(500)
        self.message.setCompleter(None)
        self.message.editTextChanged.connect(lambda _text: self._controls())
        row.addWidget(self.message, 1)
        self.think = button("Sugerir con IA", "sparkles", self._think,
                            tip=f"{model} lee el diff de los archivos marcados y propone tres nombres con el estilo del repositorio.")
        self.think.setVisible(bool(model))
        row.addWidget(self.think)
        box.addLayout(row)
        self.note = plain("", "repoMetadata")
        box.addWidget(self.note)
        actions = QHBoxLayout()
        actions.addStretch(1)
        self.cancel = button("Cancelar", action=self.reject)
        self.keep = button("Guardar solo en esta PC", "commit", lambda: self._accept(False))
        self.push = button("Commit y subir", "push", lambda: self._accept(True), variant="primary")
        self.push.setVisible(can_push)
        for made in (self.cancel, self.keep, self.push):
            actions.addWidget(made)
        for made in (self.think, self.cancel, self.keep, self.push):
            made.setAutoDefault(False)      # Enter in the name never writes anything
        box.addLayout(actions)
        self._later = QTimer(self)
        self._later.setSingleShot(True)
        self._later.setInterval(250)
        self._later.timeout.connect(self.ask_review)
        self._busy = False
        self._controls()

    # --- what goes in ---
    def _pick(self, checked: bool) -> None:
        self.files.blockSignals(True)
        for item in map(self.files.item, range(self.files.count())):
            item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        self.files.blockSignals(False)
        self._checked(None)

    def _ignore(self, where: str) -> None:
        picked = [item.data(Qt.ItemDataRole.UserRole) for item in self.excluded.selectedItems()]
        self.ignore_requested.emit(picked or sorted(self.left), where)

    def show_changes(self, changes: dict, left: dict, chosen) -> None:
        changes = {name: state for name, state in changes.items() if not name.endswith("/")}
        chosen = set(chosen)
        self.left = dict(left)
        self.excluded.clear()
        for name, why in sorted(left.items()):
            item = QListWidgetItem(f"{name} · {why}", self.excluded)
            item.setData(Qt.ItemDataRole.UserRole, name)
            item.setToolTip(name + " · " + why)
        for made in (self.excluded, self.ignore_all, self.ignore_local):
            made.setVisible(bool(left))
        self.files.blockSignals(True)
        self.files.clear()
        for name, state in changes.items():
            item = QListWidgetItem(name, self.files)
            item.setData(Qt.ItemDataRole.UserRole, state)
            item.setToolTip(name + " · " + WORDS.get(state, "cambia"))
            item.setCheckState(Qt.CheckState.Checked if name in chosen else Qt.CheckState.Unchecked)
        self.files.blockSignals(False)
        reasons = sorted(left.items())
        self.left_out.setText("" if not left else "No entran: " + ", ".join(f"{name} ({why})" for name, why in reasons[:3])
                              + (f" y {len(left) - 3} más" if len(left) > 3 else "") + ".")
        self.left_out.setToolTip("\n".join(f"{name}: {why}" for name, why in reasons[:60]))
        self.left_out.setVisible(bool(left))
        if self.files.count():
            self.files.setCurrentRow(0)
        self.ask_review()

    def selection(self) -> list[str]:
        return [item.text() for item in map(self.files.item, range(self.files.count()))
                if item.checkState() == Qt.CheckState.Checked]

    def states(self) -> dict[str, str]:
        return {item.text(): item.data(Qt.ItemDataRole.UserRole) for item in map(self.files.item, range(self.files.count()))
                if item.checkState() == Qt.CheckState.Checked}

    def _checked(self, _item) -> None:
        self._failure = ""
        self.review = None
        self._controls()
        self._later.start()

    def ask_review(self) -> None:
        self.review = None
        names = self.selection()
        total = self.files.count()
        self.count.setText(f"{len(names)} de {many(total, 'archivo', 'archivos')}" if total else "No hay cambios que quepan en un commit.")
        if names:
            self.note.setText(self._failure or "Preparando el commit…")
            self.review_needed.emit(names)
        else:
            self._parts = {}
            self.note.setText("Marca al menos un archivo." if total else
                              "Nada de esto cabe en un commit; puedes ignorarlo con los botones de la izquierda."
                              if self.left else "")
            self._show_file(self.files.currentItem())
        self._controls()

    def show_review(self, review, name: str) -> None:
        if list(review.paths) != self.selection():
            return      # an answer to an older selection
        self.review = review
        self._parts = dict(split_diff(review.diff))
        self.where.setText(f"{review.folder} · {review.branch}")
        # The offer changes with the files, and never replaces what the person wrote.
        if self.message.currentText() in {"", self.offered}:
            self.offer([name])
        self.explain()
        self._show_file(self.files.currentItem())
        self._controls()

    def explain(self) -> None:
        lines = [f"Subir lo publica en {self.repo}, rama {self.review.branch}, como {self.who}." if not self.push.isHidden()
                 else "Se guarda solo en esta PC."]
        if self.main and not self.push.isHidden():
            lines.append("Es la rama principal: queda ahí directo, sin PR.")
        if self.waiting and not self.push.isHidden():
            lines.append(f"También sube {many(self.waiting, 'commit anterior', 'commits anteriores')}.")
        self.note.setText(" ".join(([self._failure] if self._failure else []) + lines))

    def _show_file(self, item) -> None:
        if item is None:
            self.view.setPlainText("")
        elif item.checkState() != Qt.CheckState.Checked:
            self.view.setPlainText("Márcalo para incluirlo y ver sus cambios.")
        else:
            self.view.show_diff(self._parts.get(item.text(), "Preparando los cambios…" if self.review is None else ""))

    # --- its name ---
    def offer(self, names: list[str]) -> None:
        names = [name for name in names if name]
        self.message.blockSignals(True)
        self.message.clear()
        self.message.addItems(names)
        self.message.setCurrentIndex(0 if names else -1)
        self.message.blockSignals(False)
        self.offered = names[0] if names else ""
        self._controls()

    def _think(self) -> None:
        self.think.setEnabled(False)
        self.think.setText(" Pensando…")
        self.names_needed.emit()

    def show_names(self, names: list[str]) -> None:
        self.stop_thinking()
        before = self.message.currentText().strip()
        self.offer([*names, *([before] if before and before not in names else [])])
        self.message.showPopup()

    def stop_thinking(self, text: str = "") -> None:
        self.think.setText(" Sugerir con IA")
        if text:
            self.note.setText(text)
        self._controls()

    # --- the end ---
    def set_busy(self, busy: bool, text: str = "") -> None:
        self._busy = busy
        if text:
            self.note.setText(text)
        self._controls()

    def fail(self, text: str) -> None:
        # The refusal stays on screen until the person changes something or
        # retries: ask_review/show_review refresh the note and used to erase
        # it within moments, so the dialog looked like it ignored the click.
        self._failure = text
        self.set_busy(False, text)

    def _controls(self) -> None:
        ready = self.review is not None and not self._busy
        named = bool(self.message.currentText().strip())
        for made in (self.keep, self.push):
            made.setEnabled(ready and named)
            made.setToolTip("" if ready and named else
                            "Espera a que termine la operación en curso" if self._busy else
                            "Marca al menos un archivo que quepa" if not self.selection() else
                            "Preparando el commit…" if self.review is None else "Escribe el nombre del commit")
        self.all_button.setEnabled(bool(self.files.count()) and not self._busy)
        self.none_button.setEnabled(bool(self.selection()) and not self._busy)
        self.think.setEnabled(ready and "Pensando" not in self.think.text())
        self.files.setEnabled(not self._busy)
        self.message.setEnabled(not self._busy)
        self.cancel.setEnabled(not self._busy)

    def _accept(self, push: bool) -> None:
        self._failure = ""
        self.accepted_with.emit(self.review, self.message.currentText().strip(), push)

    def reject(self) -> None:
        if not self._busy:
            super().reject()
