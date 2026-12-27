import asyncio
import subprocess
from pathlib import Path

import pytest
from PySide6.QtCore import Qt

from core import commit_names
from core.github_changes import ReviewedActions, editable
from core.github_service import GitHubError
from core.github_local import LocalState
from tests.test_ui_github import connect, folder, git, settle, window  # noqa: F401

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
    buttons = panel.repo_page.local.buttons
    assert not buttons["edit"].isHidden() and buttons["commit"].isHidden()     # nothing changed yet
    buttons["edit"].click()
    settle(qtbot, panel)
    dialog = panel._quick_edit
    dialog.open_path("a.py")
    assert dialog.editor.current_text() == "a = 1\n"
    dialog.editor.editor.setPlainText("a = 2\n")
    dialog.editor.save_button.click()
    settle(qtbot, panel)
    assert (root / "a.py").read_text() == "a = 2\n"
    assert dialog.files.count() == 1
    dialog.commit_button.click()
    qtbot.waitUntil(lambda: not buttons["commit"].isHidden(), timeout=8000)     # the folder was read again
    if panel._commit_dialog is None:
        buttons["commit"].click()
    window_ = ready_commit(qtbot, panel)
    assert window_.message.currentText() == "Update a.py" and window_.selection() == ["a.py"]
    assert "+a = 2" in window_.view.toPlainText()
    window_.message.setEditText("manual")
    pushed = []

    async def push(_sync, repo, branch, head, *, operator_approved=False):
        pushed.append((repo, branch, head, operator_approved))
    monkeypatch.setattr(ReviewedActions, "push_head", push)
    window_.push.click()
    qtbot.waitUntil(lambda: bool(pushed), timeout=10000)
    settle(qtbot, panel)
    assert read_git(root, "log", "-1", "--format=%s") == "manual"
    assert pushed == [(REPO, "main", read_git(root, "rev-parse", "HEAD"), True)]
    assert not window.gh.writes()


def ready_commit(qtbot, panel):
    qtbot.waitUntil(lambda: panel._commit_dialog is not None and panel._commit_dialog.review is not None, timeout=8000)
    return panel._commit_dialog


def test_commit_any_folder_with_everything_ready(qtbot, window, folder, monkeypatch):
    """The folder is not the one open in the IDE. The files, the name and the destination are already there."""
    for name in ("Añade el faro", "Añade la marea", "Corrige la marea del puerto"):
        git(folder, "commit", "--allow-empty", "-m", name)
    (folder / "a.py").unlink()
    (folder / "puerto.py").write_text("def barco():\n    return 1\n")
    (folder / ".cache").mkdir()
    (folder / ".cache" / "x.txt").write_text("ruido\n")
    (folder / ".env").write_text("CLAVE=1\n")
    panel = connect(qtbot, window, [folder.parent])
    panel.open_repo(REPO)
    settle(qtbot, panel)
    buttons = panel.repo_page.local.buttons
    assert not buttons["commit"].isHidden() and buttons["edit"].isHidden()
    buttons["commit"].click()
    dialog = ready_commit(qtbot, panel)
    assert dialog.selection() == ["a.py", "puerto.py"]          # .cache waits, .env can not go
    assert ".env (puede tener datos privados)" in dialog.left_out.text()
    assert dialog.message.currentText() == "Añade puerto.py y quita a.py"
    assert "feat/marea" in dialog.note.text() and "Fixture" in dialog.note.text()
    dialog.files.item(0).setCheckState(Qt.CheckState.Unchecked)
    assert not dialog.keep.isEnabled()                          # never commit something that was not shown
    qtbot.waitUntil(lambda: dialog.review is not None, timeout=8000)
    dialog.message.setEditText("Añade el puerto")
    dialog.keep.click()
    qtbot.waitUntil(lambda: panel._commit_dialog is None, timeout=8000)
    settle(qtbot, panel)
    assert read_git(folder, "show", "--pretty=%s", "--name-status").split("\n") == ["Añade el puerto", "", "A\tpuerto.py"]
    assert read_git(folder, "status", "--porcelain").splitlines()[0] == "D a.py"
    assert not (folder / ".isycode-ide").exists()


def test_deleted_files_go_in_a_commit(folder):
    sync = ReviewedActions(folder)
    (folder / "b.py").write_text("b\n")
    git(folder, "add", "b.py")
    git(folder, "commit", "-m", "b")
    git(folder, "rm", "b.py")                 # staged
    (folder / "a.py").unlink()                # not staged
    changes, left = asyncio.run(sync.changes())
    assert changes == {"a.py": " D", "b.py": "D "} and not left
    review = asyncio.run(sync.review(REPO, list(changes)))
    asyncio.run(sync.commit_review(review, "fuera", operator_approved=True))
    assert read_git(folder, "status", "--porcelain") == ""


