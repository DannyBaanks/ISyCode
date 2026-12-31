"""Context menus shared by the desktop shell, its live panels and local dialogs."""

from __future__ import annotations

from operator import attrgetter
from pathlib import Path

from PySide6.QtCore import QEvent, QModelIndex, QObject, QPersistentModelIndex, Qt, QTimer
from PySide6.QtGui import QContextMenuEvent
from PySide6.QtWidgets import (
    QApplication, QAbstractItemView, QAbstractSpinBox, QDialog,
    QFileDialog, QHeaderView, QInputDialog, QLabel, QLineEdit, QMenu, QMessageBox,
    QPlainTextEdit, QTabBar, QTabWidget, QTextEdit, QWidget,
)
from shiboken6 import isValid

from . import theme
from .context_catalog import SCREENS
from .gh_map import GraphView
from .gh_widgets import RowList
from .icons import icon
from .panels.chat import (
    ApprovalCard, ChangeSummary, MessageBubble, NeonRecommendationBubble,
    StreamingAssistantBubble, ToolCard,
)
from .panels.processes import _Card as ProcessCard


_EDIT_LABELS = {
    "edit-undo": "Deshacer", "edit-redo": "Rehacer", "edit-cut": "Cortar",
    "edit-copy": "Copiar", "edit-paste": "Pegar", "edit-delete": "Eliminar",
    "select-all": "Seleccionar todo", "link-copy": "Copiar enlace",
}


def _add(menu, label, callback, *, enabled=True, symbol=None):
    action = menu.addAction(label)
    if symbol:
        action.setIcon(icon(symbol))
    action.setEnabled(enabled)
    action.triggered.connect(lambda _checked=False: callback())


def _copy(menu, label, value):
    if value is not None and str(value).strip():
        _add(menu, label, lambda: QApplication.clipboard().setText(str(value)), symbol="copy")


def _button(menu, label, button):
    if button.isVisible():
        _add(menu, label, lambda: isValid(button) and button.isVisible() and button.click(),
             enabled=button.isEnabled())


def _group(menu):
    if menu.actions() and not menu.actions()[-1].isSeparator():
        menu.addSeparator()


def _parents(widget):
    while widget is not None:
        yield widget
        if widget.isWindow():
            break
        widget = widget.parentWidget()


def _nearest(chain, kinds):
    return next((w for w in chain if isinstance(w, kinds)), None)


