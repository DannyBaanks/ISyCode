import asyncio
import subprocess
from pathlib import Path

import pytest

from core.github_changes import ReviewedActions, editable
from core.github_service import GitHubError
from core.github_local import LocalState
from tests.test_ui_github import folder, git, settle, window  # noqa: F401

REPO = "Fixture/faro"


def read_git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()


def test_commit_only_checked_files_and_preserve_unrelated_index(folder):
    sync = ReviewedActions(folder)
    (folder / "a.py").write_text("a = 4\n")
    (folder / "nota [1].py").write_text("b = 3\n")
    (folder / "otra.py").write_text("otra\n")
    git(folder, "add", "otra.py")
    before = read_git(folder, "rev-parse", ":otra.py")
    review = asyncio.run(sync.review(REPO, ["a.py", "nota [1].py"]))
    assert "+a = 4" in review.diff and "+b = 3" in review.diff and "otra.py" not in review.diff
    with pytest.raises(GitHubError, match="confirma"):
        asyncio.run(sync.commit_review(review, "cambio"))
    head = asyncio.run(sync.commit_review(review, "cambio", operator_approved=True))
    assert head == read_git(folder, "rev-parse", "HEAD")
    assert read_git(folder, "diff", "--cached", "--name-only") == "otra.py"
    assert read_git(folder, "rev-parse", ":otra.py") == before
    assert read_git(folder, "show", "--pretty=", "--name-only").splitlines() == ["a.py", "nota [1].py"]


def test_drift_partial_stage_and_sensitive_paths_are_refused(folder):
    sync = ReviewedActions(folder)
    (folder / "a.py").write_text("first")
    review = asyncio.run(sync.review(REPO, ["a.py"]))
    (folder / "a.py").write_text("second")
    with pytest.raises(GitHubError, match="cambiaron"):
        asyncio.run(sync.commit_review(review, "test", operator_approved=True))
    git(folder, "add", "a.py")
    (folder / "a.py").write_text("third")
    (folder / ".env").write_text("private")
    (folder / "link").symlink_to(folder / ".env")
    (folder / "bin.dat").write_bytes(b"\x00\xff")
    (folder / "latin.txt").write_bytes(b"caf\xe9")
    assert not asyncio.run(sync.changed_files())
    for name in (".git/config", ".env", "../x", "link", "bin.dat", "latin.txt", ".isycode-ide/config.yaml"):
        assert not editable(folder, name)
    with pytest.raises(GitHubError, match="cambiaron"):
        asyncio.run(sync.push_head(REPO, "wrong", review.head, operator_approved=True))


def test_reviewed_push_stops_if_the_branch_moves_after_confirmation(folder):
    sync = ReviewedActions(folder)
    head = read_git(folder, "rev-parse", "HEAD")

    async def move_then_select(_repo, _branch, push=True):
        (folder / "late.py").write_text("late\n")
        git(folder, "add", "late.py")
        git(folder, "commit", "-m", "late")
        return "origin"

    sync._remote_for = move_then_select
    with pytest.raises(GitHubError, match="cambiaron"):
        asyncio.run(sync.push_head(REPO, "feat/marea", head, operator_approved=True))
    assert not read_git(folder, "for-each-ref", "--format=%(refname)", "refs/remotes/origin/feat/marea")


def test_edit_save_review_commit_and_cancel_push(qtbot, window, monkeypatch):
    from ui.gh_views import Confirm
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QDialog
    root = Path(window.controller.working_dir)
    git(root, "init", "-b", "main")
    git(root, "config", "user.name", "Fixture")
    git(root, "config", "user.email", "test@example.invalid")
    (root / "a.py").write_text("a = 1\n")
    git(root, "add", "a.py")
    git(root, "commit", "-m", "base")
    git(root, "remote", "add", "origin", "https://github.com/Fixture/faro.git")
    panel = window.github_panel
    window.panel_bar.show_title("GitHub")
    window.controller.working_dir = root
    panel._account_verified = True
    panel._login = "Fixture"
    panel._selected_repo = REPO
    panel._selected_folder = str(root)
    panel._repos[REPO] = {"name": REPO, "folder": str(root), "branch": "main", "sha": "",
                          "description": "", "private": False, "archived": False, "fork": False,
                          "pushed": "", "stars": 0, "language": "", "color": "", "pulls": 0,
                          "issues": 0, "ci": ""}
    panel._states[str(root)] = LocalState(str(root), "main", "origin/main", 0, 0, 0, 0, 0)
    panel.service.links.add(REPO, str(root))
    panel.pages.setCurrentWidget(panel.repo_page)
    panel._show_local()
    button = panel.repo_page.local.buttons["edit"]
    assert not button.isHidden()
    button.click()
    settle(qtbot, panel)
    dialog = panel._quick_edit
    dialog.open_path("a.py")
    assert dialog.editor.current_text() == "a = 1\n"
    dialog.editor.editor.setPlainText("a = 2\n")
    dialog.editor.save_button.click()
    settle(qtbot, panel)
    assert (root / "a.py").read_text() == "a = 2\n"
    assert dialog.files.count() == 1
    dialog.files.item(0).setCheckState(Qt.CheckState.Checked)
    dialog.message.setText("manual")
    shown = []

    def answer(view):
        shown.append(view.windowTitle())
        return QDialog.DialogCode.Accepted if len(shown) == 1 else QDialog.DialogCode.Rejected

    monkeypatch.setattr(Confirm, "exec", answer)
    dialog.prepare(True)
    qtbot.waitUntil(lambda: len(shown) == 2, timeout=10000)
    settle(qtbot, panel)
    assert read_git(root, "log", "-1", "--format=%s") == "manual"
    assert shown == ["Revisar commit", "Subir commits a GitHub"]
    assert not window.gh.writes()