def test_model_names_are_asked_only_on_click(qtbot, window, folder):
    from core.agent.providers.base import CompletionResponse
    asked = []

    class Client:
        async def complete(self, messages, tools=None):
            asked.append(messages)
            return CompletionResponse('```json\n["Enciende el faro.", "Prende la luz", "x\u202ey"]\n```')

        async def close(self):
            pass

    (folder / "a.py").write_text("x = 2\n")
    panel = connect(qtbot, window, [folder.parent])
    panel.model_selection = lambda: ("prueba", "modelo-1")
    window.controller.provider_registry.get = lambda provider, model: Client()
    panel.open_repo(REPO)
    settle(qtbot, panel)
    panel.create_commit()
    dialog = ready_commit(qtbot, panel)
    assert not asked and not dialog.think.isHidden() and "modelo-1" in dialog.think.toolTip()
    dialog.message.setEditText("mi nombre")
    dialog.think.click()
    qtbot.waitUntil(lambda: dialog.message.count() > 1, timeout=8000)
    assert [dialog.message.itemText(i) for i in range(dialog.message.count())] == ["Enciende el faro", "Prende la luz", "mi nombre"]
    assert len(asked) == 1 and "+x = 2" in asked[0][1]["content"] and "base" in asked[0][1]["content"]
    dialog.message.hidePopup()
    dialog.reject()
    settle(qtbot, panel)


def test_names_follow_the_history():
    assert commit_names.suggest({"core/faro.py": " M"}, "", ["feat(ui): luz", "fix: haz", "docs: guía"]) == "chore: update faro.py"
    assert commit_names.suggest({"a.py": "??"}, "", ["IDE: añade la luz", "IDE: corrige el haz", "Prueba de la marea"]) == "IDE: añade a.py"
    diff = "diff --git a/f.py b/f.py\n--- a/f.py\n+++ b/f.py\n@@ -1,2 +1,2 @@ def refine(im):\n-a\n+b\n"
    assert commit_names.suggest({"f.py": " M"}, diff, ["Read the image", "Add the panel for it"]) == "Update refine in f.py"
    before = ["chore: a", "chore: b", "docs: c"]
    assert commit_names.suggest({"f.py": " M"}, "", ["Read the image", "Add the panel"], before) == "Update f.py"
    assert commit_names.suggest({"f.py": " M"}, "", ["Chat: la portada", "Corrige la cola"], ["Chat: a", "Chat: b", "c"]) == "Chat: actualiza f.py"
    many = {f"t/{n}.py": " M" for n in range(9)}
    assert commit_names.suggest(many, "", ["Añade el faro"]) == "Actualiza 9 archivos"
    assert commit_names.read_answer("no") == [] and commit_names.suggest({}, "", []) == ""


@pytest.fixture(scope="session")
def qapp():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def test_commit_dialog_refusal_stays_visible_after_refresh(qapp, folder):
    """A refused commit used to look like a dead button: fail() wrote the
    reason and the refresh that follows erased it within moments."""
    from ui.gh_commit import CommitDialog
    (folder / "a.py").write_text("x = 2\n")
    sync = ReviewedActions(str(folder))
    review = asyncio.run(sync.review(REPO, ["a.py"]))
    dialog = CommitDialog(REPO, str(folder), who="Fixture")
    dialog.show_changes({"a.py": " M"}, {}, ["a.py"])
    dialog.show_review(review, "cambio")
    dialog.set_busy(True, "Creando el commit…")
    dialog.fail("Git no pudo bloquear el índice (index.lock).")
    dialog.ask_review()                       # refused() refreshes the files
    assert "index.lock" in dialog.note.text()
    dialog.show_review(review, "cambio")      # and the fresh review lands
    assert "index.lock" in dialog.note.text()
    assert dialog.keep.isEnabled()            # retrying is still possible
    dialog._accept(False)                     # a retry clears the refusal
    assert dialog._failure == ""


def test_stale_index_lock_is_named_with_its_age(folder):
    import os, time
    (folder / "a.py").write_text("x = 2\n")
    sync = ReviewedActions(str(folder))
    review = asyncio.run(sync.review(REPO, ["a.py"]))
    lock = folder / ".git" / "index.lock"
    lock.write_text("")
    old = time.time() - 8 * 3600
    os.utime(lock, (old, old))
    with pytest.raises(GitHubError, match="index.lock") as caught:
        asyncio.run(sync.commit_review(review, "cambio", operator_approved=True))
    assert "480 min" in str(caught.value) and "borrar .git/index.lock" in str(caught.value)
    assert lock.exists()                      # never deleted behind the person