class ContextMenus(QObject):
    """Route a Qt context request once, including widgets created after startup.

    It watches the widgets of the window one by one, never the whole application: an application
    filter written in Python also gets the events of the objects inside QtWebEngine, and PySide
    crashes the process when it wraps them (moving the mouse over a page closed the IDE).
    """

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self._grown: list[QWidget] = []
        self._grow_timer = QTimer(self)
        self._grow_timer.setSingleShot(True)
        self._grow_timer.setInterval(0)
        self._grow_timer.timeout.connect(self._watch_grown)
        shell = window.panel_bar
        self.panels = {p.title(): p.content() for p in shell.panels()}
        self.roots = {panel: title for title, panel in self.panels.items()}
        self.roots.update({window.chat: "Chat", window.workspace: "Workspace"})
        self.roots.update({page: name for name, (kind, page) in shell._locations.items()
                           if kind == "page" and page is not None})
        self.nav = {button: title for title, button in shell.nav_buttons.items()}

    def _owns(self, top):
        if top is self.window:
            return True
        if not isinstance(top, QDialog) or isinstance(top, (QFileDialog, QInputDialog, QMessageBox)):
            return False
        while top is not None:
            if top is self.window:
                return True
            top = top.parentWidget()
        return False

    def watch(self, widget):
        """Watch a widget and everything below it, except the inside of a web page."""
        pending = [widget]
        while pending:
            current = pending.pop()
            if current.inherits("QWebEngineView"):
                continue
            current.installEventFilter(self)
            pending.extend(current.findChildren(QWidget, options=Qt.FindChildOption.FindDirectChildrenOnly))

    def _watch_grown(self):
        grown, self._grown = self._grown, []
        for widget in grown:
            if isValid(widget):
                self.watch(widget)

    def eventFilter(self, widget, event):
        kind = event.type()
        if kind == QEvent.Type.ChildPolished:
            if isinstance(event.child(), QWidget):
                self.watch(event.child())
            return False
        if kind == QEvent.Type.ChildAdded:
            # A finished widget can move in without being polished again. A new one is still half built
            # here, so look on the next turn of the loop.
            if isinstance(widget, QWidget) and isValid(self) and widget not in self._grown:
                self._grown.append(widget)
                self._grow_timer.start()
            return False
        if kind == QEvent.Type.ContextMenu:
            keyboard = event.reason() == QContextMenuEvent.Reason.Keyboard
        elif kind == QEvent.Type.KeyPress:
            if not (event.key() == Qt.Key.Key_F10 and event.modifiers() == Qt.KeyboardModifier.ShiftModifier):
                return False
            keyboard = True
        elif kind == QEvent.Type.MouseButtonPress:
            # Selecting a profile on press replaces the connection form. Let
            # the user explicitly choose the row action before changing it.
            if event.button() != Qt.MouseButton.RightButton or not isinstance(widget, QWidget):
                return False
            parent = widget.parentWidget()
            if not self._owns(widget.window()):
                return False
            return (parent is self.window.resident_panel.graph_view or
                    (isinstance(parent, QAbstractItemView) and widget is parent.viewport()
                     and not isinstance(parent, QHeaderView)))
        else:
            return False
        if not isinstance(widget, QWidget) or not self._owns(widget.window()):
            return False
        pos = widget.mapToGlobal(widget.rect().center()) if keyboard else event.globalPos()
        if keyboard:
            for target in _parents(widget):
                if target is self.window.workspace.tree:
                    break
                if target.contextMenuPolicy() == Qt.ContextMenuPolicy.CustomContextMenu:
                    target.customContextMenuRequested.emit(target.mapFromGlobal(pos))
                    return True
        menu = self.build(widget, pos, keyboard=keyboard)
        if menu is None:
            return False
        menu.setObjectName("ideContextMenu")
        # Navigation makes descendant widgets transparent, including popups.
        menu.setStyleSheet(f"QMenu {{ background: {theme.SURFACE_2}; }} "
                           f"QMenu::item:disabled {{ color: {theme.TEXT_FAINT}; }}")
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(pos)
        event.accept()
        return True

    def build(self, widget, pos, *, keyboard=False):
        chain = list(_parents(widget))
        top = chain[-1]
        if not self._owns(top):
            return None
        owner = _nearest(chain, (QPlainTextEdit, QTextEdit, QLineEdit))
        if (_nearest(chain, QAbstractSpinBox) is not None or
                isinstance(owner, QLineEdit) and owner.echoMode() != QLineEdit.EchoMode.Normal):
            return None
        # Let Qt dispatch existing per-item conversation menus unchanged.
        for w in chain:
            if w.contextMenuPolicy() == Qt.ContextMenuPolicy.CustomContextMenu:
                if w is not self.window.workspace.tree:
                    return None

        menu = self._standard_menu(owner, pos) if owner is not None else QMenu(widget)
        label = _nearest(chain, QLabel)
        if label and label.hasSelectedText():
            _copy(menu, "Copiar selección", label.selectedText())
        view = _nearest(chain, QAbstractItemView)
        root = next((w for w in chain if w in self.roots), None)
        title = self.roots.get(root)
        panel = self.panels.get(title, root)
        if view is not None and not isinstance(view, QHeaderView) and owner is None:
            index = view.currentIndex() if keyboard else view.indexAt(view.viewport().mapFromGlobal(pos))
            if index.isValid():
                self._row(menu, panel, view, index)

        if isinstance(top, QDialog) and top not in self.window.panel_windows.values():
            if owner is None:
                _group(menu)
                search = getattr(top, "input", None)
                if isinstance(search, QLineEdit) and search.isVisible():
                    _add(menu, "Volver a la búsqueda", search.setFocus)
                _add(menu, "Siguiente control", top.focusNextChild)
                _add(menu, "Control anterior", top.focusPreviousChild)
            return menu

        tab = _nearest(chain, QTabBar)
        if tab is not None:
            idx = tab.currentIndex() if keyboard else tab.tabAt(tab.mapFromGlobal(pos))
            if idx >= 0:
                self._tab(menu, tab, idx)
                return menu
        nav = next((self.nav[w] for w in chain if w in self.nav), None)
        if nav:
            _add(menu, "Abrir " + self.window.panel_bar._nav_labels[nav], lambda: self.show_panel(nav))
            self._separate(menu, nav)
            return menu

        if title is None:
            self._project(menu)
            return menu
        if title == "Chat":
            if self._chat(menu, chain):
                return menu
        elif title == "Procesos" and (card := _nearest(chain, ProcessCard)):
            _button(menu, card.toggle.text(), card.toggle)
            _copy(menu, "Copiar nombre del proceso", card.title.text())
        elif title == "Resident" and panel.graph_view in chain and not keyboard:
            graph = panel.graph_view
            node = graph.itemAt(graph.viewport().mapFromGlobal(pos))
            while node is not None and not hasattr(node, "node"):
                node = node.parentItem()
            if node is not None:
                key = node.node["id"]
                _add(menu, "Ver nodo y conexiones", lambda: graph._on_node_clicked(key))
                _copy(menu, "Copiar identificador", key)
        elif title == "Editor" and panel.current_path:
            _copy(menu, "Copiar ruta del archivo", panel.current_path)
        elif title == "GitHub" and panel._selected_repo:
            _copy(menu, "Copiar repositorio", panel._selected_repo)
        _group(menu)
        # Keep the clicked object's actions in reach even on a short screen.
        options = menu.addMenu("Opciones del panel") if view and len(menu.actions()) > 3 else menu
        self._surface(options, title, panel)
        if title in self.panels:
            _group(options)
            self._separate(options, title)
        return menu

    @staticmethod
    def _standard_menu(field, pos):
        if isinstance(field, QLineEdit):
            menu = field.createStandardContextMenu()
        else:
            menu = field.createStandardContextMenu(field.viewport().mapFromGlobal(pos))
        if menu.parent() is None:
            menu.setParent(field, menu.windowFlags())
        for action in menu.actions():
            key = action.objectName()
            if key in _EDIT_LABELS:
                _, sep, shortcut = action.text().partition("\t")
                action.setText(_EDIT_LABELS[key] + sep + shortcut)
            if not action.isEnabled() and (key == "link-copy" or field.isReadOnly()):
                action.setVisible(False)
        _group(menu)
        return menu

    def _project(self, menu):
        win = self.window
        _copy(menu, "Copiar ruta del proyecto", win.controller.working_dir)
        _add(menu, "Abrir otra carpeta…", win._open_workspace, symbol="folder")
        _add(menu, "Abrir archivo rápido…", win.open_quick_open, symbol="search")
        _group(menu)
        _add(menu, "Ver Git", lambda: self.show_panel("GitHub"), symbol="github")
        _add(menu, "Ver espacios", lambda: self.show_panel("Espacios"), symbol="system")
        _add(menu, "Paleta de comandos…", win.open_command_palette)

    def show_panel(self, title):
        if title in self.window.panel_windows:
            self.window.open_panel_window(title)
        else:
            self.window.panel_bar.show_title(title)

    def _separate(self, menu, title):
        win = self.window
        if title in win.panel_windows:
            def restore():
                if title in win.panel_windows:
                    win.panel_windows[title].close()
                    self.show_panel(title)
            _add(menu, "Devolver al IDE", restore)
        else:
            _add(menu, "Abrir en ventana aparte", lambda: win.open_panel_window(title))

    def _surface(self, menu, title, panel):
        for label, op, name in SCREENS[title]:
            if op == "page":
                _add(menu, label, lambda key=name: self.show_panel(key))
                continue
            try:
                target = attrgetter(name)(self if name.startswith("window.") else panel)
            except AttributeError:      # a panel without its engine shows only a notice (Navegador, iPhone)
                continue
            if op == "click":
                _button(menu, label, target)
            elif op == "focus":
                if target.isVisible():
                    _add(menu, label, target.setFocus, enabled=target.isEnabled())
            elif op == "find":
                _add(menu, label, lambda fn=target: fn(True), symbol="search")
            elif op == "call":
                if name == "graph_view.fit_all" and not panel.graph_view.isVisible():
                    continue
                _add(menu, label, target)
        tabs = getattr(panel, "tabs", None)
        if title == "GitHub":
            tabs = getattr(panel.pages.currentWidget(), "tabs", None)
        if isinstance(tabs, QTabWidget) and tabs.isVisible():
            sub = menu.addMenu("Ir a pestaña")
            for i in range(tabs.count()):
                if tabs.isTabVisible(i):
                    page = tabs.widget(i)
                    _add(sub, tabs.tabText(i), lambda p=page: tabs.setCurrentWidget(p),
                         enabled=tabs.isTabEnabled(i) and i != tabs.currentIndex())

    def _tab(self, menu, bar, index):
        editor = self.window.editor_panel
        if bar is editor.file_tabs:
            key = bar.tabData(index)

            def locate():
                return next((i for i in range(bar.count()) if bar.tabData(i) == key), -1)

            def activate():
                i = locate()
                if i >= 0:
                    bar.setCurrentIndex(i)

            _add(menu, "Ir al archivo", activate)
            _copy(menu, "Copiar nombre", Path(key).name)
            _copy(menu, "Copiar ruta del archivo", key)
            _copy(menu, "Copiar ruta relativa", bar.tabToolTip(index))
            _group(menu)
            _add(menu, "Cerrar pestaña", lambda: editor._close_tab(locate()))
            return
        tabs = bar.parentWidget()
        if isinstance(tabs, QTabWidget):
            page = tabs.widget(index)
            _add(menu, "Ir a " + bar.tabText(index), lambda: tabs.setCurrentWidget(page),
                 enabled=bar.isTabEnabled(index))
            if page in self.roots:
                self._separate(menu, self.roots[page])
        else:
            _add(menu, "Activar pestaña", lambda: bar.setCurrentIndex(index),
                 enabled=bar.isTabEnabled(index))

    def _chat(self, menu, chain):
        chat = self.window.chat
        item = _nearest(chain, (ToolCard, ChangeSummary, ApprovalCard, MessageBubble,
                                StreamingAssistantBubble, NeonRecommendationBubble))
        if isinstance(item, ToolCard):
            _button(menu, item.expand_button.text(), item.expand_button)
            _button(menu, item.raw_button.text(), item.raw_button)
        elif isinstance(item, ChangeSummary):
            _button(menu, "Mostrar u ocultar cambios", item.toggle)
            _add(menu, "Ver propuestas", lambda: self.show_panel("Cambios"))
        elif isinstance(item, ApprovalCard):
            if getattr(item, "review_button", None) is not None:
                _button(menu, "Ver propuesta completa", item.review_button)
        elif item is not None:
            suggestion = isinstance(item, NeonRecommendationBubble)
            text = item.visible_text() if isinstance(item, StreamingAssistantBubble) else item.text
            _copy(menu, "Copiar sugerencia" if suggestion else "Copiar mensaje", text)
            if text:
                _add(menu, "Insertar en el borrador", lambda: chat.input.insertPlainText(text))
            if not suggestion:
                _add(menu, "Exportar mensaje como Markdown…", item.actions._export)
                ready = getattr(item, "finished", True) and not self.window._running_worker(
                    self.window.controller.working_dir, self.window._session_id)
                _add(menu, "Continuar en un chat nuevo", item.branch_requested.emit,
                     enabled=ready and item.actions._buttons["branch"].isEnabled())
        elif self.window.context_meter in chain:
            _add(menu, "Ver consumo de tokens", self.window.context_meter.show_details)
        return item is not None and any(a.isVisible() and not a.isSeparator() for a in menu.actions())

    def _row(self, menu, panel, view, index):
        """Keep actions tied to the clicked row, even after a sort or refresh."""
        win = self.window
        saved = QPersistentModelIndex(index)
        first = index.siblingAtColumn(0)
        data = first.data(Qt.ItemDataRole.UserRole)

        def action(label, fn, *, enabled=True):
            def apply():
                if isValid(view) and saved.isValid() and view.isEnabled() and saved.model() is view.model():
                    fn(QModelIndex(saved))
            _add(menu, label, apply, enabled=enabled and view.isEnabled())

        def select(idx):
            view.setCurrentIndex(idx)
            view.setFocus()

        if view is win.workspace.tree:
            proxy = view.model()
            path = Path(proxy.sourceModel().filePath(proxy.mapToSource(index)))
            if path.is_file():
                action("Abrir en editor", win.workspace._open_tree_index)
            elif path.is_dir():
                expanded = view.isExpanded(index)
                action("Plegar carpeta" if expanded else "Desplegar carpeta",
                       lambda idx: view.setExpanded(idx, not expanded))
            _copy(menu, "Copiar ruta absoluta", path)
            root = win.workspace._root
            if root and path.is_relative_to(root):
                _copy(menu, "Copiar ruta relativa", path.relative_to(root))
        elif view is win.workspace.results:
            action("Abrir en editor", lambda idx: win.workspace._open_result(view.item(idx.row())))
        elif isinstance(view, RowList) and data is not None:
            action("Abrir detalle", lambda idx: view._open(view.item(idx.row())))
        elif isinstance(view, GraphView):
            _copy(menu, "Copiar SHA del commit", data)
        elif panel is win.changes_panel and view is panel.tree:
            _copy(menu, "Copiar ID del cambio", data)
            _copy(menu, "Copiar ruta del cambio", first.data())
        elif panel is win.tools_panel:
            if view is panel.tree and data:
                action("Ver detalle de la llamada", lambda idx: panel._show_details(
                    view.itemFromIndex(idx), idx.column()))
            elif view is panel.table:
                action("Ver esquema", lambda idx: panel._show_schema(view.itemFromIndex(idx)))
        elif panel is win.resident_panel:
            if view is panel.sessions:
                action("Ver sesión", lambda idx: panel.show_session(view.item(idx.row())))
            elif view is panel.plans:
                action("Ver plan", lambda idx: panel.show_plan(view.item(idx.row())))
        elif panel is win.evidence_panel and view is panel.receipts_tree:
            def receipt(idx):
                select(idx)
                panel.json_toggle.setChecked(True)
            action("Ver recibo en JSON", receipt)
        elif panel is win.config_panel and view is panel.model_browser and data:
            action("Usar este modelo", lambda idx: panel.model_input.setCurrentText(
                idx.data(Qt.ItemDataRole.UserRole)))
        elif panel is win.spaces_panel and view in (panel.contents, panel.tree) and data:
            _copy(menu, "Copiar ruta", data.path)
            if view is panel.tree:
                def details(idx):
                    select(idx)
                    panel.tabs.setCurrentIndex(1)
                action("Ver Git y procesos", details)
            else:
                def reveal(idx):
                    select(idx)
                    panel.reveal.click()
                action("Mostrar en el explorador", reveal, enabled=panel.reveal.isEnabled())
                if data.folder:
                    action("Explorar carpeta", lambda idx: panel.enter(view.itemFromIndex(idx)))
        elif panel is not None and panel is win.worktrees_panel and view is panel.list and data:
            _copy(menu, "Copiar ruta", data)

            def open_copy(idx):
                select(idx)
                if panel.selected_path() == data:
                    panel.open_btn.click()
            action("Abrir en el IDE", open_copy, enabled=not panel.busy())

        _group(menu)
        text = index.data()
        if text is None or text == "":
            text = index.data(Qt.ItemDataRole.AccessibleTextRole)
        _copy(menu, "Copiar texto", text)
        if hasattr(view, "isColumnHidden"):
            values = [index.siblingAtColumn(col).data()
                      for col in range(view.model().columnCount(index.parent()))
                      if not view.isColumnHidden(col)]
            fields = [str(value) if value is not None else "" for value in values]
            if len(fields) > 1:
                _copy(menu, "Copiar fila", "\t".join(fields))
        if index.flags() & Qt.ItemFlag.ItemIsSelectable:
            action("Seleccionar elemento", select)
