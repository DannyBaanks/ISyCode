"""GitHub inside the IDE: account, repositories, pull requests, issues and CI through gh.

The panel owns the queries and the confirmations; ``ui/gh_views.py`` paints the pages.
Reads run side by side and never hold the agent. Anything that writes, here or on GitHub,
goes through ``_job``: one at a time per folder/repository, in its own process, after a
dialog that says what will change. Another repository never waits on this one; a second
write on the same one queues and shows in the process monitor.
"""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path

from PySide6.QtCore import Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QKeySequence, QShortcut
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QInputDialog, QLabel, QMenu,
                               QMessageBox, QPlainTextEdit, QPushButton, QSplitter, QStackedWidget, QVBoxLayout, QWidget)

from core import commit_names, github_cache, github_local
from core.github_hub import GitHubHub, prompt_fix_ci, prompt_issue, prompt_review, tone_of
from core.git_map import GitMap
from core.github_changes import pattern_warning, preselected, suggest_ignore
from core.github_local import LocalCopy, LocalMap, copies_of, suggested_roots
from core.github_service import GitHubError
from core.processes import REGISTRY
from core.signature import signed
from ui import theme
from ui.gh_views import (CommitPage, Compose, Confirm, DiffPane, Home, IssuePage, MergeDialog, PullPage, ReleasePage, RepoPage, RepoRail, RunPage,
                         ScanDialog, Welcome, commit_row, issue_row, many, pull_row, run_row)
from ui.gh_widgets import Spinner, button, full_date, plain
from ui.icons import icon

LIVE_EVERY = 20_000     # ms between looks at a CI that is running, only while its page is on screen
RUN_EVERY = 6_000       # the page of one run: its steps move faster


class GitHubJob(QThread):
    ready = Signal(object)
    failed = Signal(str)
    progress = Signal(object)

    def __init__(self, operation, *, mutating=False, parent=None):
        super().__init__(parent)
        self.operation = operation
        self.mutating = mutating
        self.stopped = threading.Event()
        self._loop = self._task = None

    def cancel(self):
        if self.mutating:
            return  # Finish the Git transaction before destroying its worker.
        self.stopped.set()
        if self._loop is not None and self._task is not None:
            try:
                self._loop.call_soon_threadsafe(self._task.cancel)
            except RuntimeError:
                pass

    def run(self):
        loop = asyncio.new_event_loop()
        self._loop = loop
        try:
            if self.stopped.is_set():
                return
            self._task = loop.create_task(self.operation())
            result = loop.run_until_complete(self._task)
            if not self.stopped.is_set():
                self.ready.emit(result)
        except asyncio.CancelledError:
            pass
        except GitHubError as exc:
            if not self.stopped.is_set():
                self.failed.emit(str(exc))
        except Exception:
            if not self.stopped.is_set():
                self.failed.emit("No se pudo completar la operación de GitHub. Revisa la sesión, la carpeta y sus permisos.")
        finally:
            self._loop = self._task = None
            loop.close()


