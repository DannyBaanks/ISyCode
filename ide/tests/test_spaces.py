import asyncio
import os
from dataclasses import replace
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QInputDialog
from ui.app import AppController
from ui.main_window import MainWindow
from ui.panels.spaces import SpacesPanel
from ui.space_usage import SpaceInventory, WorktreeError, measure

from tests import test_swarm2_worktrees_fuzzy as fixtures

git_repo = fixtures.git_repo
_git = fixtures._git


@pytest.fixture
def panel(qtbot):
    # Keep standalone pages alive until QtBot has drained the queued paints.
    # In the IDE the stacked widget owns them for the lifetime of MainWindow.
    pages = []

    def create(folder, busy=lambda p: False):
        page = SpacesPanel(SimpleNamespace(working_dir=folder), busy)
        pages.append(page)
        qtbot.addWidget(page)
        return page

    return create


@pytest.fixture
def project(git_repo, tmp_path):
    copy = tmp_path / "copia con ñ"
    _git(git_repo, "worktree", "add", "-b", "tema", str(copy))
    return git_repo, copy


def test_sizes_include_hidden_data_and_never_follow_links(tmp_path):
    path = tmp_path / "datos"
    path.mkdir()
    hidden = path / ".isycode-ide"
    hidden.mkdir()
    (hidden / "db").write_bytes(b"x" * 65536)
    (path / "fuera").symlink_to(tmp_path, target_is_directory=True)
    raw = asyncio.run(measure(path))
    entries = {e.path.name: e for e in raw.entries}
    assert not raw.warning and entries[".isycode-ide"].size >= 65536
    assert entries["fuera"].note == "Enlace" and not entries["fuera"].folder
    assert raw.size < 90000


def test_detect_orphan_dirty_ignored_and_not_merged(project):
    repo, copy = project
    orphan = repo.parent / "huérfano"
    orphan.mkdir()
    (orphan / ".git").write_bytes((copy / ".git").read_bytes())
    _git(copy, "commit", "--allow-empty", "-m", "solo aquí")
    (copy / ".gitignore").write_text("datos/\n")
    (copy / "datos").mkdir()
    (copy / "datos" / "nota").write_text("conservar")
    manager = SpaceInventory(repo)
    rows = {r.path: r for r in asyncio.run(manager.scan(repo))}
    assert rows[repo].role == "Principal" and rows[repo].blockers
    assert rows[orphan].role == "Huérfano" and rows[orphan].blockers
    row = rows[copy]
    assert row.integrated is False and row.changes and row.ignored == ("datos/nota",)
    with pytest.raises(WorktreeError):
        asyncio.run(manager.retire(row, repo, approved=True))


def test_no_forcing_or_stale_removal(project, monkeypatch):
    repo, copy = project
    inventory = SpaceInventory(repo)
    row = asyncio.run(inventory.scan(repo))[1]
    assert not row.blockers and row.integrated and row.reference == "main"
    called = []

    original = inventory._git

    async def observe(args, **kwargs):
        if args[:2] == ["worktree", "remove"]:
            called.append(args)
            return ""
        return await original(args, **kwargs)

    monkeypatch.setattr(inventory, "_git", observe)
    with pytest.raises(WorktreeError):
        asyncio.run(inventory.retire(row, repo))
    for changed in [replace(row, activity=("agente",)), replace(row, protected=True),
                    replace(row, ignored=(".env",)), replace(row, issues=("lectura parcial",))]:
        with pytest.raises(WorktreeError):
            asyncio.run(inventory.retire(changed, repo, approved=True))
    assert not called
    asyncio.run(inventory.retire(row, repo, approved=True))
    assert called == [["worktree", "remove", "--", str(copy)]]
    (copy / "README.md").write_text("nuevo contenido")
    with pytest.raises(WorktreeError):
        asyncio.run(inventory.retire(row, repo, approved=True))
    assert len(called) == 1


