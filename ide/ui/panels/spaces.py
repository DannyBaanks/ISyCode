"""Disk usage page. Only scan on demand, and keep the selected repository explicit."""
import shutil
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QColor, QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStyledItemDelegate,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ui import theme
from ui.icons import icon
from ui.space_usage import SpaceInventory, amount, inside, measure

from .worktrees import WorktreeJob


def _label(text="", style="ghFact"):
    label = QLabel(text)
    label.setObjectName(style)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    label.setWordWrap(True)
    label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    return label


def _button(text, symbol, callback):
    button = QPushButton(text)
    button.setIcon(icon(symbol))
    button.clicked.connect(callback)
    return button


def _tree(headers):
    tree = QTreeWidget()
    tree.setHeaderLabels(headers)
    tree.setRootIsDecorated(False)
    tree.setUniformRowHeights(True)
    tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    tree.header().setStretchLastSection(False)
    tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
    for col in range(1, len(headers)):
        tree.header().setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
    return tree


def _item(tree, values, obj, symbol):
    item = QTreeWidgetItem(values)
    item.setIcon(0, icon(symbol))
    item.setData(0, Qt.ItemDataRole.UserRole, obj)
    item.setTextAlignment(1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    item.setToolTip(0, str(obj.path))
    tree.addTopLevelItem(item)
    return item


class _Share(QStyledItemDelegate):
    """A fine underline shows each entry's share of the current directory."""
    def paint(self, painter, option, index):
        super().paint(painter, option, index)
        fraction = index.data(Qt.ItemDataRole.UserRole) or 0
        if fraction > 0:
            width = max(1, int((option.rect.width() - 10) * min(fraction, 1)))
            painter.fillRect(option.rect.left() + 5, option.rect.bottom() - 1, width, 2, QColor(theme.ACCENT))


class SpacesPanel(QWidget):
    progress = Signal(str)
    changed = Signal()

    def __init__(self, controller, busy, parent=None):
        super().__init__(parent)
        self.controller = controller
        self.busy = busy
        self.repo = Path(controller.working_dir).resolve()
        self._worker = None
        self._mutating = False
        self._reset = False
        self._loaded = False
        self.rows = []
        self.current = self.level = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(10)
        header = QHBoxLayout()
        header.addWidget(_label("Espacios", "pageTitle"), 1)
        self.source = QComboBox()
        self.source.addItems(["Proyecto y copias", "Instalación y datos"])
        self.source.currentIndexChanged.connect(self.refresh)
        header.addWidget(self.source)
        self.choose = _button("Otra carpeta…", "find-folder", self.pick)
        header.addWidget(self.choose)
        self.reload = _button("Medir de nuevo", "refresh", self.refresh)
        header.addWidget(self.reload)
        self.stop = _button("Detener", "stop", self.cancel)
        self.stop.hide()
        header.addWidget(self.stop)
        layout.addLayout(header)
        self.origin = _label()
        layout.addWidget(self.origin)
        cards = QHBoxLayout()
        self.stats = []
        for title in ("Ocupado", "Integrados", "Aptos para retirar", "Libre en disco"):
            box = QFrame()
            box.setObjectName("ghCard")
            stack = QVBoxLayout(box)
            stack.setContentsMargins(12, 8, 12, 8)
            stack.setSpacing(2)
            stack.addWidget(_label(title))
            value = _label("—", "ghCardTitle")
            stack.addWidget(value)
            self.stats.append(value)
            cards.addWidget(box, 1)
        layout.addLayout(cards)
        self.bar = QProgressBar()
        self.bar.setFixedHeight(4)
        self.bar.setTextVisible(False)
        self.bar.setRange(0, 0)
        self.bar.hide()
        layout.addWidget(self.bar)
        self.notice = _label()
        self.progress.connect(self.notice.setText)
        layout.addWidget(self.notice)

        split = QSplitter()
        split.setChildrenCollapsible(False)
        left, right = QWidget(), QWidget()
        split.addWidget(left)
        split.addWidget(right)
        first, second = QVBoxLayout(left), QVBoxLayout(right)
        first.setContentsMargins(0, 0, 8, 0)
        second.setContentsMargins(8, 0, 0, 0)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Buscar por ruta, rama o estado (p. ej. Apto)…")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.filter_rows)
        first.addWidget(self.search)
        self.tree = _tree(["Espacio", "Disco", "Estado"])
        self.tree.currentItemChanged.connect(self.select)
        first.addWidget(self.tree, 1)
        self.description = _label("", "repoTitle")
        second.addWidget(self.description)
        self.path_label = _label()
        second.addWidget(self.path_label)
        self.info = _label()
        second.addWidget(self.info)
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        files = QWidget()
        content = QVBoxLayout(files)
        content.setContentsMargins(0, 6, 0, 0)
        line = QHBoxLayout()
        self.up = _button("Subir", "back", self.parent_level)
        line.addWidget(self.up)
        self.where = _label()
        line.addWidget(self.where, 1)
        content.addLayout(line)
        self.contents = _tree(["Nombre", "Disco", "Tipo"])
        self.contents.setItemDelegateForColumn(1, _Share(self.contents))
        self.contents.itemActivated.connect(self.enter)
        self.contents.currentItemChanged.connect(self.point)
        content.addWidget(self.contents, 1)
        self.selected_path = _label()
        content.addWidget(self.selected_path)
        bottom = QHBoxLayout()
        self.copy = _button("Copiar ruta", "copy", self.copy_path)
        self.reveal = _button("Abrir carpeta", "external", self.reveal_path)
        bottom.addWidget(self.copy)
        bottom.addWidget(self.reveal)
        bottom.addStretch()
        content.addLayout(bottom)
        self.tabs.addTab(files, "Contenido")
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.tabs.addTab(self.details, "Git y procesos")
        second.addWidget(self.tabs, 1)
        self.reason = _label()
        second.addWidget(self.reason)
        self.remove = _button("Revisar y retirar espacio…", "lock", self.confirm)
        second.addWidget(self.remove)
        split.setSizes([410, 530])
        layout.addWidget(split, 1)
        self.timer = QTimer(self)
        self.timer.setInterval(2000)
        self.timer.timeout.connect(self.guards)
        self._clear()

    def showEvent(self, event):
        super().showEvent(event)
        self.timer.start()
        if not self._loaded and not self._worker:
            self.refresh()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def bind(self, folder):
        self.repo = Path(folder).resolve()
        self.source.blockSignals(True)
        self.source.setCurrentIndex(0)
        self.source.blockSignals(False)
        if self._worker:
            self._reset = True
            if not self._mutating:
                self._worker.cancel()
        else:
            self._clear()
            if self.isVisible():
                self.refresh()

    def pick(self):
        chosen = QFileDialog.getExistingDirectory(self, "Medir sin cambiar el proyecto abierto", str(self.repo))
        if chosen:
            self.bind(chosen)

    def _clear(self):
        self._loaded = False
        self.rows = []
        self.current = self.level = None
        self.target = None
        self.tree.clear()
        self.contents.clear()
        self.search.clear()
        self.details.clear()
        for label in (self.description, self.info, self.path_label, self.where, self.selected_path, self.reason):
            label.clear()
        for value in self.stats:
            value.setText("—")
        self.remove.setEnabled(False)
        self.tabs.setEnabled(False)

    def _start(self, operation, callback, *, writing=False):
        if self._worker:
            return
        self._mutating = writing
        self._reset = False
        worker = self._worker = WorktreeJob(operation, self)
        self._callback = callback
        worker.ready.connect(self._ready, Qt.ConnectionType.QueuedConnection)
        worker.failed.connect(self.notice.setText)
        worker.finished.connect(self._finished)
        for button in (self.source, self.choose, self.reload, self.tree, self.search, self.tabs, self.remove):
            button.setEnabled(False)
        self.bar.show()
        self.stop.setVisible(not writing)
        worker.start()

    @Slot(object)
    def _ready(self, result):
        if not self._reset and self._callback:
            self._callback(result)

    @Slot()
    def _finished(self):
        self._callback = None
        self._worker.deleteLater()
        self._worker = None
        self._mutating = False
        self.bar.hide()
        self.stop.hide()
        for button in (self.source, self.choose, self.reload, self.tree, self.search):
            button.setEnabled(True)
        self.tabs.setEnabled(self.current is not None)
        if self._reset:
            self._reset = False
            self._clear()
            if self.isVisible():
                self.refresh()
        else:
            self.guards()

    def cancel(self):
        if self._worker and not self._mutating:
            self._worker.cancel()
            self.notice.setText("Medición detenida. Puedes volver a medir cuando quieras.")

    def refresh(self):
        if self._worker:
            return
        self._clear()
        app = self.source.currentIndex() == 1
        self.origin.setText("Aplicación, entorno y datos locales" if app else str(self.repo))
        self.notice.setText("Midiendo archivos ocultos, cachés y carpetas…")
        self.manager = SpaceInventory(self.repo)
        active = Path(self.controller.working_dir).resolve()
        self._start(lambda: self.manager.scan(active, installation=app, progress=self.progress.emit), self.display)

    def display(self, rows):
        self._loaded = True
        self.rows = sorted(rows, key=lambda r: -(r.usage.size or 0))
        for row in self.rows:
            item = _item(self.tree, [row.path.name, amount(row.usage.size), row.status], row,
                         "alert" if row.issues or row.usage.warning else "folder")
            if row.issues or row.usage.warning:
                item.setForeground(2, QColor(theme.ERR))
            if row.usage.size is not None:
                item.setToolTip(1, f"{row.usage.size:,} bytes")
        self.guards()
        self._totals()
        incomplete = sum(bool(r.usage.warning) for r in rows)
        missing = f" · {incomplete} sin medir por completo" if incomplete else ""
        self.notice.setText(f"{len(rows)} ubicaciones{missing} · Doble clic para explorar. Incluye ocultos y no sigue enlaces.")
        self.tree.setCurrentItem(self.tree.topLevelItem(0))
        self.tabs.setCurrentIndex(0)

    def _totals(self):
        measured = [r for r in self.rows if r.usage.size is not None]
        roots = [r for r in measured if not any(other.path in r.path.parents for other in measured)]
        total = sum(r.usage.size for r in roots)
        partial = any(r.usage.warning for r in self.rows)
        self.stats[0].setText((amount(total) if measured else "—") + (" · parcial" if partial else ""))
        merged = [r for r in measured if r.integrated and r.role == "Auxiliar"]
        self.stats[1].setText(f"{len(merged)} · {amount(sum(r.usage.size for r in merged))}")
        try:
            folder = self.rows[0].path if self.source.currentIndex() and self.rows else self.repo
            self.stats[3].setText(amount(shutil.disk_usage(folder).free))
            self.stats[3].setToolTip(str(folder))
        except OSError:
            self.stats[3].setText("Sin datos")

    def _blocks(self, row):
        reasons = row.blockers
        if self.busy(row.path):
            reasons = ["Agente u operación en curso", *reasons]
        if inside(Path(self.controller.working_dir).resolve(), row.path) and "En uso por el IDE" not in reasons:
            reasons.append("Proyecto abierto")
        return reasons

    def guards(self):
        ready = []
        for i, entry in enumerate(self.rows):
            item = self.tree.topLevelItem(i)
            blocked = self._blocks(entry)
            if not blocked:
                ready.append(entry)
            status = "Apto" if not blocked else entry.status
            if blocked and blocked[0] == "Agente u operación en curso":
                status = "En uso"
            if item.text(2) != status or status == "Apto":
                item.setText(2, status)
                item.setForeground(2, QColor(theme.OK if not blocked else theme.TEXT))
            item.setToolTip(2, " · ".join(blocked) or "Integrado. Requiere confirmación.")
        self.stats[2].setText(f"{len(ready)} · {amount(sum(r.usage.size for r in ready))}")
        row = self.current
        if row is None:
            self.remove.setEnabled(False)
            return
        reasons = self._blocks(row)
        self.remove.setVisible(row.role == "Auxiliar")
        self.remove.setEnabled(not reasons and not self._worker)
        if row.role == "Auxiliar":
            self.reason.setText("Se conserva · " + " · ".join(reasons) if reasons else
                                "Integrado y sin cambios detectados. Se comprobará de nuevo antes de retirar.")
        else:
            self.reason.setText("Solo lectura · " + row.role)

    def filter_rows(self, text):
        first = None
        for i, row in enumerate(self.rows):
            item = self.tree.topLevelItem(i)
            branch = row.record.name if row.record else ""
            match = text.casefold() in f"{row.path} {branch} {row.status} {row.role} {item.text(2)}".casefold()
            item.setHidden(not match)
            if match and first is None:
                first = item
        self.tree.setCurrentItem(first)

    def select(self, item, previous=None):
        if not item:
            self.current = self.level = None
            self.tabs.setEnabled(False)
            self.contents.clear()
            self.details.clear()
            for label in (self.path_label, self.description, self.info, self.reason, self.where, self.selected_path):
                label.clear()
            self.guards()
            return
        row = self.current = item.data(0, Qt.ItemDataRole.UserRole)
        self.tabs.setEnabled(True)
        self.description.setText(f"{row.path.name}  ·  {amount(row.usage.size)}")
        self.path_label.setText(str(row.path))
        record = row.record
        facts = [row.role]
        if record:
            facts.extend([record.branch or "HEAD separado", record.head[:10]])
            if row.reference:
                status = {True: "Integrado en", False: "Sin integrar en", None: "Sin comprobar con"}[row.integrated]
                facts.append(f"{status} {row.reference} (local)")
        facts.extend(row.issues)
        if row.usage.warning:
            facts.append(row.usage.warning.splitlines()[0])
        self.info.setText(" · ".join(facts))
        self.details.setPlainText("\n".join([
            str(row.path), *facts, record.head if record else "", row.usage.warning,
            f"Procesos visibles ({len(row.activity)})", *row.activity,
            "", f"Cambios locales y sin seguimiento ({len(row.changes)})", *row.changes,
            "", f"Ignorados por Git ({len(row.ignored)})", *row.ignored]))
        self.tabs.setTabText(1, f"Git y procesos · {len(row.changes)} cambios · {len(row.ignored)} ignorados")
        self.show_level(row.usage)
        self.guards()

    def show_level(self, level):
        self.level = level
        self.contents.clear()
        self.up.setEnabled(level.path != self.current.path)
        self.where.setText(level.warning.splitlines()[0] if level.warning else
                           f"{len(level.entries)} elementos · {amount(level.size)}")
        for entry in level.entries:
            kind = entry.note or ("Carpeta" if entry.folder else "Archivo")
            item = _item(self.contents, [entry.path.name, amount(entry.size), kind], entry,
                         "folder" if entry.folder else "evidence")
            fraction = entry.size / (level.size or 1)
            item.setData(1, Qt.ItemDataRole.UserRole, fraction)
            item.setToolTip(1, f"{entry.size:,} bytes · {fraction:.1%} de la carpeta")
        self.point(None)

    def point(self, item, previous=None):
        self.target = item.data(0, Qt.ItemDataRole.UserRole).path if item else self.level.path if self.level else None
        self.selected_path.setText(str(self.target or ""))

    def copy_path(self):
        if self.target:
            QGuiApplication.clipboard().setText(str(self.target))

    def reveal_path(self):
        path = self.target
        if path and (path.is_symlink() or not path.is_dir()):
            path = path.parent
        if path and not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            self.notice.setText("No se pudo abrir la carpeta en el explorador.")

    def enter(self, item, column=0):
        entry = item.data(0, Qt.ItemDataRole.UserRole)
        if entry.folder:
            self._browse(entry.path)

    def parent_level(self):
        if self.level and self.level.path != self.current.path:
            self._browse(self.level.path.parent)

    def _browse(self, path):
        if path.resolve() != path or not inside(path, self.current.path):
            self.notice.setText("La ruta cambió. Vuelve a medir.")
            return
        self._start(lambda: measure(path), self.show_level)

    def confirm(self):
        row = self.current
        if not row or self._worker or self._blocks(row):
            return
        message = (f"Git eliminará esta carpeta completa ({amount(row.usage.size)}). La rama se conserva.\n"
                   f"{row.path}\n{row.record.name} · {row.record.head}\n"
                   f"Para confirmar, escribe {row.path.name}")
        answer, ok = QInputDialog.getText(self, "Retirar un espacio", message)
        if not ok or answer != row.path.name or self.current != row or self._blocks(row):
            return
        active = Path(self.controller.working_dir).resolve()
        self.notice.setText("Volviendo a comprobar el espacio…")
        self._start(lambda: self.manager.retire(row, active, approved=True), self._removed, writing=True)

    def _removed(self, _):
        self.changed.emit()
        self._reset = True
