import asyncio
import subprocess
from pathlib import Path

import pytest

from core.git_map import Commit, GitMap, lay_out, safe_name
from core.github_service import GitHubError
from tests.test_ui_github import folder, git  # noqa: F401


def out(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()


def commit(root, name, text, message):
    (root / name).write_text(text)
    git(root, "add", name)
    git(root, "commit", "-m", message)
    return out(root, "rev-parse", "HEAD")


def run(call):
    return asyncio.run(call)


def test_lanes_follow_each_branch():
    rows = [Commit("m", ("b", "f"), "", "", ""), Commit("f", ("a",), "", "", ""), Commit("b", ("a",), "", "", ""), Commit("a", (), "", "", "")]
    assert lay_out(rows) == 2
    assert [row.lane for row in rows] == [0, 1, 0, 0]
    assert sorted(line[:2] for line in rows[0].lines) == [(0, 0), (0, 1)]       # the merge opens a second lane
    assert (0, 0) in [line[:2] for line in rows[1].lines] and (1, 1) in [line[:2] for line in rows[1].lines]
    assert [line[:2] for line in rows[3].lines] == []
    assert rows[0].color == rows[2].color != rows[1].color
    assert lay_out([]) == 0


def test_safe_names():
    assert safe_name("  Arreglar el faro: niño ") == "arreglar-el-faro-nino" and safe_name("fix/ABC-1") == "fix/ABC-1"
    assert safe_name("feat//la..luz.lock/") == "feat/la.luz" and safe_name("--x") == "x" and safe_name("¿?") == ""


def test_picture_of_branches_spaces_and_clashes(folder):
    git(folder, "switch", "main")
    commit(folder, "a.py", "x = 9\n", "main")
    git(folder, "switch", "feat/marea")
    commit(folder, "a.py", "x = 5\n", "marea")
    git(folder, "branch", "limpia", "main")
    before = out(folder, "for-each-ref")
    tree = GitMap(folder)
    picture = run(tree.picture("main"))
    assert picture.trunk == "refs/heads/main" and not picture.more
    marea = next(branch for branch in picture.branches if branch.name == "feat/marea")
    assert (marea.ahead, marea.behind, marea.current, marea.folder) == (1, 1, True, str(folder))
    assert [ref for item in picture.commits for ref in item.refs if ref[1] == "head"] == [("feat/marea", "head")]
    assert len(picture.commits) == 3 and picture.spaces[0].main and picture.spaces[0].dirty == 0
    clean = out(folder, "rev-parse", "limpia")
    assert run(tree.clashes([marea.sha, clean], picture.trunk)) == {marea.sha: ["a.py"], clean: []}
    assert out(folder, "for-each-ref") == before and out(folder, "status", "--porcelain") == ""


def test_space_from_main_leaves_this_folder_alone(folder):
    tree = GitMap(folder)
    (folder / "a.py").write_text("sin guardar\n")
    target = run(tree.place_for("feat/isla"))
    assert target == str(folder.parent / "faro-feat-isla")
    with pytest.raises(GitHubError, match="Confirma"):
        run(tree.new_space("feat/isla", "main", target))
    assert run(tree.new_space("feat/isla", "main", target, operator_approved=True)) == target
    assert (Path(target) / "a.py").read_text() == "x = 1\n" and out(target, "branch", "--show-current") == "feat/isla"
    assert out(folder, "branch", "--show-current") == "feat/marea" and (folder / "a.py").read_text() == "sin guardar\n"
    for name, where in (("feat/isla", target + "2"), ("otra", target), ("otra", str(folder / "dentro"))):
        with pytest.raises(GitHubError):
            run(tree.new_space(name, "main", where, operator_approved=True))
    run(tree.new_space("dos", "main", str(folder.parent / "ramas" / "dos"), operator_approved=True))
    run(tree.new_space("tres", "main", str(folder.parent / "ramas" / "tres"), operator_approved=True))
    assert run(tree.place_for("cuatro")) == str(folder.parent / "ramas" / "cuatro")      # where the others are


def test_a_space_goes_only_when_nothing_is_lost(folder):
    tree = GitMap(folder)
    target = str(folder.parent / "isla")
    run(tree.new_space("isla", "main", target, operator_approved=True))
    (Path(target) / "nuevo.py").write_text("1\n")
    with pytest.raises(GitHubError, match="sin guardar"):
        run(tree.remove_space(target, operator_approved=True))
    commit(Path(target), "nuevo.py", "1\n", "nuevo")
    git(Path(target), "switch", "--detach")
    alone = commit(Path(target), "nuevo.py", "2\n", "suelto")
    with pytest.raises(GitHubError, match="ninguna rama"):
        run(tree.remove_space(target, operator_approved=True))
    git(Path(target), "branch", "-f", "isla", alone)
    (Path(target) / ".git" ).exists()
    (folder / ".git" / "info" / "exclude").write_text(".venv\n")
    (Path(target) / ".venv").mkdir()
    (Path(target) / ".venv" / "x").write_text("x")
    assert run(tree.ignored(target)) == [".venv/"]
    run(tree.remove_space(target, operator_approved=True))
    assert not Path(target).exists() and out(folder, "rev-parse", "isla") == alone
    with pytest.raises(GitHubError, match="no se puede quitar"):
        run(tree.remove_space(str(folder), operator_approved=True))


def test_branches_are_never_deleted_with_commits_only_they_have(folder):
    tree = GitMap(folder)
    run(tree.new_branch("isla", "main", operator_approved=True))
    assert out(folder, "branch", "--show-current") == "feat/marea"
    run(tree.new_branch("costa", "main", switch=True, operator_approved=True))
    assert out(folder, "branch", "--show-current") == "costa"
    alone = commit(folder, "b.py", "b\n", "solo aquí")
    run(tree.switch("feat/marea", operator_approved=True))
    with pytest.raises(GitHubError, match="ningún otro lado"):
        run(tree.delete_branch("costa", alone, operator_approved=True))
    with pytest.raises(GitHubError, match="cambió"):
        run(tree.delete_branch("isla", alone, operator_approved=True))
    run(tree.delete_branch("isla", out(folder, "rev-parse", "isla"), operator_approved=True))
    assert out(folder, "for-each-ref", "--format=%(refname:short)", "refs/heads").split() == ["costa", "feat/marea", "main"]
    for bad in ("", "-x", "a b", "costa"):
        with pytest.raises(GitHubError):
            run(tree.new_branch(bad, "main", operator_approved=True))
    # Switching would lose this change, so Git refuses and it stays.
    (folder / "b.py").write_text("mío\n")
    with pytest.raises(GitHubError, match="se perderían"):
        run(tree.switch("costa", operator_approved=True))
    assert (folder / "b.py").read_text() == "mío\n"


def test_drawer_keeps_and_returns_changes(folder):
    tree = GitMap(folder)
    with pytest.raises(GitHubError, match="No había"):
        run(tree.save_away("nada", operator_approved=True))
    (folder / "a.py").write_text("x = 7\n")
    (folder / "nuevo.py").write_text("n\n")
    run(tree.save_away("la marea", operator_approved=True))
    assert out(folder, "status", "--porcelain") == ""
    saved = run(tree.drawer())
    assert [(item["title"], item["branch"]) for item in saved] == [("la marea", "feat/marea")]
    assert "+x = 7" in run(tree.show(saved[0]["sha"]))
    (folder / "a.py").write_text("otra cosa\n")
    with pytest.raises(GitHubError, match="sin guardar"):
        run(tree.bring_back(saved[0]["sha"], operator_approved=True))
    git(folder, "restore", "a.py")
    run(tree.bring_back(saved[0]["sha"], operator_approved=True))
    assert (folder / "a.py").read_text() == "x = 7\n" and (folder / "nuevo.py").exists() and not run(tree.drawer())


def test_lost_commits_come_back_in_a_branch(folder):
    tree = GitMap(folder)
    commit(folder, "b.py", "1\n", "uno")
    gone = commit(folder, "b.py", "2\n", "dos")
    git(folder, "reset", "--hard", "HEAD~2")
    (folder / "a.py").write_text("x = 7\n")
    run(tree.save_away("cajón", operator_approved=True))
    assert [(item.sha, item.title) for item in run(tree.lost())] == [(gone, "dos")]     # the tip brings the other one
    run(tree.new_branch("rescate", gone, operator_approved=True))
    assert run(tree.lost()) == [] and out(folder, "log", "--format=%s", "rescate").split("\n")[:2] == ["dos", "uno"]


def test_copy_and_undo_a_commit_or_leave_everything_as_it_was(folder):
    tree = GitMap(folder)
    git(folder, "switch", "main")
    wanted = commit(folder, "b.py", "b\n", "traer")
    clash = commit(folder, "a.py", "x = 9\n", "choca")
    git(folder, "switch", "feat/marea")
    commit(folder, "a.py", "x = 5\n", "marea")
    head = run(tree.bring_commit(wanted, operator_approved=True))
    assert (folder / "b.py").exists() and head == out(folder, "rev-parse", "HEAD")
    with pytest.raises(GitHubError, match="No se cambió nada"):
        run(tree.bring_commit(clash, operator_approved=True))
    assert out(folder, "status", "--porcelain") == "" and out(folder, "rev-parse", "HEAD") == head
    run(tree.undo_commit(head, operator_approved=True))
    assert not (folder / "b.py").exists() and out(folder, "rev-parse", "HEAD~1") == head
