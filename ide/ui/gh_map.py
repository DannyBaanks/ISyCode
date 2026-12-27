"""The map of a folder: the graph of its commits, its branches, workspaces, saved changes and lost commits.

It shows what ``core/git_map.py`` read and says what the person asked for. The panel confirms it and runs it.
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QDialog, QHBoxLayout, QLineEdit, QListWidget, QListWidgetItem, QPushButton,
                               QStackedWidget, QStyle, QStyledItemDelegate, QVBoxLayout, QWidget)

from core.git_map import safe_name
from . import theme
from .gh_widgets import ROW, VIEW, Card, Flow, RowList, ago, button, full_date, plain

LANES = ("#4cc9f0", "#b48cf2", "#5fcf8a", "#f0a35e", "#ef7fa9", "#e8d44c", "#6f9bff", "#4fd1b5")
STEP, ROW_HEIGHT, MOST_LANES = 16, 34, 14


class GraphDelegate(QStyledItemDelegate):
    """One commit: its piece of the drawing, the names that point at it, its title, who and when."""

    def sizeHint(self, _option, _index) -> QSize:  # noqa: N802 (Qt API)
        return QSize(200, ROW_HEIGHT)

    @staticmethod
    def _x(lane: int) -> float:
        return 18 + min(lane, MOST_LANES) * STEP

    def _lines(self, painter, commit, top: float) -> None:
        """From the middle of this row to the middle of the next one."""
        middle = top + ROW_HEIGHT / 2
        for start, end, color in commit.lines:
            a, b = self._x(start), self._x(end)
            path = QPainterPath(QPointF(a, middle))
            if a == b:
                path.lineTo(b, middle + ROW_HEIGHT)
            else:
                path.cubicTo(QPointF(a, middle + ROW_HEIGHT * .6), QPointF(b, middle + ROW_HEIGHT * .4), QPointF(b, middle + ROW_HEIGHT))
            pen = QPen(QColor(LANES[color % len(LANES)]), 2)
            if not commit.sha:
                pen.setStyle(Qt.PenStyle.DotLine)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(path)

    def paint(self, painter: QPainter, option, index) -> None:
        commit = index.data(VIEW)
        if commit is None:
            return
        area = option.rect
        painter.save()
        painter.setClipRect(area)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        body = QRectF(area).adjusted(2, 1, -2, -1)
        shade = theme.SURFACE_3 if option.state & QStyle.StateFlag.State_Selected else \
            theme.SURFACE_2 if option.state & QStyle.StateFlag.State_MouseOver else ""
        if shade:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(shade))
            painter.drawRoundedRect(body, 8, 8)
        above = index.sibling(index.row() - 1, 0).data(VIEW) if index.row() else None
        painter.save()
        painter.translate(area.left(), 0)
        if above is not None:
            self._lines(painter, above, area.top() - ROW_HEIGHT)
        self._lines(painter, commit, area.top())
        center = QPointF(self._x(commit.lane), area.top() + ROW_HEIGHT / 2)
        color = QColor(LANES[commit.color % len(LANES)])
        here = any(kind == "head" for _, kind in commit.refs)
        painter.setPen(QPen(QColor(theme.TEXT) if here else color, 2.5 if here else 2))
        painter.setBrush(color if commit.sha and len(commit.parents) < 2 else QColor(theme.BG))
        painter.drawEllipse(center, 6 if here else 4.5, 6 if here else 4.5)
        painter.restore()

        font = QFont(option.font)
        font.setPixelSize(theme.FONT_SM)
        small = QFont(font)
        small.setPixelSize(theme.FONT_XS)
        metrics = QFontMetrics(small)
        left = area.left() + int(self._x(index.data(ROW + 2) or 1)) + 6
        right = area.right() - 12
        middle = area.center().y() + 1
        painter.setFont(small)
        painter.setPen(QColor(theme.TEXT_FAINT))
        when = ago(commit.when) if commit.when else ""
        painter.drawText(QRect(right - 90, area.top(), 90, area.height()), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, when)
        right -= 98
        if right - left > 420 and commit.author:
            who = metrics.elidedText(commit.author, Qt.TextElideMode.ElideRight, 110)
            painter.drawText(QRect(right - 110, area.top(), 110, area.height()), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, who)
            right -= 122
        # The branch of this folder first, then the local ones; what does not fit is a number.
        order = {"head": 0, "local": 1, "tag": 2, "remote": 3}
        refs = sorted(commit.refs, key=lambda ref: order[ref[1]])
        for shown, (name, kind) in enumerate(refs):
            text = metrics.elidedText(name, Qt.TextElideMode.ElideMiddle, 190)
            if shown == 3 or left + metrics.horizontalAdvance(text) + 18 > right - 140:
                text, kind = f"+{len(refs) - shown}", "remote"
            width = metrics.horizontalAdvance(text) + 14
            box = QRectF(left, middle - 10, width, 20)
            painter.setPen(QPen(color, 1) if kind in {"head", "local"} else QPen(QColor(theme.BORDER), 1))
            painter.setBrush(color if kind == "head" else QColor(theme.SURFACE_2))
            painter.drawRoundedRect(box, 6, 6)
            painter.setPen(QColor(theme.BG if kind == "head" else theme.WARN if kind == "tag" else theme.TEXT if kind == "local" else theme.TEXT_DIM))
            painter.drawText(box, Qt.AlignmentFlag.AlignCenter, text)
            left += int(width) + 6
            if text.startswith("+") and shown < len(refs):
                break
        if not commit.sha:
            font.setItalic(True)
        painter.setFont(font)
        painter.setPen(QColor(theme.WARN if not commit.sha else theme.TEXT_DIM if len(commit.parents) > 1 else theme.TEXT))
        room = max(20, right - left)
        painter.drawText(QRect(left, area.top(), room, area.height()), Qt.AlignmentFlag.AlignVCenter,
                         QFontMetrics(font).elidedText(commit.title, Qt.TextElideMode.ElideRight, room))
        painter.restore()


class GraphView(QListWidget):
    chosen = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("ghRows")
        self.setAccessibleName("Grafo de commits")
        self.setItemDelegate(GraphDelegate(self))
        self.setMouseTracking(True)
        self.setUniformItemSizes(True)
        self.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.currentItemChanged.connect(lambda item, _old: self.chosen.emit(item.data(VIEW) if item else None))

    def show_commits(self, commits: list) -> None:
        old = self.currentItem()
        kept, place = old.data(ROW) if old else None, self.verticalScrollBar().value()
        used = [max([commit.lane, *(max(line[:2]) for line in commit.lines)]) for commit in commits]
        self.blockSignals(True)
        self.clear()
        for row, commit in enumerate(commits):
            item = QListWidgetItem()
            item.setData(VIEW, commit)
            item.setData(ROW, commit.sha)
            item.setData(ROW + 2, max(used[max(0, row - 6):row + 7]) + 1)     # the titles follow the drawing without jumping
            names = ", ".join(name for name, _ in commit.refs)
            item.setData(Qt.ItemDataRole.AccessibleTextRole, " · ".join(filter(None, [commit.title, names, commit.author])))
            item.setToolTip("\n".join(filter(None, [commit.title, names, f"{commit.sha[:10]} · {commit.author} · {full_date(commit.when)}" if commit.sha else ""])))
            self.addItem(item)
        self.blockSignals(False)
        if not (kept is not None and self.jump(kept, scroll=False)):
            self.setCurrentRow(0 if commits else -1)
        self.verticalScrollBar().setValue(place)
        self.chosen.emit(self.currentItem().data(VIEW) if self.currentItem() else None)

    def jump(self, sha: str, *, scroll=True) -> bool:
        for row in range(self.count()):
            if self.item(row).data(ROW) == sha:
                self.setCurrentRow(row)
                if scroll:
                    self.scrollToItem(self.item(row), QListWidget.ScrollHint.PositionAtCenter)
                return True
        return False


class MapView(QWidget):
    """Choose something and its actions appear below, always in the same place."""

    action = Signal(str, object)        # what to do, with what
    lost_needed = Signal()

    VIEWS = (("graph", "Grafo"), ("branches", "Ramas"), ("spaces", "Espacios"), ("drawer", "Cajón"), ("lost", "Commits perdidos"))
    HELP = {"branches": "Cada rama contra {trunk}: lo que le falta a la izquierda y lo suyo a la derecha.",
            "spaces": "Un espacio es otra carpeta del mismo repositorio, con su propia rama. Lo que haces en una no toca a las demás.",
            "drawer": "Aquí esperan los cambios que guardaste sin hacer commit.",
            "lost": "Commits que ya no están en ninguna rama. Git los borra después de unas semanas; puedes rescatarlos."}
    EMPTY = {"branches": "No hay más ramas.", "spaces": "Esta es la única copia.", "drawer": "El cajón está vacío.",
             "lost": "No hay commits perdidos."}

    def __init__(self, parent=None):
        super().__init__(parent)
        self.picture = None
        self.branch = ""
        self.choice: tuple[str, object] | None = None
        self.crashes: dict = {}
        self._mine: set[str] = set()
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(8)
        top = Flow(6)
        self.group = QButtonGroup(self)
        self.chips: dict[str, QPushButton] = {}
        for key, label in self.VIEWS:
            chip = QPushButton(label)
            chip.setObjectName("ghChip")
            chip.setCheckable(True)
            chip.clicked.connect(lambda _checked=False, k=key: self.show_view(k))
            self.group.addButton(chip)
            self.chips[key] = chip
            top.add(chip)
        self.new_branch = button("Rama nueva…", "branch", lambda: self.action.emit("branch", None))
        self.keep = button("Al cajón…", "pull-down", lambda: self.action.emit("save", None), tip="Guarda aparte los cambios sin commit y deja la carpeta limpia.")
        top.add(self.new_branch, self.keep)
        box.addWidget(top)
        self.hint = plain("", "repoMetadata")
        box.addWidget(self.hint)
        self.pages = QStackedWidget()
        self.graph = GraphView()
        self.graph.chosen.connect(lambda commit: self._choose("commit" if commit and commit.sha else "changes" if commit else "", commit))
        self.pages.addWidget(self.graph)
        self.lists: dict[str, RowList] = {}
        for key, label in self.VIEWS[1:]:
            rows = RowList(label)
            rows.opened.connect(lambda value, k=key: self._choose({"branches": "branch", "spaces": "space", "drawer": "saved", "lost": "lost"}[k], value))
            self.lists[key] = rows
            self.pages.addWidget(rows)
        box.addWidget(self.pages, 1)
        self.detail = Card()
        self.title = plain("", "ghCardTitle")
        self.about = plain("", "repoMetadata")
        self.about.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.detail.box.addWidget(self.title)
        self.detail.box.addWidget(self.about)
        self.actions = Flow()
        self.buttons: dict[str, QPushButton] = {}
        for key, text, symbol, variant in (
                ("commit", "Crear commit…", "commit", "primary"), ("save", "Guardar en el cajón…", "pull-down", ""),
                ("open", "Abrir en el IDE", "code", "primary"), ("restore", "Recuperar aquí…", "push", "primary"),
                ("rescue", "Rescatar en una rama nueva…", "branch", "primary"), ("space", "Espacio desde aquí…", "folder", ""),
                ("branch", "Rama desde aquí…", "branch", ""), ("switch", "Cambiarme a esta rama…", "compare", ""),
                ("find", "Ver en el grafo", "commit", ""), ("show", "Ver cambios", "eye", ""), ("bring", "Copiar a mi rama…", "copy", ""),
                ("undo", "Deshacer con otro commit…", "back", ""), ("remove", "Quitar espacio…", "close", "ghost"), ("delete", "Borrar rama…", "close", "ghost")):
            made = button(text, symbol, lambda k=key: self._act(k), variant=variant)
            self.buttons[key] = made
            self.actions.add(made)
        self.detail.box.addWidget(self.actions)
        box.addWidget(self.detail)
        self.clear()

    def clear(self) -> None:
        self.picture, self.crashes = None, {}
        self.graph.show_commits([])
        for rows in self.lists.values():
            rows.clear()
        for key, label in self.VIEWS:
            self.chips[key].setText(label)
        self.chips["graph"].setChecked(True)
        self.pages.setCurrentIndex(0)
        self.hint.hide()
        self._choose("", None)

    def view(self) -> str:
        return self.VIEWS[self.pages.currentIndex()][0]

    def show_view(self, key: str) -> None:
        self.chips[key].setChecked(True)
        self.pages.setCurrentIndex([name for name, _ in self.VIEWS].index(key))
        self._hint()
        if key == "graph":
            self.graph.chosen.emit(self.graph.currentItem().data(VIEW) if self.graph.currentItem() else None)
        else:
            rows = self.lists[key]
            rows.setCurrentRow(-1)
            self._choose("", None)
        if key == "lost":
            self.lost_needed.emit()

    def _hint(self, text: str = "") -> None:
        key = self.view()
        if not text and self.picture is not None and key != "graph":
            text = self.HELP[key].replace("{trunk}", self.trunk())
            if not self.lists[key].count():
                text = self.EMPTY[key] + " " + text if key != "lost" else self.EMPTY[key]
        elif not text and self.picture is not None and self.picture.more:
            text = f"Los últimos {sum(bool(commit.sha) for commit in self.picture.commits)} commits de todas las ramas."
        self.hint.setText(text)
        self.hint.setVisible(bool(text))

    def trunk(self) -> str:
        return self.picture.trunk.split("/", 2)[-1].removeprefix("origin/") if self.picture and self.picture.trunk else "la rama principal"

    # --- what was read ---
    def show_picture(self, picture) -> None:
        self.picture = picture
        self.branch = next((branch.name for branch in picture.branches if branch.current), "")
        parents = {commit.sha: commit.parents for commit in picture.commits}
        head = next((commit.sha for commit in picture.commits for _, kind in commit.refs if kind == "head"), "") \
            or next((space.sha for space in picture.spaces if space.current), "")
        self._mine, pending = set(), [head]
        while pending:
            sha = pending.pop()
            if sha in parents and sha not in self._mine:
                self._mine.add(sha)
                pending.extend(parents[sha])
        self.graph.show_commits(picture.commits)
        self._show_branches()
        self.lists["spaces"].set_rows([(space, {
            "symbol": "laptop" if space.main else "folder", "color": theme.ACCENT if space.current else theme.TEXT_DIM,
            "title": Path(space.folder).name, "sub": space.branch or f"sin rama, en {space.sha[:7]}", "tip": space.folder, "quiet": space.missing,
            "pills": [*([("Estás aquí", "run")] if space.current else []), *([("La primera copia", "none")] if space.main and not space.current else []),
                      *([("La carpeta ya no existe", "err")] if space.missing else []),
                      *([(f"{space.dirty} sin commit", "warn")] if space.dirty else [])]}) for space in picture.spaces])
        self.lists["drawer"].set_rows([(item, {"symbol": "pull-down", "title": item["title"], "sub": "De " + item["branch"] if item["branch"] else "",
                                               "right": ago(item["when"])}) for item in picture.drawer])
        for key, total in (("branches", len(picture.branches) + picture.hidden), ("spaces", len(picture.spaces)), ("drawer", len(picture.drawer))):
            self.chips[key].setText(dict(self.VIEWS)[key] + (f"  {total}" if total else ""))
        self.keep.setEnabled(any(space.current and space.dirty for space in picture.spaces))
        if self.view() != "graph":
            self._choose("", None)
        self._hint()

    def _show_branches(self) -> None:
        rows = []
        for branch in self.picture.branches:
            crash = self.crashes.get(branch.sha)
            pills = []
            if branch.current:
                pills.append(("Estás aquí", "run"))
            if crash:
                pills.append((f"choca en {len(crash)}", "err"))
            elif crash == []:
                pills.append(("entra limpia", "ok"))
            if not branch.ahead and self.picture.trunk and self.picture.trunk.removeprefix("refs/heads/") != branch.name:
                pills.append(("ya está en " + self.trunk(), "none"))
            place = f"en {Path(branch.folder).name}" if branch.folder and not branch.current else "solo en GitHub" if branch.remote else ""
            rows.append((branch, {"symbol": "branch", "color": theme.ACCENT if branch.current else theme.TEXT_DIM, "title": branch.name,
                                  "sub": " · ".join(filter(None, [ago(branch.when), place, branch.title])), "pills": pills,
                                  "bar": (branch.behind, branch.ahead) if self.picture.trunk else None,
                                  "tip": "\n".join([branch.name, branch.title, *(["Choca en: " + ", ".join(crash[:8])] if crash else [])])}))
        self.lists["branches"].set_rows(rows)

    def show_clashes(self, crashes: dict) -> None:
        self.crashes = crashes
        if self.picture is not None:
            chosen, place = self.choice, self.lists["branches"].verticalScrollBar().value()
            self._show_branches()
            self.lists["branches"].verticalScrollBar().setValue(place)
            if chosen and chosen[0] == "branch":
                self._choose(*chosen)

    def show_lost(self, commits: list) -> None:
        self.lists["lost"].set_rows([(commit, {"symbol": "commit", "title": commit.title, "sub": f"{commit.sha[:8]} · {commit.author}",
                                               "right": ago(commit.when)}) for commit in commits])
        self._hint()

    # --- what is chosen ---
    def _choose(self, kind: str, value) -> None:
        self.choice = (kind, value) if kind else None
        self.detail.setVisible(bool(kind))
        shown: set[str] = set()
        title = about = ""
        if kind == "changes":
            title, about, shown = value.title, "Todavía no están en ningún commit.", {"commit", "save"}
        elif kind == "commit":
            title = value.title
            about = f"{value.sha[:10]} · {value.author} · {full_date(value.when)}"
            shown = {"space", "branch", "show"}
            if len(value.parents) < 2 and self.branch:
                shown.add("undo" if value.sha in self._mine else "bring")
        elif kind == "branch":
            title = value.name
            behind = f"le faltan {value.behind} de {self.trunk()}" if value.behind else f"al día con {self.trunk()}"
            about = " · ".join(filter(None, [f"{value.ahead} {'commit propio' if value.ahead == 1 else 'commits propios'}, {behind}" if self.picture.trunk else "",
                                             "choca en " + ", ".join(self.crashes[value.sha][:4]) if self.crashes.get(value.sha) else "", value.folder]))
            shown = {"find", "open" if value.folder and not value.current else "", "space" if not value.folder else "",
                     "switch" if not value.folder and not value.remote else "",
                     "delete" if not value.remote and not value.folder and not value.ahead and value.name != self.trunk() else ""}
        elif kind == "space":
            title, about = Path(value.folder).name, value.folder
            shown = {"open" if not value.current and not value.missing else "", "remove" if not value.main and not value.current else ""}
        elif kind == "saved":
            title, about, shown = value["title"], f"Guardado {ago(value['when'])}" + (f" desde {value['branch']}" if value["branch"] else ""), {"restore", "show"}
        elif kind == "lost":
            title, about, shown = value.title, f"{value.sha[:10]} · {value.author} · {full_date(value.when)}", {"rescue", "show"}
        self.title.setText(title)
        self.about.setText(about)
        self.about.setVisible(bool(about))
        self.buttons["space"].setText(" Abrirla en un espacio…" if kind == "branch" else " Espacio desde aquí…")
        for key, made in self.buttons.items():
            made.setVisible(key in shown)

    def _act(self, key: str) -> None:
        if key == "find":
            sha = self.choice[1].sha
            self.show_view("graph")
            if not self.graph.jump(sha):
                self._hint("Esa rama es más vieja que los commits del grafo.")
            return
        self.action.emit(key, self.choice)

    def set_busy(self, busy: bool) -> None:
        for widget in (self.actions, self.new_branch):
            widget.setEnabled(not busy)
        self.keep.setEnabled(not busy and self.picture is not None and any(space.current and space.dirty for space in self.picture.spaces))


class NewWork(QDialog):
    """Name of a branch or a workspace. It is also the confirmation."""

    def __init__(self, title: str, about: str, accept: str, *, starts=(), place: str = "", existing: str = "", switch: str = "", parent=None):
        super().__init__(parent)
        from PySide6.QtWidgets import QComboBox
        self.setWindowTitle(title)
        self.setMinimumWidth(540)
        self.place, self.existing = place, existing
        box = QVBoxLayout(self)
        box.setContentsMargins(24, 20, 24, 18)
        box.setSpacing(12)
        box.addWidget(plain(title, "ghCardTitle"))
        box.addWidget(plain(about, "repoDescription"))
        self.name = QLineEdit()
        self.name.setPlaceholderText("¿Qué vas a hacer? Por ejemplo: arreglar el faro")
        self.name.setAccessibleName("Nombre")
        self.name.setVisible(not existing)
        box.addWidget(self.name)
        self.start = QComboBox()
        self.start.setAccessibleName("Desde dónde empieza")
        for value, label in starts:
            self.start.addItem(label, value)
        self.start.setVisible(len(starts) > 1)
        box.addWidget(self.start)
        self.preview = plain("", "repoMetadata")
        box.addWidget(self.preview)
        self.check = QCheckBox(switch)
        self.check.setVisible(bool(switch))
        self.check.setChecked(bool(place))
        box.addWidget(self.check)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(button("Cancelar", action=self.reject))
        self.accept_button = button(accept, action=self.accept, variant="primary")
        row.addWidget(self.accept_button)
        box.addLayout(row)
        self.name.textChanged.connect(lambda _text: self._sync())
        self._sync()

    def branch(self) -> str:
        return self.existing or safe_name(self.name.text())

    def folder(self) -> str:
        return self.place.replace("@@", self.branch().replace("/", "-")) if self.place else ""

    def _sync(self) -> None:
        name = self.branch()
        self.preview.setText("" if not name else f"Rama {name}" + (f"\n{self.folder()}" if self.place else ""))
        self.accept_button.setEnabled(bool(name))
