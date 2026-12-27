"""Pages of the GitHub view. They show data and say what the user asked for; the panel runs it."""

from __future__ import annotations

import html
from pathlib import Path

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (QBoxLayout, QButtonGroup, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog,
                               QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget, QMenu, QPlainTextEdit, QPushButton,
                               QScrollArea, QSizePolicy, QSplitter, QStackedWidget, QTabWidget, QVBoxLayout, QWidget)

from core.github_hub import tone_of
from . import theme
from .gh_widgets import (MERGED, ROW, TONES, VIEW, Card, DiffView, Flow, LanguageBar, Prose, RowList, YearLights, ago, button, clock,
                         full_date, lasted, pill, plain, set_pill, split_diff)
from .gh_home import RepoHome
from .gh_map import MapView
from .gh_steps import StepsView
from .icons import icon
from .scenery import FaroCover

CHECK_WORDS = {"SUCCESS": "pasó", "FAILURE": "falló", "ERROR": "falló", "TIMED_OUT": "se pasó de tiempo",
               "CANCELLED": "cancelado", "SKIPPED": "omitido", "NEUTRAL": "neutral", "STALE": "viejo",
               "ACTION_REQUIRED": "pide una acción", "STARTUP_FAILURE": "no arrancó", "IN_PROGRESS": "corriendo",
               "QUEUED": "en cola", "PENDING": "pendiente", "WAITING": "esperando", "EXPECTED": "pendiente",
               "REQUESTED": "en cola"}
REASONS = {"ci_activity": "CI", "review_requested": "piden tu revisión", "mention": "te mencionaron", "assign": "te asignaron",
           "author": "es tuyo", "comment": "comentaste", "state_change": "cambió de estado", "subscribed": "lo sigues",
           "security_alert": "alerta de seguridad", "team_mention": "mencionaron a tu equipo", "manual": "lo sigues"}


def many(number: int, one: str, more: str) -> str:
    return f"{number} {one if number == 1 else more}"


def size_pills(added: int, gone: int) -> list[tuple[str, str]]:
    return ([(f"+{added}", "ok")] if added else []) + ([(f"−{gone}", "err")] if gone else [])


def state_symbol(state: str) -> tuple[str, str]:
    tone = tone_of(state)
    return ({"ok": "ok", "err": "err", "run": "run"}.get(tone, "none"),
            {"ok": theme.OK, "err": theme.ERR, "run": theme.ACCENT}.get(tone, theme.TEXT_FAINT))


def pull_symbol(pull: dict) -> tuple[str, str]:
    if pull["state"] == "MERGED":
        return "merge", MERGED
    if pull["state"] == "CLOSED":
        return "pull-closed", theme.ERR
    return ("pull-draft", theme.TEXT_DIM) if pull["draft"] else ("pull", theme.OK)


def pull_row(pull: dict, *, with_repo=False) -> tuple:
    symbol, color = pull_symbol(pull)
    text, tone = pull["verdict"]
    where = f"{pull['repo']} #{pull['number']}" if with_repo else f"#{pull['number']}"
    pills = [(text, tone)] if pull["state"] == "OPEN" else []
    return ("pull", pull["repo"], pull["number"]), {
        "symbol": symbol, "color": color, "title": pull["title"], "pills": pills, "right": ago(pull["updated"]),
        "sub": f"{where} · {pull['author']} · {pull['head']}", "tip": f"{pull['title']}\n{pull['head']} hacia {pull['base']}"}


def issue_row(issue: dict, *, with_repo=False) -> tuple:
    where = f"{issue['repo']} #{issue['number']}" if with_repo else f"#{issue['number']}"
    opened = issue["state"] == "OPEN"
    talk = f" · {many(issue['comments'], 'comentario', 'comentarios')}" if issue["comments"] else ""
    return ("issue", issue["repo"], issue["number"]), {
        "symbol": "dot" if opened else "ok", "color": theme.OK if opened else MERGED, "title": issue["title"],
        "sub": f"{where} · {issue['author']}{talk}", "pills": [(name, color) for name, color in issue["labels"][:3]],
        "right": ago(issue["updated"]), "tip": issue["title"]}


def run_row(repo: str, run: dict) -> tuple:
    symbol, color = state_symbol(run["state"])
    time = lasted(run["started"], run["updated"]) if run["done"] else CHECK_WORDS.get(run["state"], "")
    return ("run", repo, run["id"]), {
        "symbol": symbol, "color": color, "title": run["title"], "right": ago(run["started"] or run["updated"]),
        "sub": " · ".join(filter(None, [run["workflow"], run["branch"], run["author"], time]))}


def commit_row(repo: str, commit: dict) -> tuple:
    marks = [state_symbol(commit["ci"])] if commit["ci"] else []
    return ("commit", repo, commit["sha"]), {
        "symbol": "commit", "title": commit["title"], "marks": marks, "right": ago(commit["updated"]),
        "sub": f"{commit['sha'][:7]} · {commit['author']}", "tip": commit["title"],
        "pills": size_pills(commit["additions"], commit["deletions"])}


def scroller(body: QWidget, *, margins=(28, 22, 28, 28), spacing=18) -> tuple[QScrollArea, QVBoxLayout]:
    area = QScrollArea()
    area.setObjectName("ghScroll")
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    area.setWidget(body)
    box = QVBoxLayout(body)
    box.setContentsMargins(*margins)
    box.setSpacing(spacing)
    return area, box


