"""Repository front page: GitHub's main page, in ISyCode's own clothes."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QPushButton, QScrollArea,
                               QVBoxLayout, QWidget)

from core.github_hub import resolve_readme, tone_of
from . import theme
from .gh_widgets import Card, Flow, LanguageBar, Prose, ago, button, pill, plain
from .icons import icon


def _size(kb: int) -> str:
    if kb >= 1024 * 1024:
        return f"{kb / 1024 / 1024:.1f} GB"
    if kb >= 1024:
        return f"{kb / 1024:.1f} MB"
    return f"{kb} KB"


class RepoHome(QWidget):
    row_opened = Signal(object)
    tab_requested = Signal(str)
    web = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.repo = ""
        self.data: dict = {}
        area = QScrollArea()
        area.setObjectName("ghScroll")
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.Shape.NoFrame)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = QWidget()
        area.setWidget(body)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(area)
        self.box = QVBoxLayout(body)
        self.box.setContentsMargins(2, 10, 2, 16)
        self.box.setSpacing(12)
        self.age = plain("", "repoMetadata")
        self.box.addWidget(self.age)
        self.stats = Card("El repositorio en cifras")
        self.stat_flow = Flow(8)
        self.stats.box.addWidget(self.stat_flow)
        self.topics = Flow(6)
        self.stats.box.addWidget(self.topics)
        self.languages = LanguageBar()
        self.stats.box.addWidget(self.languages)
        self.legend = plain("", "repoMetadata")
        self.stats.box.addWidget(self.legend)
        self.box.addWidget(self.stats)
        self.people = Card("Gente")
        self.people_box = QVBoxLayout()
        self.people_box.setSpacing(8)
        self.people.box.addLayout(self.people_box)
        self.box.addWidget(self.people)
        self.activity = Card("Actividad reciente")
        self.activity_box = QVBoxLayout()
        self.activity_box.setSpacing(4)
        self.activity.box.addLayout(self.activity_box)
        self.box.addWidget(self.activity)
        self.tree = Card("Raíz de la rama por defecto")
        self.tree_flow = Flow(6)
        self.tree.box.addWidget(self.tree_flow)
        self.tree_note = plain("Sin el último commit por entrada: eso pediría una llamada por archivo "
                               "y no vale martillar la API por decoración.", "repoMetadata")
        self.tree.box.addWidget(self.tree_note)
        self.box.addWidget(self.tree)
        self.readme_card = Card("Léeme")
        self.readme = Prose("README en la portada")
        self.readme.setMinimumHeight(380)
        self.readme_card.box.addWidget(self.readme)
        self.readme_note = plain("", "repoMetadata")
        self.readme_card.box.addWidget(self.readme_note)
        self.box.addWidget(self.readme_card)
        self.box.addStretch(1)

    # --- helpers ---------------------------------------------------------------------------------
    def _clear(self, layout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
            elif item.layout():
                self._clear(item.layout())

    def _chip(self, login: str, avatar_url: str, extra: str = "") -> QPushButton:
        chip = QPushButton(" " + login + (f" · {extra}" if extra else ""))
        chip.setProperty("variant", "ghost")
        chip.setToolTip("Abrir el perfil de " + login + " en GitHub")
        raw = (self.data.get("avatars") or {}).get(avatar_url)
        if raw:
            pixmap = QPixmap()
            if pixmap.loadFromData(raw):
                from PySide6.QtGui import QIcon
                chip.setIcon(QIcon(pixmap.scaled(20, 20, Qt.AspectRatioMode.KeepAspectRatio,
                                                 Qt.TransformationMode.SmoothTransformation)))
        else:
            chip.setIcon(icon("eye", theme.SYN_KEYWORD, 16))
        chip.clicked.connect(lambda _checked=False, who=login: self.web.emit("https://github.com/" + who))
        return chip

    # --- data ------------------------------------------------------------------------------------
    def show_data(self, repo: str, data: dict, *, cached: bool = False, stale: str = "") -> None:
        self.repo, self.data = repo, data
        checked = data.get("checked", "")
        self.age.setText(("Datos guardados de " + ago(checked) + " · " if cached and checked else
                          "Datos de " + ago(checked) + " · " if checked else "") + stale)
        self.age.setVisible(bool(self.age.text()))
        for flow in (self.stat_flow, self.topics, self.tree_flow):
            flow.members.clear()
            while flow.count() if hasattr(flow, "count") else False:
                pass
            for child in flow.findChildren(QWidget, options=Qt.FindChildOption.FindDirectChildrenOnly):
                child.hide()
                child.deleteLater()
        stats = [(f"★ {data.get('stars', 0)}", "warn"), (f"{data.get('forks', 0)} forks", "none"),
                 (f"{data.get('watchers', 0)} mirando", "none"),
                 (f"{data.get('pull_total', 0)} PR abiertos", "ok"),
                 (f"{data.get('issue_total', 0)} issues", "none"),
                 (f"{data.get('branches', 0)} ramas", "run"), (f"{data.get('tags', 0)} tags", "none"),
                 (f"{data.get('release_total', 0)} versiones", "ok")]
        if data.get("size_kb"):
            stats.append((_size(data["size_kb"]), "none"))
        if data.get("license") and data["license"] != "NOASSERTION":
            stats.append((data["license"], "none"))
        if data.get("branch"):
            stats.append(("rama " + data["branch"], "run"))
        for text, tone in stats:
            self.stat_flow.add(pill(text, tone))
        if data.get("homepage"):
            home = button(data["homepage"], "external",
                          lambda _c=False, url=data["homepage"]: self.web.emit(url), variant="ghost")
            self.stat_flow.add(home)
        for topic in data.get("topics", []):
            self.topics.add(pill("#" + topic, "run"))
        languages = [tuple(part) for part in data.get("languages", [])]
        self.languages.set_parts(languages)
        self.legend.setText(" · ".join(f"{name} {share:.1%}" for name, _c, share in languages))
        self._people(data)
        self._activity(data)
        entries = sorted(data.get("tree", []), key=lambda e: (e.get("type") != "tree", e.get("name", "").lower()))
        for entry in entries[:80]:
            folder = entry.get("type") == "tree"
            self.tree_flow.add(pill((entry["name"] + "/") if folder else entry["name"], "run" if folder else "none"))
        if len(entries) > 80:
            self.tree_flow.add(pill(f"y {len(entries) - 80} más", "warn"))
        self.tree.setVisible(bool(entries))

    def _people(self, data: dict) -> None:
        self._clear(self.people_box)
        collaborators = data.get("collaborators") or []
        contributors = data.get("contributors") or []
        if collaborators:
            self.people_box.addWidget(plain("Colaboradores con acceso", "repoMetadata"))
            flow = Flow(6)
            for person in collaborators:
                flow.add(self._chip(person["login"], person.get("avatar", "")))
            self.people_box.addWidget(flow)
        elif data.get("collaborator_total") is None:
            self.people_box.addWidget(plain("GitHub no deja ver los colaboradores con tu permiso; "
                                            "abajo van los contribuidores por commits.", "repoMetadata"))
        if contributors:
            self.people_box.addWidget(plain("Contribuidores por commits", "repoMetadata"))
            flow = Flow(6)
            for person in contributors:
                flow.add(self._chip(person["login"], person.get("avatar", ""),
                                    f"{person.get('contributions', 0)} commits"))
            self.people_box.addWidget(flow)
        elif data.get("contributors_why"):
            self.people_box.addWidget(plain("No se pudieron leer los contribuidores: "
                                            + data["contributors_why"], "repoMetadata"))
        if not collaborators and not contributors and not data.get("contributors_why"):
            self.people_box.addWidget(plain("Sin gente que mostrar todavía.", "repoMetadata"))

    def _activity(self, data: dict) -> None:
        self._clear(self.activity_box)
        for commit in data.get("commits", []):
            row = QHBoxLayout()
            row.setSpacing(8)
            tone = tone_of(commit.get("ci", ""))
            row.addWidget(pill({"ok": "CI verde", "err": "CI rojo", "run": "CI corriendo"}.get(tone, "sin CI"),
                               tone if tone in {"ok", "err", "run"} else "none"))
            title = QPushButton(commit["title"])
            title.setProperty("variant", "ghost")
            title.setToolTip(commit["title"])
            title.clicked.connect(lambda _c=False, sha=commit["sha"]:
                                  self.row_opened.emit(("commit", self.repo, sha)))
            row.addWidget(title, 1)
            row.addWidget(plain(f"{commit['sha'][:7]} · {commit['author']} · {ago(commit['updated'])}",
                                "repoMetadata", wrap=False))
            self.activity_box.addLayout(row)
        release = data.get("latest_release") or {}
        if release:
            self.activity_box.addWidget(plain(
                f"Última versión: {release['title']} ({release['tag']}) · {ago(release['updated'])}"
                + (f" · {release['author']}" if release.get("author") else ""), "ghCardTitle"))
            if release.get("body"):
                notes = plain(release["body"][:600] + ("…" if len(release["body"]) > 600 else ""),
                              "repoDescription")
                self.activity_box.addWidget(notes)
        links = QHBoxLayout()
        for key, label in (("pulls", "Pull requests"), ("issues", "Issues"), ("commits", "Commits"),
                           ("releases", "Versiones")):
            links.addWidget(button(label, action=lambda _c=False, k=key: self.tab_requested.emit(k),
                                   variant="ghost"))
        links.addStretch(1)
        self.activity_box.addLayout(links)

    def show_readme(self, text: str) -> None:
        self.readme.setVisible(bool(text))
        self.readme_note.setText("" if text else "Este repositorio no tiene README.")
        if text:
            self.readme.set_markdown(resolve_readme(text, self.repo, self.data.get("branch", "main")))
