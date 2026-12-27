from pathlib import Path

import pytest
from PySide6.QtWidgets import QDialog

from tests.test_git_map import commit, out
from tests.test_ui_github import answer, connect, folder, git, settle, window  # noqa: F401
from ui.gh_map import NewWork
from ui.gh_widgets import ROW, VIEW

REPO = "Fixture/faro"


@pytest.fixture
def panel(qtbot, window, folder):  # noqa: F811
    git(folder, "switch", "main")
    commit(folder, "a.py", "x = 9\n", "luz")
    git(folder, "switch", "feat/marea")
    commit(folder, "a.py", "x = 5\n", "marea")
    shown = connect(qtbot, window, [folder.parent])
    shown.open_repo(REPO)
    settle(qtbot, shown)
    return shown


def open_map(qtbot, panel):
    panel.repo_page.show_tab("map")
    settle(qtbot, panel)
    return panel.repo_page.map


def visible(view):
    return {key for key, made in view.buttons.items() if not made.isHidden()}


def pick(view, kind, name):
    view.show_view(kind)
    rows = view.lists[kind]
    for index in range(rows.count()):
        if rows.item(index).data(VIEW)["title"] == name:
            rows.setCurrentRow(index)
            rows.opened.emit(rows.item(index).data(ROW))
            return
    raise AssertionError([rows.item(index).data(VIEW)["title"] for index in range(rows.count())])


def fill(monkeypatch, name, check=None, start=0):
    seen = []

    def execute(dialog):
        dialog.name.setText(name)
        dialog.start.setCurrentIndex(start)
        if check is not None:
            dialog.check.setChecked(check)
        seen.append((dialog.preview.text(), dialog.accept_button.isEnabled()))
        return QDialog.DialogCode.Accepted
    monkeypatch.setattr(NewWork, "exec", execute)
    return seen


def test_map_shows_the_graph_and_what_clashes(qtbot, panel, folder):  # noqa: F811
    view = open_map(qtbot, panel)
    assert view.isVisible() and view.graph.count() == 3 and view.branch == "feat/marea"
    titles = [view.graph.item(row).data(VIEW).title for row in range(3)]
    assert sorted(titles) == ["base", "luz", "marea"]
    view.graph.jump(out(folder, "rev-parse", "main"))
    assert visible(view) == {"space", "branch", "show", "bring"}         # not in this branch: it can be copied
    view.graph.jump(out(folder, "rev-parse", "HEAD"))
    assert visible(view) == {"space", "branch", "show", "undo"}
    pick(view, "branches", "feat/marea")
    assert "choca en a.py" in view.about.text() and visible(view) == {"find"}
    view.grab()                                                          # the delegates paint every kind of row
    view.show_view("graph")
    view.grab()
    # A change made outside arrives by itself and the choice stays.
    chosen = view.choice[1].sha
    (folder / "b.py").write_text("nuevo\n")
    panel.folder_touched(folder)
    settle(qtbot, panel)
    assert view.graph.item(0).data(VIEW).title == "1 cambio sin commit" and view.choice[1].sha == chosen
    view.graph.setCurrentRow(0)
    assert visible(view) == {"commit", "save"}


def test_new_space_and_its_end(qtbot, panel, folder, monkeypatch):  # noqa: F811
    view = open_map(qtbot, panel)
    opened = []
    panel.folder_open_requested.disconnect()
    panel.folder_open_requested.connect(opened.append)
    (folder / "a.py").write_text("sin guardar\n")
    target = str(folder.parent / "faro-arreglar-la-luz")
    seen = fill(monkeypatch, "Arreglar la luz", start=1)
    panel._local_action("space")
    settle(qtbot, panel)
    qtbot.waitUntil(lambda: bool(opened), timeout=8000)
    settle(qtbot, panel)
    assert seen == [(f"Rama arreglar-la-luz\n{target}", True)] and opened == [target]
    assert out(target, "branch", "--show-current") == "arreglar-la-luz" and (folder / "a.py").read_text() == "sin guardar\n"
    assert target in [copy.folder for copy in panel._copies(REPO)]
    pick(view, "spaces", "faro-arreglar-la-luz")
    assert visible(view) == {"open", "remove"}
    said = answer(monkeypatch)
    view._act("remove")
    qtbot.waitUntil(lambda: not Path(target).exists(), timeout=8000)
    settle(qtbot, panel)
    assert "La rama arreglar-la-luz se queda" in said[0] and out(folder, "rev-parse", "arreglar-la-luz")
    assert target not in [copy.folder for copy in panel._found["copies"]]


def test_branch_drawer_and_rescue(qtbot, panel, folder, monkeypatch):  # noqa: F811
    view = open_map(qtbot, panel)
    fill(monkeypatch, "isla", check=True)
    view.new_branch.click()                                       # it would start at GitHub, so choose where this folder is
    settle(qtbot, panel)
    assert "isla" not in out(folder, "branch")                    # there is no network in the test: nothing was half made
    fill(monkeypatch, "isla", check=True, start=1)
    view.new_branch.click()
    settle(qtbot, panel)
    assert out(folder, "branch", "--show-current") == "isla" and view.branch == "isla"
    (folder / "a.py").write_text("x = 3\n")
    panel.folder_touched(folder)
    settle(qtbot, panel)
    answer(monkeypatch, text="para después")
    view.keep.click()
    settle(qtbot, panel)
    assert out(folder, "status", "--porcelain") == "" and view.chips["drawer"].text() == "Cajón  1"
    pick(view, "drawer", "para después")
    view._act("restore")
    settle(qtbot, panel)
    assert (folder / "a.py").read_text() == "x = 3\n" and view.lists["drawer"].count() == 0
    git(folder, "commit", "-am", "se perdió")
    git(folder, "reset", "--hard", "HEAD~1")
    view.show_view("lost")
    settle(qtbot, panel)
    pick(view, "lost", "se perdió")
    fill(monkeypatch, "rescate")
    view._act("rescue")
    settle(qtbot, panel)
    assert out(folder, "log", "-1", "--format=%s", "rescate") == "se perdió"
    pick(view, "branches", "main")
    assert "delete" not in visible(view)


def test_map_needs_a_folder(qtbot, window):  # noqa: F811
    panel = connect(qtbot, window)
    panel.open_repo("Fixture/marea")
    settle(qtbot, panel)
    panel.repo_page.show_tab("map")
    settle(qtbot, panel)
    assert "Clona este repositorio" in panel.repo_page.notes["map"].text() and panel.repo_page.map.isHidden()