def test_active_process_and_ignored_only_block(project):
    repo, copy = project
    inventory = SpaceInventory(repo)
    with (copy / "README.md").open():
        row = asyncio.run(inventory.scan(repo))[1]
        assert any(f"PID {os.getpid()}" in p for p in row.activity)
        assert row.blockers
    (repo / ".git/info/exclude").write_text("secreto\n")
    (copy / "secreto").write_text("local")
    row = asyncio.run(inventory.scan(repo))[1]
    assert row.integrated and not row.changes and row.ignored and row.blockers


def test_space_page_is_lazy_and_browses_without_switching(qtbot, tmp_path):
    project = tmp_path / "proyecto"
    project.mkdir()
    (project / ".oculta").mkdir()
    (project / ".oculta/demo.txt").write_text("dato")
    win = MainWindow(AppController(project))
    qtbot.addWidget(win)
    win.show()
    page = win.spaces_panel
    assert not page._worker and not page.rows
    win.panel_bar.nav_buttons["Espacios"].click()
    qtbot.waitUntil(lambda: page._worker is None and bool(page.rows), timeout=8000)
    assert page.isVisible() and page.current.path == project
    entry = next(page.contents.topLevelItem(i) for i in range(page.contents.topLevelItemCount())
                 if page.contents.topLevelItem(i).text(0) == ".oculta")
    page.enter(entry)
    qtbot.waitUntil(lambda: page._worker is None, timeout=8000)
    assert page.contents.topLevelItem(0).text(0) == "demo.txt" and page.up.isEnabled()
    page.parent_level()
    qtbot.waitUntil(lambda: page._worker is None, timeout=8000)
    assert page.level.path == project and win.controller.working_dir == project
    win.close()


def test_filter_details_busy_and_confirmation(qtbot, project, monkeypatch, panel):
    repo, copy = project
    active = set()
    page = panel(repo, active.__contains__)
    page.show()
    qtbot.waitUntil(lambda: page._worker is None and len(page.rows) == 2, timeout=8000)
    page.search.setText("tema")
    assert page.current.path == copy and page.remove.isEnabled()
    assert str(copy) in page.path_label.text()
    active.add(copy)
    page.guards()
    assert not page.remove.isEnabled()
    active.clear()
    page.guards()
    monkeypatch.setattr(QInputDialog, "getText", lambda *args: ("otro", True))
    page.remove.click()
    assert page._worker is None and copy.exists()
    page.search.setText("ninguno")
    assert page.current is None and not page.remove.isEnabled()


def test_installation_is_separate_and_read_only(qtbot, tmp_path, monkeypatch, panel):
    data = tmp_path / "datos del IDE"
    data.mkdir()
    (data / "sesiones").write_bytes(b"local")
    monkeypatch.setattr("ui.space_usage.installation_paths", lambda: [(data, "Datos del IDE")])
    page = panel(tmp_path)
    page.source.setCurrentIndex(1)
    page.show()
    qtbot.waitUntil(lambda: not page._worker and page.current is not None, timeout=8000)
    assert page.current.path == data and not page.remove.isEnabled()
    assert page.contents.topLevelItem(0).text(0) == "sesiones"


def test_switch_while_scanning_discards_old_result(qtbot, tmp_path, monkeypatch, panel):
    other = tmp_path / "otro"
    other.mkdir()
    original = SpaceInventory.scan

    async def wait_first(self, *args, **kwargs):
        if self.repo == tmp_path:
            await asyncio.sleep(20)
        return await original(self, *args, **kwargs)

    monkeypatch.setattr(SpaceInventory, "scan", wait_first)
    page = panel(tmp_path)
    page.show()
    page.bind(other)
    qtbot.waitUntil(lambda: not page._worker and page.current is not None, timeout=8000)
    assert page.current.path == other


def test_missing_and_locked_are_not_retirement_candidates(project):
    repo, copy = project
    _git(repo, "worktree", "lock", str(copy))
    manager = SpaceInventory(repo)
    row = asyncio.run(manager.scan(repo))[1]
    assert "Bloqueado por Git" in row.blockers
    assert replace(row, record=replace(row.record, locked=False), integrated=None).blockers