class GitHubPanel(QWidget):
    folder_open_requested = Signal(str)
    project_status_changed = Signal(object)
    project_state_changed = Signal(object)  # the open project, read offline
    prompt_requested = Signal(str, str)     # text for the composer, folder it is about
    processes_requested = Signal()          # open the process monitor

    def __init__(self, controller, *, busy_guard=None, parent=None):
        super().__init__(parent)
        self.controller = controller
        self.busy_guard = busy_guard or (lambda: False)
        self.model_selection = lambda: ("", "")     # (connection, model) of the conversation
        self.service = GitHubHub()
        self.map = LocalMap()
        self._workers: dict[str, GitHubJob] = {}   # one write per folder/repository, each its own process
        self._queue: dict[str, list] = {}          # writes waiting on their own repository only
        self._readers: dict[str, GitHubJob] = {}
        self._old_jobs: set = set()         # cancelled threads that have not ended yet
        self._account_verified = False
        self._login = ""
        self._repos: dict[str, dict] = {}
        self._cached_local = {}
        self._catalog_complete = False
        self._save_pending = False
        self._total = 0
        self._home: dict | None = None
        self._overviews: dict[str, dict] = {}
        self._loaded: dict[tuple[str, str], str] = {}   # (repo, tab) -> state shown there
        self._found = self.map.load()
        self._states: dict[str, object] = {}
        self._statuses: dict[str, tuple] = {}
        self._status = None
        self._selected_repo = self._selected_folder = ""
        self._scanning = ""
        self._diff_of: tuple | None = None
        self._auto_verify_prompted = False
        self.setMinimumWidth(520)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.front = QStackedWidget()
        outer.addWidget(self.front)
        self.welcome = Welcome(self._found["roots"] or suggested_roots())
        self.welcome.connect_requested.connect(self._connect)
        self.front.addWidget(self.welcome)
        self.front.addWidget(self._build_main())
        self._live = QTimer(self)
        self._live.timeout.connect(self._look_again)
        QShortcut(QKeySequence("F5"), self, self.refresh_current, context=Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._controls()

    def _build_main(self) -> QWidget:
        page = QWidget()
        box = QVBoxLayout(page)
        box.setContentsMargins(20, 14, 0, 0)
        box.setSpacing(10)
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 24, 0)
        head.setSpacing(10)
        title = QLabel("GitHub")
        title.setObjectName("pageTitle")
        head.addWidget(title)
        self.spinner = Spinner()
        head.addWidget(self.spinner)
        self.notice = plain("", "ghNotice")
        self.notice.setProperty("state", "idle")
        self.notice.hide()
        head.addWidget(self.notice, 1)
        self.cancel_button = button("Cancelar", action=self.cancel, variant="ghost")
        head.addWidget(self.cancel_button)
        self.processes_button = button("Ver procesos", "eye", self.processes_requested.emit, variant="ghost",
                                       tip="Monitor de procesos: qué corre, en qué repo y su log")
        head.addWidget(self.processes_button)
        self.retry_button = button("Reintentar", "refresh", self.refresh_current, variant="ghost")
        self.retry_button.setAccessibleName("Reintentar consulta de GitHub")
        self.retry_button.hide()
        head.addWidget(self.retry_button)
        head.addStretch(0)
        self.account = QPushButton("gh sin verificar")
        self.account.setObjectName("githubAccount")
        self.account.setIcon(icon("github"))
        self.account.setToolTip("Cuenta activa de gh")
        self.account.clicked.connect(self._account_menu)
        head.addWidget(self.account)
        box.addLayout(head)
        split = QSplitter(Qt.Orientation.Horizontal)
        split.setChildrenCollapsible(False)
        box.addWidget(split, 1)
        self.rail = RepoRail()
        self.rail.chosen.connect(self.open_repo)
        self.rail.home.connect(self.show_home)
        self.rail.refresh.connect(self.load_catalog)
        rail = QWidget()
        inner = QVBoxLayout(rail)
        inner.setContentsMargins(0, 0, 14, 14)
        inner.addWidget(self.rail)
        split.addWidget(rail)
        self.pages = QStackedWidget()
        split.addWidget(self.pages)
        split.setStretchFactor(1, 1)
        split.setSizes([340, 1200])
        self.home = Home()
        self.home.row_opened.connect(self.open_row)
        self.home.scan_requested.connect(self.ask_scan)
        self.home.fetch_requested.connect(self.fetch_news)
        self.repo_page = RepoPage()
        self.repo_page.row_opened.connect(self.open_row)
        self.repo_page.tab_needed.connect(self._load_tab)
        self.repo_page.state_chosen.connect(lambda key, _state: self._load_tab(key))
        self.repo_page.new_issue.connect(self.new_issue)
        self.repo_page.web.connect(self._open_web)
        self.repo_page.local.action.connect(self._local_action)
        self.repo_page.map.action.connect(self._map_action)
        self.repo_page.map.lost_needed.connect(self._load_lost)
        self.repo_page.local.copy_chosen.connect(self._choose_copy)
        self.pull_page = PullPage()
        self.pull_page.action.connect(self._pull_action)
        self.pull_page.check_opened.connect(lambda run, job: self.open_run(self.pull_page.data["repo"], run, job))
        self.pull_page.diff_needed.connect(self._load_pull_diff)
        self.issue_page = IssuePage()
        self.issue_page.action.connect(self._issue_action)
        self.run_page = RunPage()
        self.run_page.action.connect(self._run_action)
        self.run_page.jobs.opened.connect(self._choose_job)
        self._job_id = None
        self._job_texts = None
        self._job_note = ""
        self._log_target = None
        self._timed = None
        self._misses = 0
        self._mapped = self._map_shown = None    # (repo, folder) of the map: still valid, and on screen
        self._commit_dialog = None
        self.commit_page = CommitPage()
        self.commit_page.action.connect(lambda key: key == "web" and self._open_web(self.commit_page.data["url"]))
        self.release_page = ReleasePage()
        self.release_page.action.connect(
            lambda key: key == "web" and self._open_web(f"https://github.com/{self._selected_repo}/releases"))
        for view in (self.home, self.repo_page, self.pull_page, self.issue_page, self.run_page, self.commit_page, self.release_page):
            self.pages.addWidget(view)
            if hasattr(view, "back"):
                view.back.connect(self._back)
        return page

    # --- jobs --------------------------------------------------------------------------------------
    def _set_notice(self, text: str, state: str = "idle") -> None:
        self.notice.setText(text)
        self.notice.setVisible(bool(text))
        self.notice.setProperty("state", state)
        theme.repolish(self.notice)
        if state == "success":
            QTimer.singleShot(9000, self, lambda: self._set_notice("") if self.notice.text() == text else None)

    def _controls(self) -> None:
        writing = self._writing()               # the selected folder/repository only
        self.cancel_button.setVisible(bool(self._readers) and not writing and bool(self._scanning))
        self.processes_button.setVisible(bool(self._workers) or bool(self._queue))
        self.repo_page.local.set_enabled(not writing)
        self.repo_page.map.set_busy(writing)
        for page in (self.pull_page, self.issue_page, self.run_page):
            page.set_busy(writing)
        self.rail.refresh_button.setEnabled("repos" not in self._readers)
        if self._readers or self._workers:
            self.spinner.start()
        else:
            self.spinner.stop()

    def _key(self, folder: str = "", repo: str = "") -> str:
        folder = folder or self._selected_folder
        if folder:
            return str(Path(folder).resolve())
        return "repo:" + (repo or self._selected_repo or "github")

    @property
    def _worker(self):
        """Any write in progress, for callers that only ask whether Git is busy at all."""
        return next((job for job in self._workers.values() if job.isRunning()), None)

    def _writing(self, folder: str = "", repo: str = "") -> bool:
        job = self._workers.get(self._key(folder, repo))
        return job is not None and job.isRunning()

    def _guarded(self, folder: str | None = None) -> bool:
        """The agent guard blocks only the folder that agent is working in.

        Agents run in isolated processes for their own workspace; a commit or
        pull in another repo touches different files and does not wait on them.
        """
        target = folder if folder is not None else self._selected_folder
        try:
            return bool(self.busy_guard(target))
        except TypeError:
            return bool(self.busy_guard())

    def running_jobs(self) -> list:
        """Every thread of the panel, so that the window can wait for them when it closes."""
        queued = [entry[0] for entries in self._queue.values() for entry in entries]
        return [job for job in (*self._workers.values(), *queued, *self._readers.values(), *self._old_jobs)
                if job is not None]

    def _read(self, slot: str, operation, ready, failed=None, progress=None) -> GitHubJob:
        """One query per slot. A newer one replaces the older, whose answer is dropped."""
        old = self._readers.pop(slot, None)
        if old is not None:
            self._old_jobs.add(old)
            old.cancel()
        job = GitHubJob(operation, parent=self)
        if progress is not None:
            job.operation = lambda: operation(job)  # it reports through the job it runs in
        self._readers[slot] = job

        def current(call):
            return lambda value: call(value) if self._readers.get(slot) is job else None

        job.ready.connect(current(ready))
        job.failed.connect(current(failed or self._failed))
        if progress is not None:
            job.progress.connect(current(progress))
        job.finished.connect(lambda: self._read_finished(slot, job))
        job.start()
        self._controls()
        return job

    def _read_finished(self, slot: str, job: GitHubJob) -> None:
        if self._readers.get(slot) is job:
            del self._readers[slot]
        self._old_jobs.discard(job)
        job.deleteLater()
        self._controls()
        if self._save_pending and self._catalog_complete and not any(
                name in {"repos", "health", "scan", "cache"} or name.startswith("states:") for name in self._readers):
            self._save_summary()

    def _save_summary(self):
        login = self._login
        rows = [{k: repo[k] for k in github_cache.FIELDS} for repo in self._repos.values()]
        local = {k: self._cached_local[k] for repo in self._repos.values()
                 if repo.get("folder") and (k := github_cache.key(repo["folder"])) in self._cached_local}
        home = self._home if self._home and self._home.get("login") == login and not self._home.get("partial") else None
        self._save_pending = False

        async def save():
            return github_cache.save(login, rows, local, home)

        def saved(ok):
            if not ok:
                self._set_notice("No se pudo guardar el resumen de GitHub en esta PC.", "error")

        self._read("cache", save, saved)

    def _job(self, operation, ready, *, mutating=False, failed=None, notice="", folder="", repo="", label=""):
        """Local Git and every write, one process per call.

        Writes on the same folder/repository serialize (the index lock is real)
        and queue in the monitor; another repository runs side by side.
        """
        key = self._key(folder, repo)
        if self._guarded(folder or None):
            self._set_notice("Detén el turno del agente antes de cambiar esta carpeta desde GitHub.", "error")
            return False
        worker = GitHubJob(operation, mutating=mutating, parent=self)
        where = folder or self._selected_folder or repo or self._selected_repo
        record = REGISTRY.begin("Git" if folder or self._selected_folder else "gh",
                                label or notice.rstrip("…") or "Operación de Git",
                                repo=where, kind="operation", mutating=mutating,
                                state="queued" if key in self._workers else "running",
                                cancel=lambda w=worker, k=key: self._cancel_job(k, w))
        worker.record = record
        worker.ready.connect(ready)
        worker.failed.connect(lambda text, w=worker: (REGISTRY.finish(w.record, "error"),
                                                       (failed or self._write_failed)(text)))
        worker.finished.connect(lambda w=worker, k=key: self._finished(k, w))
        if key in self._workers:
            self._queue.setdefault(key, []).append((worker, notice))
            running = self._workers[key].record
            self._set_notice(f"«{running.label}» sigue en {Path(where).name or where}; "
                             f"«{record.label}» quedó en cola. Míralo en Procesos.", "loading")
            self._controls()
            return True
        self._start_job(key, worker, notice)
        return True

    def _start_job(self, key, worker, notice=""):
        self._workers[key] = worker
        REGISTRY.update(worker.record, state="running")
        self._busy_notice = notice or ("Actualizando carpeta; espera a que Git termine…" if worker.mutating else "Consultando…")
        self._set_notice(self._busy_notice, "loading")
        self.retry_button.hide()
        worker.start()
        self._controls()

    def _cancel_job(self, key, worker) -> None:
        queued = self._queue.get(key, [])
        if any(entry[0] is worker for entry in queued):
            self._queue[key] = [entry for entry in queued if entry[0] is not worker]
            REGISTRY.finish(worker.record, "cancelled")
            worker.deleteLater()
            self._controls()
        else:
            worker.cancel()     # a mutating job finishes its transaction; see GitHubJob.cancel

    def _finished(self, key, worker):
        if self._workers.get(key) is worker:
            del self._workers[key]
            REGISTRY.finish(worker.record, "done")
            if self.notice.text() == getattr(self, "_busy_notice", None):
                self._set_notice("")
            waiting = self._queue.pop(key, [])
            if waiting:
                nxt, notice = waiting[0]
                if len(waiting) > 1:
                    self._queue[key] = waiting[1:]
                self._start_job(key, nxt, notice)
            self._controls()
        worker.deleteLater()

    def _write_failed(self, text: str) -> None:
        self._set_notice(text, "error")

    def _failed(self, text):
        """A query of the account failed: nothing of what was known counts as checked any more."""
        self._set_notice(text, "error")
        self.retry_button.show()
        self._forget_status()

    def _forget_status(self) -> None:
        self._status = None
        if self._selected_folder:
            self._statuses.pop(self._selected_folder, None)
            if Path(self._selected_folder).resolve() == self.controller.working_dir.resolve():
                self.project_status_changed.emit(None)

    def cancel(self):
        for slot, job in list(self._readers.items()):
            self._readers.pop(slot)
            self._old_jobs.add(job)
            job.cancel()
        if self._scanning:
            self._scanning = ""
            self._show_folders()
        self._set_notice("Consulta cancelada.")
        self._controls()

    # --- connection -----------------------------------------------------------------------------------
    def maybe_auto_verify(self):
        """The first visit explains the view; after that it connects by itself if the user said so."""
        if self._account_verified or self._readers or self._auto_verify_prompted:
            return
        self._auto_verify_prompted = True
        from core.ui_preferences import UiPreferences
        try:
            allowed = UiPreferences().load().get("github_auto_verify")
        except (OSError, ValueError):
            allowed = None
        if allowed is True:
            self.load_catalog()

    def _connect(self, remember: bool, folders: list) -> None:
        from core.ui_preferences import UiPreferences
        try:
            UiPreferences().save(github_auto_verify=True if remember else None)
        except (OSError, ValueError):
            pass
        self._roots_to_scan = folders
        self.load_catalog()

    def load_catalog(self):
        """Verify the account first; the repositories, their CI and the folders arrive after it."""
        self.retry_button.hide()
        self.welcome.set_busy(True)
        self._set_notice("")

        def failed(text):
            self.welcome.set_busy(False, text)
            self._account_verified = False
            self.account.setText("gh sin verificar")
            self.account.setProperty("verified", False)
            theme.repolish(self.account)
            self._failed(text)

        async def query(job):
            if not self._repos:  # the last view of the active account, before the network answers
                login = await self.service.remembered_login()
                if login:
                    job.progress.emit((login, github_cache.load(login), False))
            return await self.service.home(lambda login: job.progress.emit((login, github_cache.load(login), True)))

        self._read("home", query, self._home_ready, failed, self._restore_summary)

    def _restore_summary(self, result):
        """Paint the last view. Until gh proves who it is, nothing of it can be opened."""
        login, data, verified = result
        if self._login and self._login != login:
            self._forget_account()
        if data and not self._repos:
            self._paint_summary(login, data)
        if verified and self._repos:
            self._account_verified = True

    def _paint_summary(self, login: str, data: dict) -> None:
        self._login = self.rail.login = login
        self.account.setText(login)
        self.front.setCurrentIndex(1)
        self._cached_local = data["local"]
        for repo in data["repos"]:
            self._place(repo)
            folder = repo["folder"]
            item = self._cached_local.get(github_cache.key(folder)) if folder else None
            if item:
                repo["state"] = self._states[folder] = github_local.LocalState(folder=folder, **item["state"])
            self._repos[repo["name"]] = repo
            self.rail.show_repo(repo)
        self._total = len(self._repos)
        self.rail.count(self._total)
        if data["home"]:
            try:
                self.home.show_account(data["home"], play=False)
                self._home = data["home"]
            except (KeyError, TypeError, ValueError, AttributeError, IndexError):
                pass  # saved by another version: the answer of GitHub fills it
        self._show_folders()
        self.home.show_red([r for r in self._repos.values() if tone_of(r["ci"]) == "err" and not r["archived"]])
        self._set_notice("Es lo último que viste. Buscando cambios…", "loading")

    def _home_ready(self, report: dict) -> None:
        first = self._home is None or self._login != report["login"]
        if self._login and self._login != report["login"]:
            self._forget_account()
        self._account_verified = True
        self._login = self.rail.login = report["login"]
        self._home = report
        self.account.setText(report["login"])
        self.account.setProperty("verified", True)
        theme.repolish(self.account)
        self.welcome.set_busy(False)
        self.front.setCurrentIndex(1)
        self.home.show_account(report, play=first)
        if report["partial"]:
            self._set_notice("GitHub no respondió una parte de tu bandeja. Actualiza en un momento.", "error")
        if self.pages.currentWidget() is self.home:
            self.rail.mark("")
        folders = getattr(self, "_roots_to_scan", None)
        self._roots_to_scan = None
        if folders:
            self.scan(folders)
        self._load_repositories()

    def _forget_account(self) -> None:
        """Another account sees other things: none of the old ones may stay on screen."""
        for slot in list(self._readers):
            if slot not in {"home", "cache"}:
                job = self._readers.pop(slot)
                self._old_jobs.add(job)
                job.cancel()
        self._login, self._home = "", None
        self._account_verified = self._catalog_complete = self._save_pending = False
        self._cached_local = {}
        self._states.clear()
        self._statuses.clear()
        self._status = None
        self._runs = []
        self._log_target = self._job_id = self._job_texts = None
        self._job_note = ""
        self.run_page.start("", 0)
        self._repos.clear()
        self._overviews.clear()
        self._loaded.clear()
        self.rail.clear()
        self._selected_repo = self._selected_folder = ""
        self.pages.setCurrentWidget(self.home)

    def _load_repositories(self) -> None:
        login = self._login
        previous = {name: {k: repo[k] for k in github_cache.FIELDS} for name, repo in self._repos.items()}
        self._catalog_complete = False

        async def query(job):
            return await self.service.repositories(lambda rows, total: job.progress.emit((rows, total)),
                                                   login=login, previous=previous)

        def page(value):
            rows, self._total = value
            for repo in rows:
                self._put_repo(repo)
            self.rail.count(self._total)

        def ready(repos):
            for gone in set(self._repos) - {repo["name"] for repo in repos}:
                self._repos.pop(gone)
                item = self.rail.items.pop(gone, None)
                self.rail.repos.pop(gone, None)
                if item is not None:
                    self.rail.list.takeItem(self.rail.list.row(item))
            self._total = len(repos)
            self.rail.count(self._total)
            self._catalog_complete = self._save_pending = True
            if self.notice.text().startswith("Es lo último que viste"):
                self._set_notice("")
            if not self._scanning:
                self._read_states(list(self._repos), incremental=True)
            self._load_health()

        self._read("repos", query, ready, self._catalog_failed, page)

    def _catalog_failed(self, text: str) -> None:
        self._set_notice(text, "error")
        self.retry_button.show()

    def _put_repo(self, repo: dict) -> None:
        known = self._repos.get(repo["name"], {})
        repo["ci"] = known.get("ci", "")
        self._place(repo)
        if known != repo:
            self._repos[repo["name"]] = repo
            self.rail.show_repo(repo)

    def _load_health(self) -> None:
        async def query(job):
            return await self.service.health(job.progress.emit)

        def page(states):
            for name, state in states.items():
                if name in self._repos and self._repos[name]["ci"] != state:
                    self._repos[name]["ci"] = state
                    self.rail.show_repo(self._repos[name])
            self.home.show_red([repo for repo in self._repos.values() if tone_of(repo["ci"]) == "err" and not repo["archived"]])

        # Without it there are no lights in the list, and the rest works the same.
        self._read("health", query, lambda _states: None, lambda _text: None, page)

    def refresh_current(self) -> None:
        self.retry_button.hide()
        self._set_notice("")
        page = self.pages.currentWidget()
        if not self._account_verified or page is self.home:
            self.load_catalog()
        elif page is self.repo_page:
            self._loaded = {key: value for key, value in self._loaded.items() if key[0] != self._selected_repo}
            self.open_repo(self._selected_repo, keep_tab=True)
        elif page is self.pull_page:
            self._load_pull()
        elif page is self.issue_page:
            self._load_issue()
        elif page is self.run_page:
            self._load_run()

    def _account_menu(self) -> None:
        def ready(accounts):
            menu = QMenu(self)
            for account in accounts:
                action = menu.addAction(account["login"] + ("  (activa)" if account["active"] else ""))
                action.setEnabled(not account["active"])
                action.triggered.connect(lambda _checked=False, login=account["login"]: self._switch_account(login))
            menu.addSeparator()
            menu.addAction("Carpetas donde busco…", self.ask_scan)
            menu.addAction("Abrir mi perfil en GitHub", lambda: self._open_web("https://github.com/" + self._login))
            menu.popup(self.account.mapToGlobal(self.account.rect().bottomLeft()))
            self._menu = menu
        self._read("accounts", self.service.accounts, ready, self._write_failed)

    def _switch_account(self, login: str) -> None:
        dialog = Confirm("Cambiar a " + login, ["gh va a usar esta cuenta en toda tu PC, también en la terminal y para tus otros agentes."],
                         "Cambiar de cuenta", parent=self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._job(lambda: self.service.switch_account(login, operator_approved=True), lambda _r: self.load_catalog(),
                      mutating=True, notice="Cambiando de cuenta…")

    # --- folders of this computer ---------------------------------------------------------------------------
    def _copies(self, repo: str) -> list[LocalCopy]:
        """Folders linked by hand first, then the ones found in the allowed folders."""
        try:
            linked = [LocalCopy(link["folder"], (("origin", link["repo"]),)) for link in self.service.links.list()
                      if link["repo"].casefold() == repo.casefold() and Path(link["folder"]).is_dir()]
        except (ValueError, OSError):
            linked = []
        known = {copy.folder for copy in linked}
        return linked + [copy for copy in copies_of(repo, self._found["copies"])
                         if copy.folder not in known and Path(copy.folder).is_dir()]

    def _place(self, repo: dict) -> None:
        copies = self._copies(repo["name"])
        # The project that is open is the copy the user is thinking about.
        active = str(self.controller.working_dir.resolve())
        folder = next((copy.folder for copy in copies if copy.folder == active), copies[0].folder if copies else "")
        repo["folder"] = folder
        repo["state"] = self._states.get(folder)

    def _missing_links(self) -> list[dict]:
        try:
            return [link for link in self.service.links.list() if not Path(link["folder"]).is_dir()]
        except (ValueError, OSError):
            return []

    def ask_scan(self) -> None:
        dialog = ScanDialog(self._found["roots"] or suggested_roots(), self)
        dialog.forget.setVisible(bool(self._found["roots"]))
        dialog.forget.clicked.connect(lambda: (self._forget_folders(), dialog.reject()))
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.picker.folders():
            self.scan(dialog.picker.folders())

    def _forget_folders(self) -> None:
        self.map.forget()
        self._cached_local.clear()
        self._save_pending = True
        self._found = self.map.load()
        self._replace_all()
        self._set_notice("Quité el permiso. Las carpetas que vinculaste a mano siguen ahí.", "success")

    def scan(self, folders: list[str]) -> None:
        async def query(job):
            return await github_local.discover(folders, stopped=job.stopped.is_set,
                                               progress=lambda seen, found: job.progress.emit((seen, found)))

        def progress(value):
            self._scanning = f"Buscando… {value[0]} carpetas revisadas, {many(value[1], 'copia', 'copias')} de Git"
            self._show_folders()

        def ready(result):
            copies, complete = result
            self._scanning = ""
            self._found = self.map.save(folders, copies)
            repaired = self._repair_links()
            self._replace_all()
            names = {copy.repo.casefold() for copy in copies}
            self._set_notice(f"Encontré {many(len(names), 'repositorio', 'repositorios')} de GitHub en {many(len(copies), 'carpeta', 'carpetas')}."
                             + (f" Reparé {many(repaired, 'vínculo roto', 'vínculos rotos')}." if repaired else "")
                             + ("" if complete else " Hay demasiadas carpetas y no alcancé a verlas todas: elige unas más concretas."), "success")

        def failed(text):
            self._scanning = ""
            self._show_folders()
            self._write_failed(text)

        self._scanning = "Buscando…"
        self._show_folders()
        self._read("scan", query, ready, failed, progress)

    def _repair_links(self) -> int:
        """A linked folder that moved gets its new place. One without a replacement stays as it is."""
        repaired = 0
        for link in self._missing_links():
            copies = copies_of(link["repo"], self._found["copies"])
            if copies:
                self.service.links.unlink(link["folder"])
                self.service.links.add(link["repo"], copies[0].folder)
                repaired += 1
        return repaired

    def _replace_all(self) -> None:
        for repo in self._repos.values():
            self._place(repo)
            self.rail.show_repo(repo)
        self.rail.count(self._total)
        self._read_states(list(self._repos))
        if self._selected_repo:
            self._selected_folder = self._repos.get(self._selected_repo, {}).get("folder", "")
            self._show_local()
        self._show_folders()

    def _read_states(self, names: list[str], *, incremental=False) -> None:
        folders = [self._repos[name]["folder"] for name in names if self._repos.get(name, {}).get("folder")]
        if not folders:
            self._show_folders()
            if self._catalog_complete and self._save_pending and "cache" not in self._readers:
                self._save_summary()
            return

        def ready(result):
            states, changes = result
            self._cached_local.update(changes)
            self._save_pending = True
            self._states.update(states)
            for name in names:
                repo = self._repos.get(name)
                if repo is not None and repo["folder"] in states and repo.get("state") != states[repo["folder"]]:
                    repo["state"] = states[repo["folder"]]
                    self.rail.show_repo(repo)
            self._show_folders()
            if self._selected_folder in states:
                self._show_local()

        mains = self._mains(names)
        force = {str(self.controller.working_dir.resolve()), self._selected_folder} if incremental else set(folders)
        previous = self._cached_local.copy()
        self._read("states:catalog", lambda: github_cache.changed_states(mains, previous, force), ready, self._catalog_failed)

    def _mains(self, names) -> dict[str, tuple[str, str]]:
        """Folder -> main branch and commit that GitHub reported in the catalog."""
        return {repo["folder"]: (repo["branch"], repo["sha"]) for repo in (self._repos.get(name) for name in names)
                if repo is not None and repo.get("folder")}

    def fetch_news(self) -> None:
        """Bring the main branch of every folder that is behind GitHub, without touching files or local branches."""
        waiting = [repo for repo in self._repos.values() if repo.get("state") is not None and repo["state"].news]
        if not waiting:
            return
        limit = asyncio.Semaphore(3)

        async def bring():
            async def one(repo):
                async with limit:
                    try:
                        await self._sync(repo["folder"]).fetch_branch(repo["name"], repo["branch"])
                        return True
                    except GitHubError:
                        return False
            return await asyncio.gather(*(one(repo) for repo in waiting))

        def ready(results):
            missed = results.count(False)
            self._read_states([repo["name"] for repo in waiting])
            self._set_notice(f"Consulté {many(len(results), 'carpeta', 'carpetas')}. Tus archivos siguen igual."
                             + (f" {many(missed, 'no respondió', 'no respondieron')}: ábrela para ver por qué." if missed else ""), "error" if missed else "success")
        self._job(bring, ready, notice=f"Trayendo novedades de {many(len(waiting), 'carpeta', 'carpetas')}…")

    def _show_folders(self) -> None:
        pending = [repo for repo in self._repos.values() if repo.get("state") is not None
                   and (repo["state"].ahead or repo["state"].pending or repo["state"].conflicts or repo["state"].news)]
        pending.sort(key=lambda repo: (-repo["state"].conflicts, -(repo["state"].ahead or 0), -repo["state"].pending))
        self.home.show_folders(pending, allowed=bool(self._found["roots"]), scanning=self._scanning, missing=len(self._missing_links()))

    # --- navigation --------------------------------------------------------------------------------------------
    def show_home(self) -> None:
        self.pages.setCurrentWidget(self.home)
        self.rail.mark("")
        self._watch()

    def _back(self) -> None:
        self.pages.setCurrentWidget(self.repo_page)
        if self.repo_page.repo != self._selected_repo or (self._selected_repo, "overview") not in self._loaded:
            self.open_repo(self._selected_repo)
        self._watch()

    def open_row(self, target) -> None:
        if not isinstance(target, tuple):
            return
        kind, repo, value = target
        if kind == "pull":
            self.open_pull(repo, value)
        elif kind == "issue":
            self.open_issue(repo, value)
        elif kind == "run":
            self.open_run(repo, value)
        elif kind == "commit":
            self.open_commit(repo, value)
        elif kind == "release":
            self._select_repo(repo)
            self.release_page.start(repo, value)
            self.pages.setCurrentWidget(self.release_page)
        elif kind == "ci":
            self.open_repo(repo)
            self.repo_page.show_tab("runs")
        else:
            self.open_repo(repo)

    def _select_repo(self, repo: str) -> None:
        if repo != self._selected_repo:
            self._selected_repo = repo
            self._selected_folder = self._repos.get(repo, {}).get("folder", "") if repo in self._repos else next(
                (copy.folder for copy in self._copies(repo)), "")
            self._status = self._statuses.get(self._selected_folder, (None,))[0]
        self.rail.mark(repo)

    def open_repo(self, repo: str, *, keep_tab=False) -> None:
        if not repo or not self._account_verified:
            return
        changed = self.repo_page.repo != repo
        self._select_repo(repo)
        self.pages.setCurrentWidget(self.repo_page)
        if changed or keep_tab or (repo, "overview") not in self._loaded:
            self.repo_page.start(self._repos.get(repo) or {"name": repo})
            self._loaded = {key: value for key, value in self._loaded.items() if key[0] != repo}
            if not keep_tab:
                self.repo_page.show_tab("home")
            if repo not in self._overviews:
                cached = github_cache.load_overview(repo)
                if cached:
                    self._overviews[repo] = cached
            if repo in self._overviews:  # what was seen last, while GitHub answers
                self._show_overview(repo, self._overviews[repo], cached=True)
            self._load_overview()
            if self.repo_page.tab() not in {"pulls", "issues"}:
                self._load_tab(self.repo_page.tab())
        self._show_local()
        self._refresh_state()
        self._watch()

    def _load_overview(self) -> None:
        repo = self._selected_repo

        def ready(data):
            self._overviews[repo] = data
            github_cache.save_overview(repo, data)
            self._loaded[(repo, "overview")] = "OPEN"
            known = self._repos.get(repo)
            if known is not None:
                known.update(ci=data["ci"], pulls=data["pull_total"], issues=data["issue_total"])
                self.rail.show_repo(known)
            if self.repo_page.repo != repo:
                return
            self._show_overview(repo, data)
            self._show_local()
            self._watch()

        def failed(text):
            if repo in self._overviews and self.repo_page.repo == repo:
                # Honest stale data beats an invented blank: say how old and why.
                self._show_overview(repo, self._overviews[repo], cached=True,
                                    stale="GitHub no respondió ahora: " + text)
                return
            for key in ("pulls", "issues"):
                self.repo_page.fail(key, text)
            self._catalog_failed(text)

        self._read("repo", lambda: self.service.overview(repo), ready, failed)

    def _show_overview(self, repo: str, data: dict, *, cached: bool = False, stale: str = "") -> None:
        self.repo_page.show_overview(data, cached=cached, stale=stale)
        if self.repo_page.filters["pulls"].currentData() == "OPEN":
            self.repo_page.show_rows("pulls", [pull_row(pull) for pull in data["pulls"]], "No hay PRs abiertos.")
            self._loaded[(repo, "pulls")] = "OPEN"
        if self.repo_page.filters["issues"].currentData() == "OPEN":
            self.repo_page.show_rows("issues", [issue_row(issue) for issue in data["issues"]], "No hay issues abiertos.")
            self._loaded[(repo, "issues")] = "OPEN"

    def _load_tab(self, key: str) -> None:
        repo = self._selected_repo
        if not repo or self.repo_page.repo != repo:
            return
        if key == "map":
            self._load_map()
            return
        if key == "home":
            if (repo, "readme") not in self._loaded:
                self._read("tab:readme", lambda: self.service.readme(repo),
                           lambda text: (self._loaded.__setitem__((repo, "readme"), ""),
                                         self.repo_page.show_readme(text)),
                           lambda text: self.repo_page.home.show_readme(""))
            return
        choice = self.repo_page.filters.get(key)
        state = choice.currentData() if choice else ""
        if self._loaded.get((repo, key)) == state:
            self._watch()
            return
        if key in {"pulls", "issues"} and state == "OPEN" and (repo, "overview") not in self._loaded:
            return  # it is already on its way with the rest of the repository
        self.repo_page.wait(key)
        empty = {"pulls": "Sin PRs con ese filtro.", "issues": "Sin issues con ese filtro.", "commits": "Esta rama no tiene commits.",
                 "runs": "Este repositorio no tiene ejecuciones de Actions.", "releases": "Este repositorio no tiene versiones publicadas."}
        query, show = {
            "pulls": (lambda: self.service.pulls(repo, state), lambda rows: [pull_row(row) for row in rows]),
            "issues": (lambda: self.service.issues(repo, state), lambda rows: [issue_row(row) for row in rows]),
            "runs": (lambda: self.service.runs(repo), lambda rows: [run_row(repo, row) for row in rows]),
            "commits": (lambda: self.service.commits(repo), self._commit_rows),
            "releases": (lambda: self.service.releases(repo), self._release_rows),
            "readme": (lambda: self.service.readme(repo), None)}[key]

        def ready(result):
            if self.repo_page.repo != repo:
                return
            self._loaded[(repo, key)] = state
            if key == "readme":
                self.repo_page.show_readme(result)
            else:
                self.repo_page.show_rows(key, show(result), empty[key])
            if key == "runs":
                self._runs = result
            self._watch()

        self._read("tab:" + key, query, ready, lambda text: self.repo_page.fail(key, text))

    def _commit_rows(self, commits: list) -> list:
        self._commits = {commit["sha"]: commit for commit in commits}
        return [commit_row(self._selected_repo, commit) for commit in commits]

    def _release_rows(self, releases: list) -> list:
        return [(("release", self._selected_repo, release), {
            "symbol": "tag", "title": release["title"], "sub": f"{release['tag']} · {release['author']}", "right": full_date(release["updated"]),
            "pills": [("Última", "ok")] if release["latest"] else [("Borrador", "none")] if release["draft"] else [("Prueba", "warn")] if release["prerelease"] else []})
            for release in releases]

    # --- CI that is still running ------------------------------------------------------------------------------------
    def _is_live(self) -> bool:
        page = self.pages.currentWidget()
        if page is self.pull_page:
            return tone_of(self.pull_page.data.get("ci", "")) == "run"
        if page is self.run_page:
            return bool(self.run_page.data) and not self.run_page.data.get("done", True)
        if page is self.repo_page and self.repo_page.tab() == "runs":
            return any(not run["done"] for run in getattr(self, "_runs", []))
        if page is self.repo_page and self.repo_page.tab() == "pulls":
            return any(tone_of(pull["ci"]) == "run" for pull in self._overviews.get(self._selected_repo, {}).get("pulls", []))
        return False

    def _watch(self) -> None:
        """Look again only at what is running and only while it can be seen."""
        if self.isVisible() and self._is_live():
            every = RUN_EVERY if self.pages.currentWidget() is self.run_page else LIVE_EVERY
            if not self._live.isActive() or self._live.interval() != every:
                self._live.start(every)
        else:
            self._live.stop()

    def _look_again(self) -> None:
        if not self.isVisible() or self.window().isMinimized() or not self._is_live():
            self._watch()
            return
        page = self.pages.currentWidget()
        if page is self.pull_page and "pull" not in self._readers:
            self._load_pull()
        elif page is self.run_page and "run" not in self._readers:
            self._load_run()
        elif page is self.repo_page and self.repo_page.tab() == "pulls" and "repo" not in self._readers:
            self._load_overview()
        elif page is self.repo_page and self.repo_page.tab() == "runs" and "tab:runs" not in self._readers:
            repo = self._selected_repo

            def ready(runs):
                if self.repo_page.repo == repo:
                    self._runs = runs
                    self.repo_page.show_rows("runs", [run_row(repo, run) for run in runs], "")
                self._watch()
            self._read("tab:runs", lambda: self.service.runs(repo), ready, lambda _text: None)

    def showEvent(self, event) -> None:  # noqa: N802 (Qt API)
        super().showEvent(event)
        self._watch()
        if self._account_verified:
            self.folder_touched(self.controller.working_dir)
            if self._selected_folder and Path(self._selected_folder).resolve() != self.controller.working_dir.resolve():
                self._refresh_state()

    def hideEvent(self, event) -> None:  # noqa: N802 (Qt API)
        super().hideEvent(event)
        self._live.stop()

    # --- the local copy of the chosen repository ------------------------------------------------------------------------
    def _show_local(self) -> None:
        folder = self._selected_folder
        self.repo_page.local.show_copy(folder, self._copies(self._selected_repo), self._states.get(folder), self._status,
                                       self._overviews.get(self._selected_repo), looked=bool(self._found["roots"]),
                                       active=bool(folder) and folder == str(self.controller.working_dir.resolve()))

    def _refresh_state(self) -> None:
        folder, repo = self._selected_folder, self._selected_repo
        if not folder:
            return

        def ready(states):
            self._states.update(states)
            known = self._repos.get(repo)
            if known is not None and known.get("folder") == folder:
                known["state"] = states.get(folder)
                self.rail.show_repo(known)
                self._show_folders()
            if self._selected_folder == folder:
                self._show_local()
            self._tell_project(folder)
        mains = {folder: self._mains([repo]).get(self._repos.get(repo, {}).get("folder", ""))}
        self._read("state", lambda: github_local.local_states([folder], mains), ready, lambda _text: None)

    def _tell_project(self, folder: str) -> None:
        if folder in self._states and Path(folder).resolve() == self.controller.working_dir.resolve():
            self.project_state_changed.emit(self._states[folder])

    def folder_touched(self, folder, *, remote=False) -> None:
        """A command ran in ``folder`` outside this view, for example a commit or a push of the agent.

        ``remote`` says that it talked to GitHub: then the remote references are updated too, so that a
        push or a merge shows here without having to do it from this view.
        """
        folder = str(Path(folder).resolve())
        self._statuses.pop(folder, None)  # its counts were from before the command
        if folder == self._selected_folder:
            self._status = None
        self._map_changed(folder)
        names = [name for name, repo in self._repos.items() if repo.get("folder") == folder]
        if folder == self._selected_folder and self._selected_repo and self._selected_repo not in names:
            names.append(self._selected_repo)
        mains = {folder: self._mains(names).get(folder)}
        online = remote and self._account_verified and bool(names)

        async def look():
            states = await github_local.local_states([folder], mains)
            if online and folder in states:
                repo, sync = names[0], self._sync(folder)
                main = self._repos.get(repo, {}).get("branch", "")
                for branch in dict.fromkeys((main, states[folder].branch)):
                    if branch:
                        try:
                            await sync.fetch_branch(repo, branch)
                        except GitHubError:
                            continue  # a branch that is not on GitHub, or no network: the folder still counts
                states = await github_local.local_states([folder], mains)
            return states

        def ready(states):
            self._states.update(states)
            for name in names:
                known = self._repos.get(name)
                if known is not None and known.get("folder") == folder and folder in states:
                    known["state"] = states[folder]
                    self.rail.show_repo(known)
            self._show_folders()
            if self._selected_folder == folder:
                self._show_local()
            self._tell_project(folder)
            if online:
                for name in names:
                    self._loaded.pop((name, "overview"), None)
                if self._selected_repo in names and self.pages.currentWidget() is self.repo_page:
                    self._load_overview()

        # Two slots: a local command that comes right after a push must not cancel its look at GitHub.
        self._read("touched:remote" if online else "touched", look, ready, lambda _text: None)
        others = [name for name, repo in self._repos.items()
                  if repo.get("state") is not None and repo["state"].ahead and name not in names]
        if remote and others:  # Bash can also push another folder
            self._read_states(others)

    def _choose_copy(self, folder: str) -> None:
        self._selected_folder = folder
        self._status = self._statuses.get(folder, (None,))[0]
        self._show_local()
        self._refresh_state()
        self._map_changed()

    def _sync(self, folder: str = "") -> GitMap:
        folder = folder or self._selected_folder
        syncs = self.__dict__.setdefault("_syncs", {})
        return syncs.setdefault(folder, GitMap(folder))

    def _local_action(self, key: str) -> None:
        {"commit": self.create_commit, "space": lambda: self.new_work("space"), "edit": self.edit_changes, "open": self.open_folder, "clone": self.clone, "link": self.link_folder, "check": self.refresh_remote,
         "pull": self.preview_pull, "push": self.push_branch, "diff": self.show_differences, "create": self.create_pull,
         "current": lambda: self.open_pull(self._selected_repo, int(self.repo_page.local.buttons["current"].property("number") or 0))}[key]()

    def link_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Carpeta de " + self._selected_repo, str(self.controller.working_dir))
        if not folder:
            return
        repo = self._selected_repo

        def ready(status):
            self._remember_status(status)
            self._selected_folder = status.folder
            if repo in self._repos:
                self._place(self._repos[repo])
            self._show_local()
            self._refresh_state()
            self._set_notice("Carpeta vinculada: su remoto es " + repo + ".", "success")
        self._job(lambda: self._sync(folder).link(repo), ready)

    def refresh_remote(self):
        repo, sync = self._selected_repo, self._sync()

        async def refresh():
            status = await sync.inspect(refresh=True, expected_repo=repo)
            return status, await sync.incoming(status)

        def ready(result):
            self._show_status(*result)
            self._set_notice("Comprobado con GitHub: " + (f"{many(result[0].behind, 'commit', 'commits')} por bajar." if result[0].behind else "no falta bajar nada."), "success")
        self._job(refresh, ready, failed=self._check_failed)

    def _check_failed(self, text: str) -> None:
        self._write_failed(text)
        self._forget_status()
        self._show_local()

    def _remember_status(self, status, commits=None) -> None:
        self._statuses[status.folder] = (status, commits or [])
        if Path(status.folder).resolve() == self.controller.working_dir.resolve():
            self.project_status_changed.emit(status)

    def _show_status(self, status, commits=None):
        self._remember_status(status, commits)
        if status.folder == self._selected_folder:
            self._status = status
            self._show_local()
            self._refresh_state()

    def show_differences(self):
        status = self._status
        if status is None:
            return

        def ready(diff):
            from ui.gh_views import DiffPane
            dialog = QDialog(self)
            dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            dialog.setWindowTitle(f"{status.repo} · tu carpeta frente a GitHub")
            dialog.resize(1100, 720)
            layout = QVBoxLayout(dialog)
            layout.addWidget(plain(f"{status.branch} {status.head[:7]}  →  {status.upstream} {status.target[:7]}", "repoDescription"))
            pane = DiffPane()
            pane.set_diff(diff)
            layout.addWidget(pane, 1)
            dialog.show()
        self._job(lambda: self._sync(status.folder).differences(status), ready)

    def preview_pull(self):
        sync, repo = self._sync(), self._selected_repo
        state = self._states.get(self._selected_folder)
        if state is not None and state.ahead and state.behind:
            self._diverged()
            return
        self._job(lambda: sync.preview_pull(repo), self._review_pull,
                  failed=lambda text: self._diverged() if "solo atrasada" in text else self._write_failed(text))

    def _diverged(self):
        """A diverged branch gets the real exits, like gh: integrate, branch+PR, or lease."""
        sync, repo, folder = self._sync(), self._selected_repo, self._selected_folder
        default = self._overviews.get(repo, {}).get("branch", "")

        def ask(info):
            if self._writing():
                QTimer.singleShot(20, self, lambda: ask(info))
                return
            mine = "\n".join("  · " + c for c in info["mine"][:10]) or "  · (ninguno)"
            theirs = "\n".join("  · " + c for c in info["theirs"][:10]) or "  · (ninguno)"
            lines = [
                f"{info['branch']} divergió: tienes {many(info['ahead'], 'commit', 'commits')} por subir "
                f"y GitHub tiene {many(info['behind'], 'commit', 'commits')} que tu carpeta no tiene.",
                "Tu commit:\n" + mine,
                "En GitHub:\n" + theirs,
                "Antes de reescribir nada guardo una rama de rescate local con tu commit tal como está.",
            ]
            if info["dirty"]:
                lines.append(f"Ojo: hay {many(info['dirty'], 'cambio sin commit', 'cambios sin commit')}; "
                             "integrar requiere la carpeta limpia.")
            choices = [
                ("rebase", f"Bajar integrando (rebase): tu commit queda encima de los de GitHub"),
                ("merge", "Bajar integrando (merge): un commit de unión con los de GitHub"),
                ("branch", f"Subir tu commit en otra rama y abrir PR hacia {default or info['branch']}, sin tocar {info['branch']}"),
                ("force", f"Force-with-lease: {info['branch']} en GitHub pasa a ser tu versión; "
                          f"se pierden de esa rama los {many(info['behind'], 'commit', 'commits')} de arriba"),
            ]
            dialog = Confirm("Rama divergida", lines, "Hacerlo", choices=choices, who=self._login, parent=self)
            if dialog.exec() != QDialog.DialogCode.Accepted:
                self._set_notice("No se tocó nada; la rama sigue divergida.")
                return
            choice = dialog.choice.currentData()
            if choice == "force":
                sure = Confirm("Force-with-lease", [
                    f"{info['branch']} en GitHub dejará de tener estos commits:", theirs,
                    "Solo se ejecuta si GitHub sigue exactamente donde lo viste (lease), "
                    "y tu commit queda respaldado en una rama de rescate local.",
                    "Si otra persona trabaja sobre esos commits, esto le rompe la rama."],
                    "Sí, forzar con lease", danger=True, who=self._login, parent=self)
                if sure.exec() != QDialog.DialogCode.Accepted:
                    self._set_notice("No se forzó nada.")
                    return
            if (repo, folder) != (self._selected_repo, self._selected_folder):
                self._set_notice("Cambió la carpeta seleccionada. Vuelve a comprobar la rama.")
                return
            self._diverged_do(info, choice)

        self._job(lambda: sync.divergence(repo), ask, notice="Comprobando la divergencia con GitHub…")

    def _diverged_do(self, info, choice):
        sync, repo, folder = self._sync(), self._selected_repo, self._selected_folder
        default = self._overviews.get(repo, {}).get("branch", "") or info["branch"]

        def done(text):
            def ready(_result):
                self._set_notice(text, "success")
                self.folder_touched(folder)
                self._statuses.pop(folder, None)
                self._status = None
                self._load_overview()
                self._show_local()
                self._refresh_state()
            return ready

        if choice in {"rebase", "merge"}:
            self._job(lambda: sync.integrate_diverged(repo, choice, operator_approved=True),
                      done(f"Integrado con {choice}; ya puedes subir {info['branch']} (rescate guardado)."),
                      mutating=True, notice="Integrando los commits de GitHub…")
        elif choice == "force":
            self._job(lambda: sync.force_with_lease(repo, info["target"], reviewed=info, operator_approved=True),
                      done(f"{info['branch']} en GitHub ya es tu versión (force-with-lease, rescate guardado)."),
                      mutating=True, notice="Forzando con lease…")
        else:
            name = f"isycode/{info['branch']}-{info['head'][:8]}"

            async def publish():
                await sync.publish_as_branch(repo, name, operator_approved=True)
                title = info["mine"][0].split(" ", 1)[1] if info["mine"] else name
                return await self.service.create_pull(repo, name, default, title, "", True,
                                                      operator_approved=True)

            self._job(publish, done(f"Tu commit subió en {name} y el PR hacia {default} quedó abierto; "
                                    f"{info['branch']} no se tocó."),
                      mutating=True, notice="Subiendo la rama y abriendo el PR…")

    def _review_pull(self, preview):
        dialog = QDialog(self)
        dialog.setWindowTitle("Bajar cambios de GitHub")
        dialog.resize(800, 620)
        box = QVBoxLayout(dialog)
        box.setContentsMargins(24, 20, 24, 18)
        box.setSpacing(12)
        box.addWidget(plain(f"Bajar {many(preview.status.behind or 0, 'commit', 'commits')} a {preview.status.branch}", "ghCardTitle"))
        box.addWidget(plain(f"{preview.status.repo} · {many(len(preview.files), 'archivo', 'archivos')} · {preview.status.head[:7]}  →  {preview.status.target[:7]}\n{preview.status.folder}", "repoDescription"))
        manifest = QPlainTextEdit()
        manifest.setObjectName("monoView")
        manifest.setReadOnly(True)
        words = {"A": "nuevo", "M": "cambia", "D": "se borra", "T": "cambia de tipo"}
        manifest.setPlainText("\n".join(f"{words.get(change[:1], change):<9} {path}" for change, path in preview.files))
        box.addWidget(manifest, 1)
        box.addWidget(plain("Se aplican justo estos archivos, sin forzar nada. Antes vuelvo a revisar la rama, el remoto y tus cambios locales.", "repoMetadata"))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel | QDialogButtonBox.StandardButton.Ok)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Bajar estos cambios")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Cancelar")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setDefault(True)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        box.addWidget(buttons)

        def review():
            if self._writing():
                QTimer.singleShot(20, self, review)   # let the preview finish before another operation
                return
            if dialog.exec() != QDialog.DialogCode.Accepted:
                self._set_notice("No se bajó nada; tu carpeta sigue igual.")
                return
            sync = self._sync(preview.status.folder)
            self._job(lambda: sync.apply_pull(preview.id, operator_approved=True), self._pull_applied, mutating=True)
        QTimer.singleShot(0, self, review)

    def _pull_applied(self, result) -> None:
        self._show_status(result[0])
        self._set_notice("Tu carpeta ya tiene los cambios de GitHub.", "success")

    def edit_changes(self):
        from ui.gh_editor import QuickEdit
        folder, repo = self._selected_folder, self._selected_repo
        if not folder or Path(folder).resolve() != self.controller.working_dir.resolve():
            self._write_failed("Abre esta copia en el IDE antes de editarla.")
            return
        if self._guarded(folder) or self._writing(folder):
            self._write_failed("Espera a que termine la operación en curso en esta carpeta antes de editar; mírala en Procesos.")
            return
        sync = self._sync(folder)
        dialog = QuickEdit(self.controller, repo, self)
        self._quick_edit = dialog

        def refresh():
            self._read("changes", sync.changed_files, dialog.show_files, dialog.note.setText)

        def closed(_result):
            self._stop_readers("changes")
            self._quick_edit = None
            dialog.deleteLater()
            self.folder_touched(folder)

        dialog.refresh.connect(refresh)
        dialog.commit.connect(lambda: QTimer.singleShot(0, self, self.create_commit))
        dialog.finished.connect(closed)
        dialog.open()
        refresh()

    # --- the map -------------------------------------------------------------------------------------------
    def _map_changed(self, folder: str = "") -> None:
        """What is on screen stays until the new picture arrives."""
        if not folder or folder == self._selected_folder:
            self._mapped = None
            if self.repo_page.tab() == "map" and self._selected_repo and self.repo_page.repo == self._selected_repo:
                self._load_map()

    def _load_map(self) -> None:
        repo, folder, view = self._selected_repo, self._selected_folder, self.repo_page.map
        if not folder:
            self.repo_page.fail("map", "Clona este repositorio, o elige su carpeta, para ver su mapa.")
            return
        if self._mapped == (repo, folder):
            return
        sync = self._sync(folder)
        main = (self._overviews.get(repo) or self._repos.get(repo, {})).get("branch", "")
        if self._map_shown != (repo, folder):
            view.clear()
            self.repo_page.notes["map"].setText("Dibujando el mapa…")
            self.repo_page.notes["map"].show()
            view.hide()

        def ready(picture):
            if (repo, folder) != (self._selected_repo, self._selected_folder):
                return
            self._mapped = self._map_shown = (repo, folder)
            self.repo_page.notes["map"].hide()
            view.show_picture(picture)
            view.show()
            if view.view() == "lost":
                self._load_lost()
            # Trying every merge takes longer than the picture, so it arrives later on top of it.
            pending = [branch.sha for branch in picture.branches if branch.ahead and branch.behind][:40]
            if pending and picture.trunk:
                self._read("map-clashes", lambda: sync.clashes(pending, picture.trunk),
                           lambda found: view.show_clashes(found) if self._map_shown == (repo, folder) else None, lambda _text: None)

        self._read("map", lambda: sync.picture(main), ready, lambda text: self.repo_page.fail("map", text))

    def _load_lost(self) -> None:
        repo, folder = self._selected_repo, self._selected_folder
        if folder:
            self._read("map-lost", self._sync(folder).lost,
                       lambda found: self.repo_page.map.show_lost(found) if (repo, folder) == self._map_shown else None, self._write_failed)

    def _change_map(self, operation, done: str, after=None, notice="Trabajando con Git…") -> None:
        folder = self._selected_folder

        def ready(result):
            self._set_notice(done, "success")
            self.folder_touched(folder)
            if after is not None:
                self._after_write(lambda: after(result))
        self._job(operation, ready, mutating=True, notice=notice)

    def _map_action(self, key: str, choice) -> None:
        kind, value = choice or ("", None)
        folder, sync = self._selected_folder, self._sync()
        branch = self.repo_page.map.branch or "esta carpeta"

        def sure(title, lines, accept, danger=False):
            return Confirm(title, lines, accept, danger=danger, parent=self).exec() == QDialog.DialogCode.Accepted

        if key == "commit":
            self.create_commit()
        elif key in {"space", "branch"}:
            self.new_work(key, kind, value)
        elif key == "rescue":
            self.new_work("branch", "commit", value)
        elif key == "open":
            self.folder_open_requested.emit(value.folder)
        elif key == "show":
            sha = value["sha"] if kind == "saved" else value.sha
            self._read("map-diff", lambda: sync.show(sha), lambda diff: self._show_changes(self.repo_page.map.title.text(), diff), self._write_failed)
        elif key == "save":
            dialog = Confirm("Guardar en el cajón", ["Tus cambios sin commit, con los archivos nuevos, se guardan aparte y la carpeta queda limpia.",
                                                     "Los recuperas en Mapa, Cajón."], "Guardar", text="", placeholder="Una nota para reconocerlos", parent=self)
            if dialog.exec() == QDialog.DialogCode.Accepted:
                note = " ".join(dialog.text().split())
                self._change_map(lambda: sync.save_away(note, operator_approved=True), "Tus cambios están en el cajón.")
        elif key == "restore":
            if sure("Recuperar cambios", [value["title"], f"Vuelven a {folder}, en {branch}, y salen del cajón."], "Recuperar"):
                self._change_map(lambda: sync.bring_back(value["sha"], operator_approved=True), "Tus cambios están de vuelta.")
        elif key == "switch":
            if sure("Cambiar de rama", [f"{branch}  →  {value.name}", f"Los archivos de {folder} pasan a los de esa rama.",
                                        "Si algún cambio tuyo se perdiera, Git no hace el cambio."], "Cambiar"):
                self._change_map(lambda: sync.switch(value.name, operator_approved=True), f"Ya estás en {value.name}.")
        elif key == "bring":
            if sure("Copiar un commit", [value.title, f"Se crea una copia en {branch}. Si choca, todo queda como estaba."], "Copiar"):
                self._change_map(lambda: sync.bring_commit(value.sha, operator_approved=True), f"El commit ya está en {branch}.")
        elif key == "undo":
            if sure("Deshacer un commit", [value.title, f"Se crea un commit nuevo en {branch} que hace lo contrario. La historia se conserva."], "Deshacer"):
                self._change_map(lambda: sync.undo_commit(value.sha, operator_approved=True), "Hecho: el commit nuevo deshace ese cambio.")
        elif key == "remove":
            self._remove_space(value)
        elif key == "delete":
            if sure("Borrar rama", [value.name, "Todos sus commits están también en otra rama, así que no se pierde ninguno. GitHub no cambia."],
                    "Borrar", danger=True):
                self._change_map(lambda: sync.delete_branch(value.name, value.sha, operator_approved=True), f"{value.name} se borró de esta PC.")

    def _remove_space(self, space) -> None:
        sync = self._sync()

        def ask(extra):
            lines = [space.folder, f"Se borra la carpeta. La rama {space.branch} se queda." if space.branch else "Se borra la carpeta."]
            if extra:
                lines.append("También se va lo que Git ignora: " + ", ".join(extra[:6]) + (f" y {len(extra) - 6} más" if len(extra) > 6 else "") + ".")
            if Confirm("Quitar espacio", lines, "Quitar", danger=True, parent=self).exec() == QDialog.DialogCode.Accepted:
                self._change_map(lambda: sync.remove_space(space.folder, operator_approved=True), "El espacio se quitó.",
                                 lambda _done: self._know_copies(gone=space.folder))
        if space.missing:
            ask([])
        else:
            self._read("map-ignored", lambda: sync.ignored(space.folder), ask, self._write_failed)

    def _know_copies(self, *, new: str = "", gone: str = "") -> None:
        """A workspace made or removed here does not need another search of the disk."""
        copies = [copy for copy in self._found["copies"] if copy.folder not in {new, gone}]
        if new:
            copies.append(LocalCopy(new, (("origin", self._selected_repo),), True))
        self._found = self.map.save(self._found["roots"], copies)
        self._show_local()

    def _show_changes(self, title: str, diff: str) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        dialog.resize(1000, 640)
        pane = DiffPane()
        pane.set_diff(diff)
        QVBoxLayout(dialog).addWidget(pane)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self._changes_dialog = dialog
        dialog.open()

    def new_work(self, what: str, kind: str = "", value=None) -> None:
        """A branch, or a workspace with its own branch and folder. ``value`` is where it starts."""
        folder, repo, sync = self._selected_folder, self._selected_repo, self._sync()
        state = self._states.get(folder)
        if not folder or state is None:
            return
        main = (self._overviews.get(repo) or self._repos.get(repo, {})).get("branch", "")
        fresh = "@github"
        existing = ""
        if kind == "branch":
            existing = value.name.partition("/")[2] if value.remote else value.name
            starts = [("refs/remotes/" + value.name if value.remote else "", value.name)]
        elif kind:
            starts = [(value.sha, f"{value.sha[:8]} · {value.title}")]
        else:
            starts = [*([(fresh, f"{main}, al día con GitHub")] if main else []), ("HEAD", f"Donde está esta carpeta: {state.branch or 'sin rama'}")]
        from ui.gh_map import NewWork

        def ask(place):
            space = what == "space"
            about = ("Una carpeta nueva con su propia rama. Esta carpeta y sus cambios no se tocan." if space else
                     "Una rama nueva en esta copia del repositorio." if kind != "commit" else "Una rama nueva que empieza en ese commit.")
            dialog = self._work_dialog = NewWork("Espacio nuevo" if space else "Rama nueva", about, "Crear espacio" if space else "Crear rama",
                                                 starts=starts, place=place, existing=existing,
                                                 switch="Abrirlo en el IDE al terminar" if space else "Cambiar esta carpeta a la rama nueva", parent=self)
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            name, start, target, after = dialog.branch(), dialog.start.currentData(), dialog.folder(), dialog.check.isChecked()

            async def create():
                begin = start
                if begin == fresh:
                    await sync.fetch_branch(repo, main)
                    begin = await sync.main_reference(repo, main)
                if space:
                    return await sync.new_space(name, begin, target, operator_approved=True)
                return await sync.new_branch(name, begin, switch=after, operator_approved=True)

            def created(result):
                if space:
                    self._know_copies(new=result)
                    if after:
                        self.folder_open_requested.emit(result)
            self._change_map(create, f"Listo: {name}" + (f", en {target}." if space else "."), created,
                             "Creando el espacio…" if space else "Creando la rama…")
        if what == "space":
            self._read("map-place", lambda: sync.place_for("@@"), ask, self._write_failed)
        else:
            ask("")

    def _stop_readers(self, *slots) -> None:
        for slot in slots:
            job = self._readers.pop(slot, None)
            if job:
                self._old_jobs.add(job)
                job.cancel()

    def create_commit(self) -> None:
        """Everything ready in one window, for any folder: the person only checks it and picks the name."""
        from ui.gh_commit import CommitDialog
        folder, repo = self._selected_folder, self._selected_repo
        state, known = self._states.get(folder), self._overviews.get(repo) or self._repos.get(repo, {})
        if not folder or state is None:
            self._write_failed("Todavía no conozco el estado de esta carpeta; espera a que termine de leerse o elige la carpeta otra vez.")
            return
        if self._guarded(folder) or self._writing(folder):
            self._write_failed("Espera a que termine la operación en curso en esta carpeta antes de crear el commit; mírala en Procesos.")
            return
        sync = self._sync(folder)
        provider, model = self.model_selection()
        dialog = self._commit_dialog = CommitDialog(
            repo, folder, who=self._login, main=state.branch == known.get("branch"), waiting=state.ahead or 0,
            can_push=known.get("permission", "WRITE") in {"ADMIN", "MAINTAIN", "WRITE"},
            model=model if provider and model else "", parent=self)
        history: dict = {}

        async def read():
            changes, left = await sync.changes()
            history["all"] = await sync.subjects()
            return changes, left

        async def review(paths, states):
            result = await sync.review(repo, paths)
            return result, commit_names.suggest(states, result.diff, history["all"], await sync.subjects(paths))

        async def think(diff, branch):
            client = self.controller.provider_registry.get(provider, model)
            try:
                async with asyncio.timeout(90):
                    answer = await client.complete(commit_names.request(diff, history["all"], branch), tools=None)
            except Exception:
                raise GitHubError(f"{model} no respondió. Revisa la conexión en Conexiones, o escribe el nombre.") from None
            finally:
                await client.close()
            names = commit_names.read_answer(answer.content)
            if not names:
                raise GitHubError(f"{model} no propuso nombres. Puedes volver a intentarlo o escribir uno.")
            return names

        def written(head, branch, push):
            dialog.set_busy(False)
            dialog.accept()
            self._set_notice(f"Commit {head[:8]} guardado en {branch}.", "success")
            if push:
                self._after_write(lambda: self._push_commit(repo, folder, branch, head))

        def accept(result, message, push):
            dialog.set_busy(True, "Creando el commit…")
            if not self._job(lambda: sync.commit_review(result, message, operator_approved=True),
                             lambda head: written(head, result.branch, push), mutating=True, failed=refused,
                             notice="Creando el commit…", folder=folder):
                dialog.fail(self.notice.text() or "No se pudo crear el commit: hay otra operación en curso. Espera y vuelve a intentarlo.")

        def refused(text):
            dialog.fail(text)
            dialog.ask_review()     # the files may be others by now

        def closed(_result):
            self._stop_readers("commit-files", "commit-review", "commit-names")
            self._commit_dialog = None
            dialog.deleteLater()
            self.folder_touched(folder)

        dialog.review_needed.connect(lambda paths: self._read(
            "commit-review", lambda states=dialog.states(): review(paths, states), lambda found: dialog.show_review(*found), dialog.fail))
        dialog.names_needed.connect(lambda: self._read(
            "commit-names", lambda chosen=dialog.review: think(chosen.diff, chosen.branch), dialog.show_names, dialog.stop_thinking))
        dialog.accepted_with.connect(accept)

        def ignore(paths, where):
            pattern = suggest_ignore(paths)
            warning = pattern_warning(pattern)
            title = "Añadir a .gitignore" if where == "gitignore" else "Ignorar solo en esta PC"
            lines = ("Se escribe en .gitignore y entra en el commit: lo ignoran todos." if where == "gitignore"
                     else "Se escribe en .git/info/exclude: solo esta PC, el repositorio no cambia.")
            if warning:
                lines += "\nOjo: " + warning
            chosen, ok = QInputDialog.getText(dialog, title, lines + "\nPatrón:", text=pattern)
            if not ok or not chosen.strip():
                return
            chosen = chosen.strip()
            if pattern_warning(chosen) and QMessageBox.question(
                    dialog, title, pattern_warning(chosen) + " ¿Escribirlo de todos modos?") != QMessageBox.StandardButton.Yes:
                return
            keep = dialog.selection()

            def refresh(_result=None):
                self.folder_touched(folder)
                self._read("commit-files", read,
                           lambda found: dialog.show_changes(*found, [name for name in keep if name in found[0]]
                                                             + ([".gitignore"] if where == "gitignore" and ".gitignore" in found[0] else [])),
                           dialog.fail)

            def refused_ignore(text):
                if "ya está rastreado" not in text:
                    dialog.fail(text)
                    return
                answer = QMessageBox.question(
                    dialog, "Dejar de rastrear",
                    text + "\n\n¿Dejar de rastrear esos archivos? Siguen en tu disco; "
                           "el commit registrará que Git ya no los sigue.")
                if answer != QMessageBox.StandardButton.Yes:
                    dialog.fail(text)
                    return

                async def untrack_then_ignore():
                    await sync.untrack(paths, operator_approved=True)
                    return await sync.ignore(chosen, paths, where=where, operator_approved=True)
                self._job(untrack_then_ignore, refresh, mutating=True, failed=dialog.fail,
                          folder=folder, label="Dejar de rastrear e ignorar")
            self._job(lambda: sync.ignore(chosen, paths, where=where, operator_approved=True), refresh,
                      mutating=True, failed=refused_ignore, folder=folder, label=title)
        dialog.ignore_requested.connect(ignore)
        dialog.finished.connect(closed)
        dialog.open()
        self._read("commit-files", read, lambda found: dialog.show_changes(*found, preselected(found[0])), dialog.fail)

    def _push_commit(self, repo, folder, branch, head):
        """The window of the commit already said where it goes and what else goes with it."""
        sync = self._sync(folder)

        def ready(_state):
            self.folder_touched(folder)
            self._set_notice(f"{branch} ya está en GitHub.", "success")
            if self._selected_repo == repo:
                self._load_overview()

        self._job(lambda: sync.push_head(repo, branch, head, operator_approved=True), ready,
                  mutating=True, notice="Subiendo commits…",
                  failed=lambda text: self._write_failed(f"El commit {head[:8]} quedó en tu PC. {text}"))

    def push_branch(self) -> None:
        state, repo, folder = self._states.get(self._selected_folder), self._selected_repo, self._selected_folder
        if state is None or not state.branch:
            return
        if state.ahead and state.behind:
            self._diverged()
            return
        default = self._overviews.get(repo, {}).get("branch", "")
        what = (many(state.ahead, "commit", "commits") + " de " if state.ahead and state.published else "la rama ") + state.branch
        lines = [f"Subir {what} a {repo}, a la rama del mismo nombre.", folder]
        if state.branch == default:
            lines.append(f"{default} es la rama principal: lo que subas queda ahí directo, sin PR.")
        if state.pending:
            lines.append(f"{many(state.pending, 'cambio sin commit no sube', 'cambios sin commit no suben')}.")
        if Confirm("Subir a GitHub", lines, "Subir", who=self._login, parent=self).exec() != QDialog.DialogCode.Accepted:
            return
        sync = self._sync(folder)

        def ready(fresh):
            if fresh is not None:
                self._states[folder] = fresh
            self._statuses.pop(folder, None)
            self._status = None
            self._set_notice(f"{state.branch} ya está en GitHub.", "success")
            self._load_overview()
            self._show_local()
            self._refresh_state()
        self._job(lambda: sync.push_branch(repo, operator_approved=True), ready, mutating=True, notice="Subiendo a GitHub…")

    def clone(self) -> None:
        repo = self._selected_repo
        start = (self._found["roots"] or suggested_roots() or [str(Path.home())])[0]
        parent = QFileDialog.getExistingDirectory(self, "Dónde guardar " + repo, start)
        if not parent:
            return
        lines = [f"Descargar {repo} con todo su historial.", str(Path(parent) / repo.split("/", 1)[1])]
        if Confirm("Clonar en esta PC", lines, "Clonar", parent=self).exec() != QDialog.DialogCode.Accepted:
            return

        def ready(folder):
            self.service.links.add(repo, folder)
            if repo in self._repos:
                self._place(self._repos[repo])
                self.rail.show_repo(self._repos[repo])
                self.rail.count(self._total)
            if self._selected_repo == repo:
                self._selected_folder = folder
                self._show_local()
                self._refresh_state()
            self._set_notice(f"{repo} ya está en {folder}.", "success")
        self._job(lambda: github_local.clone(repo, parent, operator_approved=True), ready, mutating=True, notice=f"Clonando {repo}…")

    def open_folder(self):
        if self._selected_folder and not self._guarded():
            self.folder_open_requested.emit(self._selected_folder)
            self._show_local()

    def create_pull(self) -> None:
        repo, folder = self._selected_repo, self._selected_folder
        state, overview = self._states.get(folder), self._overviews.get(repo)
        if state is None or overview is None:
            return
        sync = self._sync(folder)

        def ready(commits):
            def ask():
                if self._writing():
                    QTimer.singleShot(20, self, ask)
                    return
                push = not state.published or bool(state.ahead)
                lines = [f"{state.branch}  →  {overview['branch']}, en {repo}."]
                if push:
                    lines.append("Primero subo tu rama, y luego abro el PR.")
                if state.pending:
                    lines.append(f"{many(state.pending, 'cambio sin commit no entra', 'cambios sin commit no entran')} en el PR.")
                body = signed("\n".join("- " + commit for commit in commits) if len(commits) > 1 else "")
                dialog = Compose("Crear PR", lines, "Subir y crear" if push else "Crear PR", subject=commits[0] if commits else state.branch,
                                 text=body, who=self._login, draft=True, parent=self)
                if dialog.exec() != QDialog.DialogCode.Accepted:
                    return
                title, text, draft = dialog.subject.text(), dialog.text(), dialog.draft.isChecked()

                async def create():
                    if push:
                        await sync.push_branch(repo, operator_approved=True)
                    return await self.service.create_pull(repo, state.branch, overview["branch"], title, text, draft, operator_approved=True)

                def created(number):
                    self._set_notice(f"PR #{number} abierto.", "success")
                    self._loaded.pop((repo, "overview"), None)
                    self._refresh_state()
                    if number:
                        self.open_pull(repo, number)
                self._job(create, created, mutating=True, notice="Creando el PR…")
            QTimer.singleShot(0, self, ask)
        self._job(lambda: sync.branch_commits(overview["branch"]), ready)

    # --- pull requests -----------------------------------------------------------------------------------------------------
    def open_pull(self, repo: str, number: int) -> None:
        if not number:
            return
        self._select_repo(repo)
        same = self.pull_page.data.get("repo") == repo and self.pull_page.data.get("number") == number
        if not same:
            self.pull_page.start(repo, number)
            self.pull_page.tabs.setCurrentIndex(0)
            self._diff_of = None
        self._pull_target = (repo, number)
        self.pages.setCurrentWidget(self.pull_page)
        self._load_pull()

    def _load_pull(self) -> None:
        repo, number = self._pull_target

        def ready(pull):
            if self._pull_target != (repo, number):
                return
            before = self.pull_page.data.get("sha")
            self.pull_page.show_pull(pull)
            if before and before != pull["sha"]:
                self._diff_of = None
            if self.pull_page.tabs.currentIndex() == 1:
                self._load_pull_diff()
            self._watch()
        self._read("pull", lambda: self.service.pull(repo, number), ready, self._catalog_failed)

    def _load_pull_diff(self) -> None:
        target = self._pull_target
        if self._diff_of == target or "diff" in self._readers and self._diff_asked == target:
            return
        self._diff_asked = target
        self.pull_page.diff.wait()

        def ready(diff):
            if self._pull_target == target:
                self._diff_of = target
                self.pull_page.diff.set_diff(diff)
        self._read("diff", lambda: self.service.pull_diff(*target), ready, self.pull_page.diff.fail)

    def _write(self, operation, done: str, after) -> None:
        def ready(_result):
            self._set_notice(done, "success")
            after()
        self._job(operation, ready, mutating=True, notice="Enviando a GitHub…")

    def _ask(self, *args, **options) -> Confirm | None:
        dialog = Confirm(*args, who=self._login, parent=self, **options)
        return dialog if dialog.exec() == QDialog.DialogCode.Accepted else None

    def _pull_changed(self) -> None:
        repo = self._pull_target[0]
        self._loaded.pop((repo, "overview"), None)
        self._load_pull()
        self._read("home", self.service.home, self._home_quiet, lambda _text: None)

    def _home_quiet(self, report: dict) -> None:
        if report["login"] == self._login:
            self._home = report
            self.home.show_account(report, play=False)

    def _pull_action(self, key: str) -> None:
        pull = self.pull_page.data
        repo, number = self._pull_target
        if key == "refresh":
            self._load_pull()
            return
        if key == "web":
            self._open_web(f"https://github.com/{repo}/pull/{number}")
            return
        if not pull:
            return
        name, sha = f"#{number} {pull['title']}", pull["sha"]
        methods = [(method, {"merge": "Commit de unión (conserva los commits)", "squash": "Squash (todo en un commit)", "rebase": "Rebase (commits en fila)"}[method])
                   for method in ("merge", "squash", "rebase") if method in pull["methods"]]
        if key == "auto":
            dialog = self._ask("Unir cuando pase la CI",
                               [name, f"{pull['head']}  →  {pull['base']}, en {repo}. GitHub lo une solo cuando todas las pruebas exigidas pasen."],
                               "Programar", choices=methods)
            if dialog:
                method = dialog.chosen()
                self._write(lambda: self.service.merge_when_green(repo, number, sha, method, operator_approved=True),
                            "GitHub lo unirá cuando pase la CI.", self._pull_changed)
        elif key == "merge":
            bypass = self.pull_page.bypass_checked()
            dialog = MergeDialog(pull, methods, who=self._login, bypass=bypass, parent=self)
            if dialog.exec() == QDialog.DialogCode.Accepted:
                method, title, message = dialog.chosen(), dialog.title_text(), dialog.text()
                self._write(lambda: self.service.merge(repo, number, sha, method, title=title, message=message,
                                                       operator_approved=True),
                            f"PR #{number} unido a {pull['base']}" + (" con bypass." if bypass else "."), self._pull_changed)
        elif key == "ready":
            if self._ask("Marcar listo para revisar", [name, "Deja de ser borrador y avisa a quien deba revisarlo."], "Marcar listo"):
                self._write(lambda: self.service.mark_ready(repo, number, operator_approved=True), "Ya no es borrador.", self._pull_changed)
        elif key == "comment":
            self._comment(repo, number, name, self._pull_changed)
        elif key == "review":
            dialog = self._ask("Revisar PR", [name], "Enviar revisión", text="", placeholder="Tu revisión (obligatoria si pides cambios o comentas)",
                               choices=[("APPROVE", "Aprobar"), ("REQUEST_CHANGES", "Pedir cambios"), ("COMMENT", "Solo comentar")])
            if dialog:
                event, text = dialog.chosen(), dialog.text()
                self._write(lambda: self.service.review(repo, number, sha, event, text, operator_approved=True), "Revisión enviada.", self._pull_changed)
        elif key == "state":
            self._set_state(repo, number, name, pull["state"] == "OPEN", self._pull_changed)
        elif key == "copy":
            self._pull_copy(repo, number)
        elif key == "ai-review":
            folder = self._selected_folder
            self._read("prompt", lambda: self.service.pull_diff(repo, number),
                       lambda diff: self.prompt_requested.emit(prompt_review(pull, diff), folder), self._write_failed)
        elif key == "fix":
            failed = [check for check in pull["checks"] if tone_of(check["state"]) == "err"]
            run = next((check["run"] for check in failed if check["run"]), 0)
            self._fix_ci(repo, run, f"el PR #{number}, rama {pull['head']}", [check["name"] for check in failed])

    def _pull_copy(self, repo: str, number: int) -> None:
        folder = self._selected_folder
        if not folder:
            self._set_notice("Primero clona este repositorio o elige su carpeta.", "error")
            return
        target = Path(folder).parent / f"{Path(folder).name}-pr-{number}"
        lines = [f"Traer el PR #{number} a una carpeta nueva y abrirla en el IDE.", str(target), "Tu carpeta de ahora no cambia."]
        if Confirm("Abrir en una copia aparte", lines, "Crear y abrir", parent=self).exec() != QDialog.DialogCode.Accepted:
            return
        sync = self._sync(folder)

        def opened(path):
            self._set_notice(f"PR #{number} en {path}.", "success")
            # The window refuses to change project while a write is running, and this one is ending.
            self._after_write(lambda: self.folder_open_requested.emit(path))
        self._job(lambda: sync.pull_copy(repo, number, operator_approved=True), opened, mutating=True, notice="Trayendo el PR…")

    def _after_write(self, call) -> None:
        if self._writing():
            QTimer.singleShot(20, self, lambda: self._after_write(call))
        else:
            call()

    def _comment(self, repo: str, number: int, name: str, after) -> None:
        dialog = self._ask("Comentar", [name, f"Lo verá quien pueda ver {repo}."], "Comentar", text="", placeholder="Escribe en Markdown")
        if dialog and dialog.text():
            text = dialog.text()
            self._write(lambda: self.service.comment(repo, number, text, operator_approved=True), "Comentario publicado.", after)

    def _set_state(self, repo: str, number: int, name: str, close: bool, after) -> None:
        word = "Cerrar" if close else "Reabrir"
        if self._ask(word, [name, f"En {repo}." + (" Lo puedes reabrir después." if close else "")], word, danger=close):
            self._write(lambda: self.service.set_state(repo, number, "closed" if close else "open", operator_approved=True),
                        "Cerrado." if close else "Abierto otra vez.", after)

    def _fix_ci(self, repo: str, run: int, where: str, names: list[str]) -> None:
        """Bring the end of the log to the composer. The user reads it and sends it, or not."""
        folder = self._selected_folder
        if not run:
            self.prompt_requested.emit(prompt_fix_ci(repo, where, names, "GitHub no guarda el registro de esta prueba externa."), folder)
            return
        self._set_notice("Leyendo por qué falló…", "loading")

        def ready(log):
            self._set_notice("")
            self.prompt_requested.emit(prompt_fix_ci(repo, where, names, log), folder)
        self._read("prompt", lambda: self.service.failed_log(repo, run), ready, self._write_failed)

    # --- issues ----------------------------------------------------------------------------------------------------------------
    def open_issue(self, repo: str, number: int) -> None:
        self._select_repo(repo)
        self._issue_target = (repo, number)
        if self.issue_page.data.get("repo") != repo or self.issue_page.data.get("number") != number:
            self.issue_page.start(repo, number)
        self.pages.setCurrentWidget(self.issue_page)
        self._watch()
        self._load_issue()

    def _load_issue(self) -> None:
        target = self._issue_target

        def ready(issue):
            if self._issue_target == target:
                self.issue_page.show_issue(issue)
        self._read("issue", lambda: self.service.issue(*target), ready, self._catalog_failed)

    def _issue_changed(self) -> None:
        self._loaded.pop((self._issue_target[0], "overview"), None)
        self._load_issue()

    def _issue_action(self, key: str) -> None:
        issue = self.issue_page.data
        repo, number = self._issue_target
        if key == "refresh":
            self._load_issue()
        elif key == "web":
            self._open_web(f"https://github.com/{repo}/issues/{number}")
        elif not issue:
            return
        elif key == "work":
            self.prompt_requested.emit(prompt_issue(issue), self._selected_folder)
        elif key == "comment":
            self._comment(repo, number, f"#{number} {issue['title']}", self._issue_changed)
        elif key == "state":
            self._set_state(repo, number, f"#{number} {issue['title']}", issue["state"] == "OPEN", self._issue_changed)

    def new_issue(self) -> None:
        repo = self._selected_repo
        dialog = Compose("Nuevo issue", [f"Se publica en {repo}."], "Crear issue", subject="", text="", who=self._login, parent=self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        title, text = dialog.subject.text(), dialog.text()

        def created(number):
            self._set_notice(f"Issue #{number} creado.", "success")
            self._loaded.pop((repo, "overview"), None)
            if number:
                self.open_issue(repo, number)
        self._job(lambda: self.service.create_issue(repo, title, text, operator_approved=True), created, mutating=True, notice="Creando el issue…")

    # --- CI and commits ------------------------------------------------------------------------------------------------------------
    def open_run(self, repo: str, number: int, job: int = 0) -> None:
        """``job`` is the one the person clicked in the checks of a PR."""
        self._select_repo(repo)
        self._run_target = (repo, number)
        if self.run_page.data.get("repo") != repo or self.run_page.data.get("id") != number:
            self._job_id = self._log_target = self._job_texts = None
            self._job_note = ""
            self.run_page.start(repo, number)
        if job and job != self._job_id:
            self._log_target = self._job_texts = None
            self._job_id, self._job_note = job, ""
        self.pages.setCurrentWidget(self.run_page)
        self._load_run()

    def _load_run(self) -> None:
        target = self._run_target

        def ready(run):
            if self._run_target != target:
                return
            self._misses = 0
            if self.run_page.data and self.run_page.data.get("attempt") != run["attempt"]:
                self._job_id = self._log_target = self._job_texts = None
                self.run_page.log.clear()
            self.run_page.show_run(run)
            if not run["done"] and run["flow"] and self._timed != target:
                self._timed = target
                # An estimate is a help and not the page: without it the clocks still run.
                self._read("timings", lambda: self.service.timings(target[0], run["flow"], target[1]),
                           lambda known: self.run_page.set_timings(known) if self._run_target == target else None, lambda _text: None)
            if any(job["id"] == self._job_id for job in run["jobs"]):
                self._show_job()
            elif run["jobs"]:
                # What a person would open first: what failed, then what is running.
                first = next((job for tone in ("err", "run") for job in run["jobs"]
                              if tone_of(job["state"]) == tone and job["state"] != "QUEUED"), run["jobs"][0])
                self._choose_job(first["id"])
            repo, number = target
            if self.repo_page.repo == repo and (repo, "runs") in self._loaded:
                for item in self._runs:
                    if item["id"] == number:
                        item.update({k: run[k] for k in item if k in run})
                        self.repo_page.show_rows("runs", [run_row(repo, row) for row in self._runs], "")
                        break
            self._watch()
        def failed(text):
            # A live page asks many times: it says so only when several answers in a row are missing.
            self._misses += 1
            if self._misses >= 3 or not self.run_page.data:
                self._catalog_failed(text)
        self._read("run", lambda: self.service.run(*target), ready, failed)

    def _choose_job(self, job_id):
        self._job_id = job_id
        self._log_target = self._job_texts = None
        self._job_note = ""
        self._show_job()

    def _show_job(self):
        run = self.run_page.data
        job = next((j for j in run["jobs"] if j["id"] == self._job_id), None)
        if job is None:
            return
        token = (*self._run_target, run["attempt"], job["id"])
        if tone_of(job["state"]) == "run":
            # The API of GitHub gives the steps while they run and the text only at the end.
            self._job_note = "En vivo. GitHub entrega la salida de cada paso cuando termina el trabajo."
        elif job["id"] and self._log_target != token:
            self._log_target = token
            self._job_note = "Trayendo la salida…"

            def show(texts):
                if self._log_target == token:
                    self._job_texts, self._job_note = texts, ""
                    self._show_job()

            def missing(text):
                if self._log_target == token:
                    self._job_note = text
                    self._show_job()
            self._read("log", lambda: self.service.job_steps(run["repo"], job), show, missing)
        self.run_page.log.show_job(job, self._job_texts, self._job_note)

    def _run_action(self, key: str) -> None:
        run = self.run_page.data
        repo, number = self._run_target
        if key == "refresh":
            self._misses = 3    # the person asked, so any failure is told
            self._load_run()
        elif key == "web":
            self._open_web(f"https://github.com/{repo}/actions/runs/{number}")
        elif not run:
            return
        elif key == "fix":
            names = [job["name"] for job in run["jobs"] if tone_of(job["state"]) == "err"]
            self._fix_ci(repo, number, f"la rama {run['branch']}", names)
        elif key in {"rerun", "again"}:
            only = key == "rerun"
            if self._ask("Repetir CI", [run["title"], "Se repite solo lo que falló." if only else "Se repite completa.", "Usa minutos de Actions de la cuenta."], "Repetir"):
                self.run_page.log.hide()
                self._write(lambda: self.service.rerun(repo, number, only_failed=only, operator_approved=True), "GitHub la está repitiendo.",
                            lambda: QTimer.singleShot(1500, self, self._load_run))
        elif key == "cancel":
            if self._ask("Detener CI", [run["title"], "Lo que ya corrió se conserva."], "Detener", danger=True):
                self._write(lambda: self.service.cancel_run(repo, number, operator_approved=True), "GitHub la está deteniendo.",
                            lambda: QTimer.singleShot(1500, self, self._load_run))

    def open_commit(self, repo: str, sha: str) -> None:
        commit = getattr(self, "_commits", {}).get(sha)
        if commit is None:
            return
        self._select_repo(repo)
        self.commit_page.start(repo, commit)
        self.pages.setCurrentWidget(self.commit_page)
        self._watch()
        self._read("diff", lambda: self.service.commit_diff(repo, sha),
                   lambda diff: self.commit_page.diff.set_diff(diff) if self.commit_page.data.get("sha") == sha else None,
                   self.commit_page.diff.fail)

    def _open_web(self, url: str) -> None:
        if url.startswith("https://github.com/"):
            QDesktopServices.openUrl(QUrl(url))