# --- first time -----------------------------------------------------------------------------------
class FolderPicker(QWidget):
    """The folders the user allows. Nothing outside them is read."""

    def __init__(self, folders: list[str], parent=None):
        super().__init__(parent)
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(8)
        self.list = QListWidget()
        self.list.setObjectName("ghFolders")
        self.list.setAccessibleName("Carpetas donde puedo buscar")
        self.list.setMaximumHeight(120)
        box.addWidget(self.list)
        self.remove = button("Quitar", "close", self._remove, variant="ghost")
        row = QHBoxLayout()
        row.addWidget(button("Agregar carpeta…", "plus", self._add, variant="ghost"))
        row.addWidget(self.remove)
        row.addStretch(1)
        box.addLayout(row)
        for folder in folders:
            self._put(folder)
        self.list.itemSelectionChanged.connect(self._sync)
        self._sync()

    def _sync(self) -> None:
        self.remove.setVisible(bool(self.list.selectedItems()))
        self.list.setFixedHeight(max(1, min(3, self.list.count())) * 34 + 8)

    def _put(self, folder: str) -> None:
        if folder not in self.folders():
            self.list.addItem(folder)
            self.list.item(self.list.count() - 1).setSizeHint(QSize(100, 34))

    def _add(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Carpeta donde guardas tus proyectos", str(Path.home()))
        if folder:
            self._put(folder)
            self._sync()

    def _remove(self) -> None:
        for item in self.list.selectedItems():
            self.list.takeItem(self.list.row(item))
        self._sync()

    def folders(self) -> list[str]:
        return [self.list.item(row).text() for row in range(self.list.count())]


class Welcome(QWidget):
    """Before the first query: what the view will do and which folders it may read."""

    connect_requested = Signal(bool, list)   # remember the answer, folders to scan

    def __init__(self, folders: list[str], parent=None):
        super().__init__(parent)
        self.cover = FaroCover(self)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 24, 24, 24)
        outer.addStretch(3)
        self.card = QFrame()
        self.card.setObjectName("ghWelcome")
        self.card.setMaximumWidth(560)
        box = QVBoxLayout(self.card)
        box.setContentsMargins(28, 24, 28, 24)
        box.setSpacing(12)
        box.addWidget(plain("Tu GitHub, dentro del IDE", "repoTitle"))
        self.text = plain("Uso la sesión que ya tienes en gh. Veo tus PRs, issues y CI, y nada se cambia en GitHub sin que tú lo confirmes.",
                          "repoDescription")
        box.addWidget(self.text)
        self.scan = QCheckBox("Buscar mis repositorios en estas carpetas")
        self.scan.setChecked(bool(folders))
        box.addWidget(self.scan)
        self.picker = FolderPicker(folders)
        box.addWidget(self.picker)
        self.scan.toggled.connect(self.picker.setVisible)
        self.picker.setVisible(bool(folders))
        box.addWidget(plain("Solo leo nombres de carpetas y a qué repositorio apunta cada una. No abro tu código ni sigo enlaces.", "repoMetadata"))
        self.remember = QCheckBox("Conectar solo cada vez que abra esta vista")
        self.remember.setChecked(True)
        box.addWidget(self.remember)
        self.error = plain("", "ghError")
        self.error.hide()
        box.addWidget(self.error)
        self.go = button("Conectar con GitHub", "github", self._accept, variant="primary")
        row = QHBoxLayout()
        row.addWidget(self.go)
        row.addStretch(1)
        box.addLayout(row)
        center = QHBoxLayout()
        center.addStretch(1)
        center.addWidget(self.card, 10)
        center.addStretch(1)
        outer.addLayout(center)
        outer.addStretch(2)

    def _accept(self) -> None:
        self.connect_requested.emit(self.remember.isChecked(), self.picker.folders() if self.scan.isChecked() else [])

    def set_busy(self, busy: bool, error: str = "") -> None:
        self.go.setEnabled(not busy)
        self.go.setText("Conectando…" if busy else "Conectar con GitHub")
        self.error.setText(error)
        self.error.setVisible(bool(error))

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt API)
        super().resizeEvent(event)
        self.cover.setGeometry(0, 0, self.width(), min(360, self.height() // 2))
        self.cover.lower()


# --- repositories of the left ---------------------------------------------------------------------------
class RepoRail(QWidget):
    chosen = Signal(str)
    home = Signal()
    refresh = Signal()

    FILTERS = (("all", "Todos"), ("here", "En la PC"), ("pulls", "PRs"), ("red", "CI roja"), ("push", "Pendientes"))

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumWidth(230)
        self.repos: dict[str, dict] = {}
        self.items: dict[str, object] = {}
        self.login = ""
        self.mode = "all"
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(10)
        top = QHBoxLayout()
        top.setSpacing(8)
        self.home_button = button("Inicio", "home", self.home.emit)
        self.home_button.setObjectName("ghHome")
        self.home_button.setCheckable(True)
        top.addWidget(self.home_button, 1)
        self.refresh_button = button("", "refresh", self.refresh.emit, variant="ghost", tip="Actualizar todo (F5)")
        top.addWidget(self.refresh_button)
        box.addLayout(top)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Buscar un repositorio…")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        self.search.returnPressed.connect(self._open_first)
        box.addWidget(self.search)
        chips = Flow(6)
        self.group = QButtonGroup(self)
        self.chips = {}
        for key, label in self.FILTERS:
            chip = QPushButton(label)
            chip.setObjectName("ghChip")
            chip.setCheckable(True)
            chip.clicked.connect(lambda _checked=False, k=key: self.set_filter(k))
            self.group.addButton(chip)
            self.chips[key] = chip
            chips.add(chip)
        self.chips["all"].setChecked(True)
        box.addWidget(chips)
        self.list = RowList("Repositorios")
        self.list.opened.connect(self.chosen.emit)
        box.addWidget(self.list, 1)
        self.empty = plain("", "repoMetadata")
        self.empty.hide()
        box.addWidget(self.empty)
        self.tally = plain("", "repoMetadata")
        box.addWidget(self.tally)

    def clear(self) -> None:
        self.repos.clear()
        self.items.clear()
        self.list.clear()

    def show_repo(self, repo: dict) -> None:
        """Add a repository, or repaint it after something about it changed."""
        self.repos[repo["name"]] = repo
        view = self._view(repo)
        item = self.items.get(repo["name"])
        if item is None:
            self.items[repo["name"]] = self.list.add_row(repo["name"], view)
        else:
            self.list.show_view(item, view)
        self._apply(repo["name"])

    def _view(self, repo: dict) -> dict:
        owner, name = repo["name"].split("/", 1)
        state = repo.get("state")
        pills = []
        if state is not None:
            if state.conflicts:
                pills.append(("conflicto", "err"))
            if state.ahead:
                pills.append((f"↑{state.ahead}", "run"))
            if state.behind:
                pills.append((f"↓{state.behind}", "warn"))
            elif state.news:
                pills.append(("↓", "warn"))
            if state.pending:
                pills.append((f"{state.pending} Δ", "none"))
            elif state.excluded:
                pills.append((f"{state.excluded} excluido" + ("s" if state.excluded != 1 else ""), "warn"))
        if repo["pulls"]:
            pills.append((f"{repo['pulls']} PR", "ok"))
        marks = [state_symbol(repo["ci"])] if repo.get("ci") else []
        if repo.get("folder"):
            marks.append(("laptop", theme.TEXT_DIM))
        if repo["private"]:
            marks.append(("lock", theme.TEXT_FAINT))
        words = [repo["language"], "archivado" if repo["archived"] else "", "fork" if repo["fork"] else "", ago(repo["pushed"])]
        return {"dot": repo["color"] if repo["language"] else theme.BORDER,
                "title": name if owner.casefold() == self.login.casefold() else repo["name"],
                "sub": " · ".join(word for word in words if word), "pills": pills, "marks": marks, "quiet": repo["archived"],
                "tip": repo["name"] + ("\n" + repo["description"] if repo["description"] else "") + ("\n" + repo["folder"] if repo.get("folder") else "")}

    def set_filter(self, mode: str) -> None:
        self.mode = mode
        self.chips[mode].setChecked(True)
        self._filter()

    def _passes(self, repo: dict) -> bool:
        state = repo.get("state")
        if self.search.text().strip().casefold() not in (repo["name"] + " " + repo["language"]).casefold():
            return False
        return {"all": True, "here": bool(repo.get("folder")), "pulls": bool(repo["pulls"]), "red": tone_of(repo.get("ci", "")) == "err",
                "push": state is not None and bool(state.ahead or state.pending or state.behind or state.news)}[self.mode]

    def _apply(self, name: str) -> None:
        item = self.items[name]
        self.list.setRowHidden(self.list.row(item), not self._passes(self.repos[name]))

    def _filter(self, _text="") -> None:
        shown = 0
        for row in range(self.list.count()):
            hidden = not self._passes(self.repos[self.list.item(row).data(ROW)])
            self.list.setRowHidden(row, hidden)
            shown += not hidden
        self.empty.setVisible(shown == 0 and bool(self.repos))
        self.empty.setText("Ningún repositorio coincide con ese filtro.")

    def _open_first(self) -> None:
        for row in range(self.list.count()):
            if not self.list.isRowHidden(row):
                self.list.setCurrentRow(row)
                self.chosen.emit(self.list.item(row).data(ROW))
                return

    def mark(self, name: str) -> None:
        self.home_button.setChecked(not name)
        item = self.items.get(name)
        if item is None:
            self.list.clearSelection()
            self.list.setCurrentItem(None)
        else:
            self.list.setCurrentItem(item)

    def count(self, total: int) -> None:
        here = sum(bool(repo.get("folder")) for repo in self.repos.values())
        loaded = len(self.repos)
        text = many(max(total, loaded), "repositorio", "repositorios") if loaded >= total else f"{loaded} de {total} repositorios"
        self.tally.setText(text + (f" · {here} en esta PC" if here else ""))


# --- home --------------------------------------------------------------------------------------------------
class Home(QWidget):
    row_opened = Signal(object)
    scan_requested = Signal()
    fetch_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        body = QWidget()
        area, box = scroller(body)
        outer.addWidget(area)
        self.year = Card()
        self.hello = plain("", "ghHello", wrap=False)
        self.year.head.insertWidget(0, self.hello)
        self.lights = YearLights()
        self.year.box.addWidget(self.lights)
        self.facts = plain("", "repoDescription")
        self.year.box.addWidget(self.facts)
        box.addWidget(self.year)
        self.columns = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.columns.setSpacing(18)
        box.addLayout(self.columns)
        self.left, self.right = QVBoxLayout(), QVBoxLayout()
        for column in (self.left, self.right):
            column.setSpacing(18)
            self.columns.addLayout(column, 1)
        self.cards = {}
        for key, title, column in (("turn", "Te toca a ti", self.left), ("mine", "Tus PRs abiertos", self.left),
                                   ("issues", "Issues", self.left), ("folders", "En esta PC", self.right),
                                   ("red", "CI en rojo", self.right), ("notices", "Avisos sin leer", self.right)):
            card = Card(title)
            rows = RowList(title, fit=True)
            rows.opened.connect(self.row_opened)
            card.box.addWidget(rows)
            card.rows = rows
            card.note = plain("", "repoMetadata")
            card.note.hide()
            card.box.addWidget(card.note)
            card.hide()
            column.addWidget(card)
            self.cards[key] = card
        self.scan_button = button("Buscar en esta PC…", "find-folder", self.scan_requested.emit, variant="ghost")
        self.fetch_button = button("Traer novedades", "pull-down", self.fetch_requested.emit, variant="ghost",
                                   tip="Consulta GitHub para las carpetas con commits nuevos. No cambia tus archivos ni tus ramas.")
        self.fetch_button.hide()
        self.cards["folders"].head.addWidget(self.fetch_button)
        self.cards["folders"].head.addWidget(self.scan_button)
        self.left.addStretch(1)
        self.right.addStretch(1)
        self.quiet = plain("Todo al día: ningún PR, issue ni CI espera por ti.", "repoDescription")
        self.quiet.hide()
        box.insertWidget(1, self.quiet)
        box.addStretch(1)

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt API)
        super().resizeEvent(event)
        self.columns.setDirection(QBoxLayout.Direction.LeftToRight if self.width() >= 940 else QBoxLayout.Direction.TopToBottom)

    def _fill(self, key: str, rows: list, *, tone="none", limit=8, note="") -> None:
        card = self.cards[key]
        card.rows.set_rows(rows[:limit])
        hidden = len(rows) - limit
        text = note or (f"y {hidden} más" if hidden > 0 else "")
        card.note.setText(text)
        card.note.setVisible(bool(text))
        set_pill(card.tally, str(len(rows)) if rows else "", tone)
        card.setVisible(bool(rows) or bool(note))

    def show_account(self, report: dict, *, play=True) -> None:
        self.hello.setText("Hola, " + (report["name"].split(" ")[0] or report["login"]))
        self.lights.set_weeks(report["weeks"], play=play)
        best = max((day for week in report["weeks"] for day in week), key=lambda day: day["count"], default=None)
        facts = [f"{report['contributions']:,}".replace(",", " ") + " contribuciones en un año"]
        if report["streak"] > 1:
            facts.append(f"racha de {report['streak']} días")
        if best and best["count"]:
            facts.append(f"tu mejor día: {best['count']}")
        self.facts.setText(" · ".join(facts))
        ready = [pull for pull in report["pulls"] if pull["verdict"][1] in {"ok", "err", "warn"} or pull["verdict"][0] == "Sin CI"]
        turn = [*(pull_row(pull, with_repo=True) for pull in report["reviews"]),
                *(pull_row(pull, with_repo=True) for pull in report["others"] if pull not in report["reviews"]),
                *(issue_row(issue, with_repo=True) for issue in report["assigned"])]
        self._fill("turn", turn, tone="warn")
        waiting = [pull for pull in report["pulls"] if pull not in ready]
        self._fill("mine", [pull_row(pull, with_repo=True) for pull in ready + waiting])
        taken = {(issue["repo"], issue["number"]) for issue in report["assigned"]}
        self._fill("issues", [issue_row(issue, with_repo=True) for issue in report["received"]
                              if (issue["repo"], issue["number"]) not in taken])
        # CI that repeats itself says the same thing once.
        notices, seen = [], set()
        for notice in report["notices"]:
            key = (notice["repo"], notice["title"])
            if key in seen:
                continue
            seen.add(key)
            kind = {"PullRequest": "pull", "Issue": "issue"}.get(notice["type"])
            target = (kind, notice["repo"], notice["number"]) if kind and notice["number"] else ("ci" if notice["type"] == "CheckSuite" else "repo", notice["repo"], 0)
            notices.append((target, {"symbol": "bell", "title": notice["title"], "right": ago(notice["updated"]),
                                     "sub": f"{notice['repo']} · {REASONS.get(notice['reason'], notice['reason'])}"}))
        self._fill("notices", notices, limit=6)
        self._quiet()

    def show_red(self, repos: list[dict]) -> None:
        self._fill("red", [(("ci", repo["name"], 0), {"symbol": "err", "color": theme.ERR, "title": repo["name"],
                                                      "sub": f"rama {repo['branch']}", "right": ago(repo["pushed"])}) for repo in repos], tone="err")
        self._quiet()

    def show_folders(self, repos: list[dict], *, allowed: bool, scanning: str = "", missing: int = 0) -> None:
        rows = []
        for repo in repos:
            state = repo["state"]
            words = [many(state.ahead, "commit por subir", "commits por subir") if state.ahead else "",
                     many(state.behind, "por bajar", "por bajar") if state.behind else "",
                     "GitHub tiene commits nuevos" if state.news and not state.behind else "",
                     many(state.pending, "cambio sin commit", "cambios sin commit") if state.pending else "",
                     many(state.excluded, "excluido que no sube", "excluidos que no suben") if state.excluded and not state.pending else ""]
            rows.append((("repo", repo["name"], 0), {
                "symbol": "alert" if state.conflicts else "laptop", "color": theme.ERR if state.conflicts else theme.TEXT_DIM,
                "title": repo["name"].split("/", 1)[1], "sub": f"{state.branch or 'sin rama'} · " + ", ".join(word for word in words if word),
                "pills": [(f"↑{state.ahead}", "run")] if state.ahead else [], "tip": repo["folder"]}))
        note = scanning
        if not note and not allowed:
            note = "Dime en qué carpetas guardas tus proyectos y encuentro solo a qué repositorio pertenece cada uno."
        elif not note and not rows:
            note = "Todas tus copias están al día con lo último que bajaste."
        if missing and not scanning:
            note = (note + " " if note else "") + many(missing, "carpeta vinculada ya no existe.", "carpetas vinculadas ya no existen.")
        self._fill("folders", rows, tone="run", note=note if (note and not rows) or scanning or missing else "")
        self.cards["folders"].show()
        self.scan_button.setText("Buscar en esta PC…" if not allowed else "Buscar otra vez")
        self.scan_button.setEnabled(not scanning)
        self.fetch_button.setVisible(any(repo["state"].news for repo in repos))

    def _quiet(self) -> None:
        self.quiet.setVisible(not any(not self.cards[key].isHidden() for key in ("turn", "mine", "issues", "red")))


# --- one repository -------------------------------------------------------------------------------------------
class LocalStrip(QFrame):
    """The copy of this repository on the computer, next to what GitHub has."""

    action = Signal(str)
    copy_chosen = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("ghCard")
        box = QVBoxLayout(self)
        box.setContentsMargins(16, 12, 16, 12)
        box.setSpacing(10)
        top = QHBoxLayout()
        top.setSpacing(10)
        self.mark = QLabel()
        self.mark.setPixmap(icon("laptop", theme.TEXT_DIM, 20).pixmap(20, 20))
        top.addWidget(self.mark, 0, Qt.AlignmentFlag.AlignTop)
        words = QVBoxLayout()
        words.setSpacing(2)
        self.branch = plain("", "ghCardTitle")
        words.addWidget(self.branch)
        self.path = plain("", "repoMetadata")
        self.path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        words.addWidget(self.path)
        top.addLayout(words, 1)
        self.copies = QComboBox()
        self.copies.setAccessibleName("Copia de este repositorio")
        self.copies.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.copies.setMinimumContentsLength(16)
        self.copies.activated.connect(lambda index: self.copy_chosen.emit(self.copies.itemData(index)))
        top.addWidget(self.copies, 0, Qt.AlignmentFlag.AlignTop)
        box.addLayout(top)
        self.flow = Flow()
        self.pills = {key: pill() for key in ("ahead", "behind", "news", "dirty", "fresh")}
        self.flow.add(*self.pills.values())
        box.addWidget(self.flow)
        self.actions = Flow()
        self.buttons = {}
        for key, text, symbol, variant in (
                ("commit", "Crear commit…", "commit", "primary"), ("edit", "Editar archivos…", "code", ""),
                ("open", "Abrir en el IDE", "code", ""), ("clone", "Clonar en esta PC…", "clone", "primary"),
                ("space", "Espacio nuevo…", "plus", ""), ("pull", "Bajar cambios…", "pull-down", ""), ("push", "Subir commits…", "push", ""),
                ("create", "Crear PR…", "pull", ""), ("current", "", "pull", ""), ("check", "Comprobar remoto", "refresh", ""),
                ("diff", "Ver diferencias", "compare", "ghost"), ("link", "Ya la tengo: elegir carpeta…", "folder", "ghost")):
            made = button(text, symbol, lambda k=key: self.action.emit(k), variant=variant)
            self.buttons[key] = made
            self.actions.add(made)
        box.addWidget(self.actions)

    def show_copy(self, folder: str, copies: list, state, status, overview: dict | None, *, active=False, looked=True) -> None:
        """``state`` is what the folder says offline; ``status`` the last check against GitHub."""
        here = bool(folder)
        known = status is not None and status.behind is not None
        # The folder knows what it has uploaded, also when the push came from Bash or a terminal.
        ahead = state.ahead if state else status.ahead if known else None
        behind = status.behind if known else state.behind if state else None
        if not here:
            self.branch.setText("No está en esta PC")
            self.path.setText("Clónala, o elige la carpeta si ya la tienes." if looked else
                              "Si ya la tienes, búscala desde Inicio o elige la carpeta.")
        else:
            branch = status.branch if status else state.branch if state else ""
            upstream = status.upstream if status else state.upstream if state else ""
            self.branch.setText((branch or "HEAD separado") + (f"  →  {upstream}" if upstream else "  ·  solo en esta PC" if branch else "")
                                if state or status else "Leyendo la carpeta…")
            home = str(Path.home())
            self.path.setText("~" + folder[len(home):] if folder.startswith(home + "/") else folder)
        self.copies.blockSignals(True)
        self.copies.clear()
        for copy in copies:
            self.copies.addItem(Path(copy.folder).name + (" · worktree" if copy.worktree else ""), copy.folder)
            self.copies.setItemData(self.copies.count() - 1, copy.folder, Qt.ItemDataRole.ToolTipRole)
            if copy.folder == folder:
                self.copies.setCurrentIndex(self.copies.count() - 1)
        self.copies.setVisible(len(copies) > 1)
        self.copies.blockSignals(False)
        dirty = state.pending if state else status.local_changes if status else 0
        set_pill(self.pills["ahead"], many(ahead, "commit por subir", "commits por subir") if here and ahead else "", "run")
        set_pill(self.pills["behind"], many(behind, "commit por bajar", "commits por bajar") if here and behind else "", "warn")
        conflicts = state.conflicts if state else 0
        excluded = state.excluded if state else 0
        set_pill(self.pills["dirty"], many(conflicts, "conflicto", "conflictos") if conflicts else
                 many(dirty, "cambio sin commit", "cambios sin commit") if here and dirty else
                 many(excluded, "excluido que no puede subir", "excluidos que no pueden subir") if here and excluded else "",
                 "err" if conflicts else "warn" if excluded and not dirty else "none")
        news = state is not None and state.news and not behind and not (status is not None and status.fresh)
        clean = here and state is not None and not dirty and not ahead and not behind and not news and bool(state.upstream)
        fresh = status is not None and status.fresh
        set_pill(self.pills["news"], "GitHub tiene commits nuevos" if here and news else "", "warn")
        set_pill(self.pills["fresh"], "Al día con GitHub" if clean and fresh else "Sin cambios locales" if clean else "", "ok" if fresh else "none")
        self.flow.setVisible(any(not label.isHidden() for label in self.pills.values()))
        branch = (state.branch if state else "") or (status.branch if status else "")
        default = overview["branch"] if overview else ""
        current = next((pull for pull in (overview or {}).get("pulls", []) if not pull["fork"] and pull["head"] == branch), None)
        writable = overview is None or overview["permission"] in {"ADMIN", "MAINTAIN", "WRITE"}
        unpublished = here and state is not None and bool(branch) and not state.published
        shown = {"commit": here and bool(branch) and bool(dirty or (state.excluded if state else 0)) and not conflicts, "edit": here and active, "open": here and not active, "clone": not here, "link": not here, "check": here, "space": here and bool(state), "pull": here and bool(behind),
                 "push": here and writable and (bool(ahead) or unpublished), "diff": here and status is not None and bool(status.target) and status.head != status.target,
                 "create": here and bool(default) and bool(branch) and branch != default and current is None,
                 "current": here and current is not None and branch != default}
        self.buttons["push"].setText("Subir rama…" if unpublished else f"Subir {many(ahead or 0, 'commit', 'commits')}…")
        self.buttons["pull"].setEnabled(True)  # diverged opens the exits dialog, not a dead button
        self.buttons["pull"].setToolTip("" if self.buttons["pull"].isEnabled() else
                                        "Bajar o integrar los cambios de GitHub; si la rama divergió, eliges cómo.")
        if current:
            self.buttons["current"].setText(f"PR #{current['number']} · {current['verdict'][0]}")
            self.buttons["current"].setProperty("number", current["number"])
        for key, visible in shown.items():
            self.buttons[key].setVisible(visible)

    def set_enabled(self, enabled: bool) -> None:
        self.actions.setEnabled(enabled)
        self.copies.setEnabled(enabled)


class RepoPage(QWidget):
    row_opened = Signal(object)
    tab_needed = Signal(str)
    state_chosen = Signal(str, str)
    new_issue = Signal()
    web = Signal(str)

    TABS = (("home", "Inicio"), ("pulls", "Pull requests"), ("map", "Mapa"), ("issues", "Issues"), ("runs", "CI"), ("commits", "Commits"), ("releases", "Versiones"), ("readme", "Léeme"))

    def __init__(self, parent=None):
        super().__init__(parent)
        self.repo = ""
        box = QVBoxLayout(self)
        box.setContentsMargins(28, 20, 28, 16)
        box.setSpacing(12)
        head = QHBoxLayout()
        head.setSpacing(10)
        self.title = plain("", "repoTitle")
        self.title.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        head.addWidget(self.title, 1)
        self.web_button = button("Ver en GitHub", "external", lambda: self.web.emit("https://github.com/" + self.repo), variant="ghost")
        head.addWidget(self.web_button, 0, Qt.AlignmentFlag.AlignTop)
        box.addLayout(head)
        self.description = plain("", "repoDescription")
        box.addWidget(self.description)
        self.facts = Flow(14)
        self.fact = {}
        for key in ("visibility", "ci", "branch", "stars", "forks", "license", "pushed"):
            label = plain("", "ghFact", wrap=False)
            self.fact[key] = label
            self.facts.add(label)
        box.addWidget(self.facts)
        self.languages = LanguageBar()
        self.languages.hide()
        box.addWidget(self.languages)
        self.local = LocalStrip()
        box.addWidget(self.local)
        self.tabs = QTabWidget()
        self.tabs.setObjectName("ghTabs")
        self.tabs.setDocumentMode(True)
        self.tabs.tabBar().setDrawBase(False)
        self.lists: dict[str, RowList] = {}
        self.notes: dict[str, QLabel] = {}
        self.filters: dict[str, QComboBox] = {}
        for key, label in self.TABS:
            page = QWidget()
            inner = QVBoxLayout(page)
            inner.setContentsMargins(0, 10, 0, 0)
            inner.setSpacing(6)
            if key in {"pulls", "issues"}:
                row = QHBoxLayout()
                choice = QComboBox()
                choice.setAccessibleName("Estado de " + label)
                for value, text in (("OPEN", "Abiertos"), *((("MERGED", "Unidos"),) if key == "pulls" else ()), ("CLOSED", "Cerrados"), ("ALL", "Todos")):
                    choice.addItem(text, value)
                choice.activated.connect(lambda _index, k=key, c=choice: self.state_chosen.emit(k, c.currentData()))
                self.filters[key] = choice
                row.addWidget(choice)
                row.addStretch(1)
                if key == "issues":
                    self.issue_button = button("Nuevo issue…", "plus", self.new_issue.emit)
                    row.addWidget(self.issue_button)
                inner.addLayout(row)
            note = plain("Consultando GitHub…", "repoDescription")
            note.setContentsMargins(6, 10, 6, 10)
            self.notes[key] = note
            inner.addWidget(note)
            if key == "home":
                self.home = RepoHome()
                self.home.row_opened.connect(self.row_opened)
                self.home.tab_requested.connect(self.show_tab)
                self.home.web.connect(self.web)
                inner.addWidget(self.home, 1)
            elif key == "readme":
                self.readme = Prose("README del repositorio")
                self.readme.hide()
                inner.addWidget(self.readme, 1)
            elif key == "map":
                self.map = self.lists[key] = MapView()
                self.map.hide()
                inner.addWidget(self.map, 1)
            else:
                rows = RowList(label)
                rows.opened.connect(self.row_opened)
                self.lists[key] = rows
                inner.addWidget(rows, 1)
            inner.addStretch(0)
            self.tabs.addTab(page, label)
        self.tabs.currentChanged.connect(lambda index: self.tab_needed.emit(self.TABS[index][0]))
        box.addWidget(self.tabs, 1)

    def tab(self) -> str:
        return self.TABS[self.tabs.currentIndex()][0]

    def show_tab(self, key: str) -> None:
        self.tabs.setCurrentIndex([name for name, _ in self.TABS].index(key))

    def _count(self, key: str, total: int | None) -> None:
        index = [name for name, _ in self.TABS].index(key)
        self.tabs.setTabText(index, self.TABS[index][1] + (f"  {total}" if total else ""))

    def start(self, repo: dict) -> None:
        """Everything the catalog already knows, while the rest arrives."""
        self.repo = repo["name"]
        self.title.setText(repo["name"])
        self.show_facts(repo)
        self.languages.hide()
        for key, _ in self.TABS:
            self._count(key, repo.get({"pulls": "pulls", "issues": "issues"}.get(key, ""), 0) or None)
            if key != "home":
                self.wait(key)
        for choice in self.filters.values():
            choice.setCurrentIndex(0)

    def show_facts(self, data: dict) -> None:
        self.description.setText(data.get("description") or "")
        self.description.setVisible(bool(data.get("description")))
        tone = tone_of(data.get("ci", ""))
        values = {"visibility": ("Privado" if data.get("private") else "Público") + (" · archivado" if data.get("archived") else "")
                  + (f" · fork de {data['parent']}" if data.get("parent") else ""),
                  "ci": {"ok": "● CI en verde", "err": "● CI en rojo", "run": "● CI corriendo"}.get(tone, ""),
                  "branch": data.get("branch", ""), "stars": f"★ {data['stars']}" if data.get("stars") else "",
                  "forks": many(data["forks"], "fork", "forks") if isinstance(data.get("forks"), int) and data["forks"] else "",
                  "license": data.get("license", "") if data.get("license") not in {None, "NOASSERTION"} else "",
                  "pushed": "último push " + ago(data["pushed"]) if data.get("pushed") else ""}
        for key, label in self.fact.items():
            label.setText(values[key])
            label.setVisible(bool(values[key]))
        self.fact["ci"].setStyleSheet(f"color: {TONES.get(tone, theme.TEXT_DIM)};")

    def show_overview(self, data: dict, *, cached: bool = False, stale: str = "") -> None:
        self.home.show_data(self.repo, data, cached=cached, stale=stale)
        self.show_facts(data)
        self.languages.set_parts(data["languages"])
        self._count("pulls", data["pull_total"])
        self._count("issues", data["issue_total"])
        self.issue_button.setVisible(data["has_issues"])

    def wait(self, key: str) -> None:
        if key == "home":
            return
        self.notes[key].setText("Consultando GitHub…")
        self.notes[key].show()
        (self.readme if key == "readme" else self.lists[key]).hide()

    def fail(self, key: str, text: str) -> None:
        self.wait(key)
        self.notes[key].setText(text)

    def show_rows(self, key: str, rows: list, empty: str) -> None:
        self.notes[key].setText(empty)
        self.notes[key].setVisible(not rows)
        self.lists[key].set_rows(rows)
        self.lists[key].setVisible(bool(rows))

    def show_readme(self, text: str) -> None:
        self.notes["readme"].setText("Este repositorio no tiene README.")
        self.notes["readme"].setVisible(not text)
        self.readme.setVisible(bool(text))
        if text:
            from core.github_hub import resolve_readme
            self.readme.set_markdown(resolve_readme(text, self.repo, self.home.data.get("branch", "main")))
        self.home.show_readme(text)


# --- detail pages -----------------------------------------------------------------------------------------------
class DetailPage(QWidget):
    """Shared head: the way back, the title, its state and its actions."""

    back = Signal()
    action = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.data: dict = {}
        self.box = QVBoxLayout(self)
        self.box.setContentsMargins(28, 14, 28, 16)
        self.box.setSpacing(12)
        self.back_button = button("", "back", self.back.emit, variant="ghost")
        self.back_button.setAccessibleName("Volver al repositorio")
        row = QHBoxLayout()
        row.addWidget(self.back_button)
        row.addStretch(1)
        self.stamp = plain("", "repoMetadata", wrap=False)
        row.addWidget(self.stamp)
        row.addWidget(button("", "refresh", lambda: self.action.emit("refresh"), variant="ghost", tip="Actualizar (F5)"))
        self.box.addLayout(row)
        self.title = plain("", "repoTitle")
        self.box.addWidget(self.title)
        self.meta = Flow(10)
        self.state = pill()
        self.about = plain("", "repoDescription", wrap=False)
        self.meta.add(self.state, self.about)
        self.box.addWidget(self.meta)
        self.actions = Flow()
        self.buttons: dict[str, QPushButton] = {}
        self.box.addWidget(self.actions)

    def add_action(self, key: str, text: str, symbol: str, variant: str = "", tip: str = "") -> None:
        made = button(text, symbol, lambda: self.action.emit(key), variant=variant, tip=tip)
        self.buttons[key] = made
        self.actions.add(made)

    def head(self, repo: str, title: str, state: tuple[str, str], about: str, checked: str = "") -> None:
        self.back_button.setText(repo)
        self.title.setText(title)
        set_pill(self.state, *state)
        self.about.setText(about)
        self.stamp.setText("Actualizado " + ago(checked) if checked else "Consultando…")

    def set_busy(self, busy: bool) -> None:
        self.actions.setEnabled(not busy)


def thread_html(data: dict) -> str:
    """Description and comments. Names and dates are escaped here and bodies in the Markdown reader."""
    from .gh_widgets import render_markdown
    words = {"APPROVED": ("aprobó", theme.OK), "CHANGES_REQUESTED": ("pidió cambios", theme.WARN), "COMMENTED": ("revisó", theme.TEXT_DIM),
             "DISMISSED": ("revisión descartada", theme.TEXT_DIM), "comment": ("comentó", theme.TEXT_DIM)}
    parts = [render_markdown(data["body"]) if data["body"].strip() else f'<p style="color:{theme.TEXT_FAINT}">Sin descripción.</p>']
    for entry in data["thread"]:
        verb, color = words.get(entry["kind"], ("comentó", theme.TEXT_DIM))
        parts.append(f'<hr style="background-color:{theme.BORDER_SOFT}"><p><b>{html.escape(entry["author"])}</b> <span style="color:{color}">{verb}</span> '
                     f'<span style="color:{theme.TEXT_FAINT}">{html.escape(ago(entry["when"]))}</span></p>' + render_markdown(entry["body"]))
    return "".join(parts)


class DiffPane(QSplitter):
    """Files on the left, the changes of the chosen one on the right."""

    def __init__(self, parent=None):
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.setChildrenCollapsible(False)
        self.parts: dict[str, str] = {}
        self.files = RowList("Archivos cambiados")
        self.files.setMinimumWidth(150)
        self.files.opened.connect(self.show_file)
        self.files.currentItemChanged.connect(lambda item, _old: item is not None and self.show_file(item.data(ROW)))
        self.addWidget(self.files)
        self.view = DiffView()
        self.view.setMinimumWidth(180)
        self.addWidget(self.view)
        self.setStretchFactor(1, 1)
        self.setSizes([300, 700])

    def wait(self) -> None:
        self.parts = {}
        self.files.clear()
        self.view.setPlainText("Consultando los cambios…")

    def set_diff(self, diff: str) -> None:
        self.parts = {}
        rows = []
        for path, text in split_diff(diff):
            self.parts[path] = text
            added = sum(row.startswith("+") and not row.startswith("+++") for row in text.splitlines())
            gone = sum(row.startswith("-") and not row.startswith("---") for row in text.splitlines())
            name = path.rsplit("/", 1)
            kind = "nuevo" if "\nnew file mode" in text[:600] else "borrado" if "\ndeleted file mode" in text[:600] else ""
            rows.append((path, {"title": name[-1], "sub": " · ".join(filter(None, [name[0] if len(name) > 1 else "", kind])) or "raíz", "tip": path,
                                "pills": size_pills(added, gone)}))
        self.files.set_rows(rows)
        if rows:
            self.files.setCurrentRow(0)
        else:
            self.view.setPlainText("Sin cambios de archivos.")

    def show_file(self, path: str) -> None:
        self.view.show_diff(self.parts.get(path, ""))

    def fail(self, text: str) -> None:
        self.view.setPlainText(text)


class PullPage(DetailPage):
    check_opened = Signal(object, object)   # run and job
    diff_needed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.add_action("merge", "Unir…", "merge", "primary")
        self.add_action("auto", "Unir cuando pase la CI…", "merge")
        self.add_action("ready", "Marcar listo para revisar…", "eye")
        self.add_action("fix", "Que ISyCode arregle la CI", "sparkles")
        self.add_action("ai-review", "Que ISyCode lo revise", "sparkles")
        self.add_action("copy", "Abrir en una copia aparte…", "laptop", tip="Baja el PR a otra carpeta. La tuya se queda como está.")
        self.add_action("review", "Revisar…", "ok")
        self.add_action("comment", "Comentar…", "comment")
        self.add_action("state", "Cerrar…", "pull-closed", "ghost")
        self.add_action("web", "Ver en GitHub", "external", "ghost")
        self.tabs = QTabWidget()
        self.tabs.setObjectName("ghTabs")
        self.tabs.setDocumentMode(True)
        self.tabs.tabBar().setDrawBase(False)
        self.talk = Prose("Conversación del PR")
        self.tabs.addTab(self.talk, "Conversación")
        self.diff = DiffPane()
        self.tabs.addTab(self.diff, "Archivos")
        self.checks = RowList("Pruebas del PR")
        self.checks.opened.connect(lambda target: target and target[0] and self.check_opened.emit(*target))
        self.tabs.addTab(self.checks, "Pruebas")
        self.tabs.currentChanged.connect(lambda index: index == 1 and self.diff_needed.emit())
        self.merge_note = plain("", "repoDescription")
        self.merge_note.hide()
        self.bypass = QCheckBox("Mergear con bypass: saltar las reglas de la rama")
        self.bypass.setAccessibleName("Mergear con bypass")
        self.bypass.hide()
        self.bypass.toggled.connect(lambda _checked: self._merge_state())
        self.box.addWidget(self.merge_note)
        self.box.addWidget(self.bypass)
        self.box.addWidget(self.tabs, 1)

    def start(self, repo: str, number: int, title: str = "") -> None:
        self.data = {}
        self.head(repo, title or f"PR #{number}", ("", "none"), f"#{number}")
        self.talk.setHtml("<p>Consultando GitHub…</p>")
        self.checks.clear()
        self.diff.wait()
        for index, name in enumerate(("Conversación", "Archivos", "Pruebas")):
            self.tabs.setTabText(index, name)
        for made in self.buttons.values():
            made.hide()
        self.buttons["web"].show()
        self.merge_note.hide()
        self.bypass.hide()
        self.bypass.setChecked(False)

    def show_pull(self, pull: dict) -> None:
        fresh = self.data.get("number") != pull["number"] or self.data.get("repo") != pull["repo"]
        self.data = pull
        self.head(pull["repo"], pull["title"], pull["verdict"],
                  f"#{pull['number']} · {pull['author']} · {pull['head']}  →  {pull['base']} · +{pull['additions']} −{pull['deletions']}", pull["checked"])
        place = self.talk.verticalScrollBar().value()
        self.talk.setHtml(thread_html(pull))
        if not fresh:
            self.talk.verticalScrollBar().setValue(place)
        self.tabs.setTabText(1, f"Archivos  {pull['changed']}")
        failed = sum(tone_of(check["state"]) == "err" for check in pull["checks"])
        self.tabs.setTabText(2, "Pruebas" + (f"  {failed} en rojo" if failed else f"  {len(pull['checks'])}" if pull["checks"] else ""))
        rows = []
        for check in pull["checks"]:
            symbol, color = state_symbol(check["state"])
            word = CHECK_WORDS.get(check["state"], check["state"].lower())
            time = lasted(check["started"], check["finished"])
            rows.append(((check["run"], check["job"]) if check["run"] else None, {"symbol": symbol, "color": color, "title": check["name"],
                                                "sub": " · ".join(filter(None, [check["group"], word])), "right": time}))
        if not rows:
            rows = [(None, {"symbol": "none", "title": "Este PR no tiene pruebas", "sub": "El repositorio no corre nada en esta rama."})]
        self.checks.set_rows(rows)
        opened = pull["state"] == "OPEN"
        tone = tone_of(pull["ci"])
        show = {"merge": opened and pull["can_merge"] and not pull["draft"], "ready": opened and pull["draft"] and pull["can_edit"],
                "auto": opened and pull["can_merge"] and pull["auto_allowed"] and tone == "run" and not pull["auto"] and not pull["draft"],
                "fix": failed > 0 and opened, "ai-review": opened, "copy": opened, "comment": True, "review": opened and not pull["mine"],
                "state": pull["can_edit"] and pull["state"] != "MERGED", "web": True}
        for key, visible in show.items():
            self.buttons[key].setVisible(visible)
        self._merge_state()
        self.buttons["state"].setText("Cerrar…" if opened else "Reabrir…")

    def bypass_checked(self) -> bool:
        return not self.bypass.isHidden() and self.bypass.isChecked()

    def _merge_state(self) -> None:
        """The merge box: what blocks, and the bypass checkbox when GitHub allows one.

        Conflicts never merge. Rule blockers (required checks, reviews) merge only with
        the checkbox on, and only when the API proved this account may bypass; without
        that proof the button stays off and says why.
        """
        pull = self.data
        if not pull:
            return
        gate = pull.get("gate") or {}
        blockers = list(gate.get("blockers") or [])
        tone = tone_of(pull["ci"])
        if tone == "run" and not blockers:
            blockers = ["La CI sigue corriendo"]
        elif tone == "err" and not blockers:
            blockers = ["La CI falló"]
        hard = pull["mergeable"] == "CONFLICTING" or pull["merge_state"] == "DIRTY" or pull["draft"]
        opened = pull["state"] == "OPEN" and pull["can_merge"]
        may_bypass = gate.get("bypass") is True
        self.bypass.setVisible(opened and bool(blockers) and may_bypass and not hard)
        if self.bypass.isHidden():
            self.bypass.setChecked(False)
        lines = []
        if opened and blockers:
            lines.append("Para unir falta: " + "; ".join(blockers) + ".")
            if may_bypass:
                lines.append("Tu cuenta puede saltar estas reglas con bypass: " + (gate.get("bypass_reason") or "bypass disponible") +
                             ". Activa la palomita y el botón se enciende, como en GitHub.")
            elif gate.get("bypass") is None:
                lines.append("La API no confirmó si tu cuenta tiene bypass; sin esa prueba no se salta nada.")
            elif gate.get("protected"):
                lines.append("Sin bypass para tu cuenta: " + (gate.get("bypass_reason") or "las reglas también te aplican") + ".")
        lines += [note for note in gate.get("notes") or [] if opened]
        self.merge_note.setText(chr(10).join(lines))
        self.merge_note.setVisible(bool(lines))
        enabled = opened and not hard and bool(pull["methods"]) and (not blockers or self.bypass_checked())
        self.buttons["merge"].setEnabled(enabled)
        if enabled and self.bypass_checked():
            tip = "Unir saltando las reglas de la rama (bypass). Se pedirá confirmación."
        elif hard:
            tip = "No se puede unir: " + pull["verdict"][0].lower() + "."
        elif blockers:
            tip = "No se puede unir todavía: " + blockers[0].lower() + "."
        else:
            tip = ""
        self.buttons["merge"].setToolTip(tip)


class IssuePage(DetailPage):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.add_action("work", "Trabajarlo con ISyCode", "sparkles", "primary")
        self.add_action("comment", "Comentar…", "comment")
        self.add_action("state", "Cerrar…", "ok")
        self.add_action("web", "Ver en GitHub", "external", "ghost")
        self.talk = Prose("Conversación del issue")
        self.box.addWidget(self.talk, 1)

    def start(self, repo: str, number: int, title: str = "") -> None:
        self.data = {}
        self.head(repo, title or f"Issue #{number}", ("", "none"), f"#{number}")
        self.talk.setHtml("<p>Consultando GitHub…</p>")
        for key, made in self.buttons.items():
            made.setVisible(key == "web")

    def show_issue(self, issue: dict) -> None:
        self.data = issue
        opened = issue["state"] == "OPEN"
        labels = "".join(f" · {name}" for name, _ in issue["labels"])
        self.head(issue["repo"], issue["title"], ("Abierto", "ok") if opened else ("Cerrado", "merged"),
                  f"#{issue['number']} · {issue['author']} · {full_date(issue['created'])}{labels}", issue["checked"])
        self.talk.setHtml(thread_html(issue))
        for key, visible in {"work": opened, "comment": True, "state": issue["can_edit"], "web": True}.items():
            self.buttons[key].setVisible(visible)
        self.buttons["state"].setText("Cerrar…" if opened else "Reabrir…")


class RunPage(DetailPage):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.add_action("fix", "Que ISyCode lo arregle", "sparkles", "primary")
        self.add_action("rerun", "Repetir lo que falló…", "play")
        self.add_action("again", "Repetir todo…", "play")
        self.add_action("cancel", "Detener…", "stop")
        self.add_action("web", "Ver en GitHub", "external", "ghost")
        split = QSplitter(Qt.Orientation.Horizontal)
        split.setChildrenCollapsible(False)
        self.jobs = RowList("Trabajos y pasos")
        self.jobs.setMinimumWidth(160)
        split.addWidget(self.jobs)
        self.log = StepsView()
        self.log.setMinimumWidth(180)
        split.addWidget(self.log)
        split.setStretchFactor(1, 1)
        split.setSizes([360, 640])
        self.box.addWidget(split, 1)
        self.timings: dict = {}
        self._clock = QTimer(self)
        self._clock.setInterval(1000)
        self._clock.timeout.connect(self._tick)

    def set_timings(self, known: dict) -> None:
        self.timings = known
        self._tick()

    def _tick(self) -> None:
        """The clocks move by themselves between two answers of GitHub."""
        if not self.data or self.data.get("done", True) or not self.isVisible():
            self._clock.stop()
            return
        for index, job in enumerate(self.data["jobs"]):
            if job["state"] == "IN_PROGRESS" and index < self.jobs.count():
                view = dict(self.jobs.item(index).data(VIEW))
                view["right"] = clock(job["started"], self.timings.get(job["name"], {}).get("", 0))
                self.jobs.item(index).setData(VIEW, view)
        self.log.tick(self.timings)

    def showEvent(self, event) -> None:  # noqa: N802 (Qt API)
        super().showEvent(event)
        self._clock.start()

    def start(self, repo: str, number: int) -> None:
        self.data, self.timings = {}, {}
        self.head(repo, "Ejecución de CI", ("", "none"), "")
        self.jobs.clear()
        self.log.clear()
        for key, made in self.buttons.items():
            made.setVisible(key == "web")

    def show_run(self, run: dict) -> None:
        self.data = run
        tone = tone_of(run["state"])
        self.head(run["repo"], run["title"], (CHECK_WORDS.get(run["state"], "Terminó").capitalize(), tone),
                  " · ".join(filter(None, [run["workflow"], run["branch"], run["author"], ago(run["started"]),
                                           lasted(run["started"], run["updated"]) if run["done"] else ""])), run["checked"])
        rows = []
        for job in run["jobs"]:
            symbol, color = state_symbol(job["state"])
            active = next((step["name"] for step in job["steps"] if step["state"] == "IN_PROGRESS"), "")
            sub = CHECK_WORDS.get(job["state"], job["state"].lower())
            rows.append((job["id"], {"symbol": symbol, "color": color, "title": job["name"],
                                    "right": lasted(job["started"], job["finished"]),
                                    "sub": sub + (" · " + active if active else ""), "tip": "Ver pasos y registro"}))
        scroll = self.jobs.verticalScrollBar().value()
        self.jobs.set_rows(rows)
        self.jobs.verticalScrollBar().setValue(scroll)
        if run["done"]:
            self._clock.stop()
        else:
            self._clock.start()
            self._tick()
        for key, visible in {"fix": tone == "err", "rerun": tone == "err", "again": run["done"], "cancel": not run["done"], "web": True}.items():
            self.buttons[key].setVisible(visible)


class CommitPage(DetailPage):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.add_action("web", "Ver en GitHub", "external", "ghost")
        self.diff = DiffPane()
        self.box.addWidget(self.diff, 1)

    def start(self, repo: str, commit: dict) -> None:
        self.data = commit
        self.head(repo, commit["title"], (commit["sha"][:7], "none"), f"{commit['author']} · {full_date(commit['updated'])}")
        self.stamp.setText("")
        self.diff.wait()


class ReleasePage(DetailPage):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.add_action("web", "Ver en GitHub", "external", "ghost")
        self.notes = Prose("Notas de la versión")
        self.box.addWidget(self.notes, 1)

    def start(self, repo: str, release: dict) -> None:
        from .gh_widgets import render_markdown
        self.data = release
        state = ("Borrador", "none") if release["draft"] else ("Prueba", "warn") if release["prerelease"] else ("Última", "ok") if release["latest"] else (release["tag"], "none")
        self.head(repo, release["title"], state, f"{release['tag']} · {release['author']} · {full_date(release['updated'])}")
        self.stamp.setText("")
        files = "".join(f"<li>{html.escape(name)} · {size / 1e6:.1f} MB · {many(downloads, 'descarga', 'descargas')}</li>" for name, size, downloads in release["assets"])
        self.notes.setHtml((render_markdown(release["body"]) or "<p>Sin notas.</p>") + (f"<h3>Archivos</h3><ul>{files}</ul>" if files else ""))


# --- dialogs --------------------------------------------------------------------------------------------------------
class Confirm(QDialog):
    """The only door to a write. It says what will happen, where and as whom."""

    def __init__(self, title: str, lines: list[str], accept: str, *, who: str = "", text: str | None = None, placeholder: str = "",
                 choices: list[tuple[str, str]] = (), danger=False, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(480)
        self.box = QVBoxLayout(self)
        self.box.setContentsMargins(24, 20, 24, 18)
        self.box.setSpacing(12)
        self.box.addWidget(plain(title, "ghCardTitle"))
        for row in lines:
            self.box.addWidget(plain(row, "repoDescription"))
        self.choice = None
        if choices:
            self.choice = QComboBox()
            for value, label in choices:
                self.choice.addItem(label, value)
            self.box.addWidget(self.choice)
        self.edit = None
        if text is not None:
            self.edit = QPlainTextEdit(text)
            self.edit.setPlaceholderText(placeholder)
            self.edit.setMinimumHeight(120)
            self.box.addWidget(self.edit)
        if who:
            self.box.addWidget(plain("Se hará en GitHub como " + who + ".", "repoMetadata"))
        self.buttons = QDialogButtonBox()
        self.cancel = self.buttons.addButton("Cancelar", QDialogButtonBox.ButtonRole.RejectRole)
        self.accept_button = self.buttons.addButton(accept, QDialogButtonBox.ButtonRole.AcceptRole)
        self.accept_button.setProperty("variant", "danger" if danger else "primary")
        self.cancel.setDefault(True)
        self.accept_button.setAutoDefault(False)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        self.box.addWidget(self.buttons)

    def text(self) -> str:
        return self.edit.toPlainText().strip() if self.edit else ""

    def chosen(self) -> str:
        return self.choice.currentData() if self.choice else ""


class Compose(Confirm):
    """New pull request or issue: a title line on top of the text."""

    def __init__(self, title: str, lines: list[str], accept: str, *, subject: str, text: str, who: str, draft=False, parent=None):
        super().__init__(title, lines, accept, who=who, text=text, placeholder="Descripción en Markdown", parent=parent)
        self.subject = QLineEdit(subject)
        self.subject.setPlaceholderText("Título")
        self.box.insertWidget(self.box.indexOf(self.edit), self.subject)
        self.draft = QCheckBox("Abrirlo como borrador")
        self.draft.setVisible(draft)
        self.box.insertWidget(self.box.indexOf(self.edit) + 1, self.draft)
        self.subject.textChanged.connect(self._sync)
        self._sync()
        self.setMinimumWidth(560)

    def _sync(self, _text="") -> None:
        self.accept_button.setEnabled(bool(self.subject.text().strip()))


class MergeDialog(Confirm):
    """GitHub's merge box: method, commit title and message, e-mail state, bypass oath.

    With bypass on, the accept button stays off until the operator checks that they know
    the branch rules are being skipped. The e-mail line says what the API could prove:
    verified primary, unverified, or not readable without the ``user`` scope.
    """

    def __init__(self, pull: dict, methods: list[tuple[str, str]], *, who: str = "", bypass=False, parent=None):
        gate = pull.get("gate") or {}
        lines = [f"#{pull['number']} {pull['title']}", f"{pull['head']}  →  {pull['base']}, en {pull['repo']}."]
        if bypass:
            lines.append("BYPASS: se saltan las reglas de la rama (" + "; ".join(gate.get("blockers") or ["reglas sin cumplir"]) +
                         "). GitHub lo registra como merge con bypass de tu cuenta.")
        email = pull.get("email") or {}
        if email.get("known") and email.get("verified"):
            lines.append("El commit saldrá con tu correo principal verificado" +
                         (f" ({email['masked']})" if email.get("masked") else "") + ".")
        elif email.get("known"):
            lines.append("Ojo: tu correo principal no está verificado en GitHub; el commit puede salir sin verificar.")
        else:
            lines.append("No pude leer tus correos (la sesión de gh no trae el permiso user), "
                         "así que no confirmo si el commit saldrá verificado.")
        defaults = pull.get("merge_defaults") or {}
        if defaults.get("delete_branch"):
            lines.append("El repositorio borra la rama del PR al unir.")
        super().__init__("Unir PR con bypass" if bypass else "Unir PR", lines, "Unir con bypass" if bypass else "Unir",
                         who=who, text="", placeholder="Mensaje del commit (opcional)", choices=methods,
                         danger=bypass, parent=parent)
        self.pull = pull
        self.subject = QLineEdit("")
        self.subject.setPlaceholderText("Título del commit")
        self.box.insertWidget(self.box.indexOf(self.edit), self.subject)
        self.oath = QCheckBox("Entiendo que salto las reglas de la rama y quiero unir así")
        self.oath.setVisible(bypass)
        self.box.insertWidget(self.box.indexOf(self.edit) + 1, self.oath)
        self.oath.toggled.connect(lambda _checked: self._sync())
        self.choice.currentIndexChanged.connect(lambda _index: self._prefill())
        self._prefill()
        self.setMinimumWidth(560)

    def _prefill(self) -> None:
        pull, method = self.pull, self.chosen()
        defaults = pull.get("merge_defaults") or {}
        if method == "squash":
            title = pull["title"] + f" (#{pull['number']})"
            message = pull.get("body") or ""
        elif method == "rebase":
            title, message = "", ""
        else:
            title = f"Merge pull request #{pull['number']} from {pull['head']}"
            message = pull["title"] if defaults.get("merge_message") == "PR_TITLE" else ""
        self.subject.setText(title)
        self.edit.setPlainText(message[:4000])
        self._sync()

    def _sync(self) -> None:
        self.accept_button.setEnabled(self.oath.isHidden() or self.oath.isChecked())

    def title_text(self) -> str:
        return self.subject.text().strip()


class ScanDialog(QDialog):
    def __init__(self, folders: list[str], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Buscar mis repositorios en esta PC")
        self.setMinimumWidth(500)
        box = QVBoxLayout(self)
        box.setContentsMargins(24, 20, 24, 18)
        box.setSpacing(12)
        box.addWidget(plain("¿Dónde guardas tus proyectos?", "ghCardTitle"))
        box.addWidget(plain("Solo leo nombres de carpetas y a qué repositorio apunta cada una. No abro tu código ni sigo enlaces.", "repoDescription"))
        self.picker = FolderPicker(folders)
        box.addWidget(self.picker)
        buttons = QDialogButtonBox()
        buttons.addButton("Cancelar", QDialogButtonBox.ButtonRole.RejectRole)
        self.forget = buttons.addButton("Quitar permiso", QDialogButtonBox.ButtonRole.ResetRole)
        self.forget.setProperty("variant", "danger")
        go = buttons.addButton("Buscar", QDialogButtonBox.ButtonRole.AcceptRole)
        go.setProperty("variant", "primary")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        box.addWidget(buttons)


__all__ = ["CommitPage", "Compose", "Confirm", "MergeDialog", "Home", "IssuePage", "PullPage", "QMenu", "QStackedWidget", "ReleasePage",
           "RepoPage", "RepoRail", "RunPage", "ScanDialog", "Welcome", "commit_row", "issue_row", "many", "pull_row", "run_row"]
