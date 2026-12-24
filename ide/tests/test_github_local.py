"""Finding and moving local copies, with real Git and only the network replaced."""
import asyncio
import os
import subprocess
from pathlib import Path

import pytest

from core import github_local
from core.github_changes import ReviewedActions
from core.github_local import LocalActions, LocalCopy, LocalMap, copies_of, discover, local_state, walk
from core.github_service import GitHubError
from core.processes import ProcessOutput


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True).stdout.strip()


def make(root: Path, *remotes, branch="main"):
    root.mkdir(parents=True)
    git(root, "init", "-b", branch)
    git(root, "config", "user.email", "fixture@example.invalid")
    git(root, "config", "user.name", "Fixture")
    (root / "a.py").write_text("x = 1\n")
    git(root, "add", ".")
    git(root, "commit", "-m", "base")
    for name, url in remotes:
        git(root, "remote", "add", name, url)
    return root


@pytest.fixture(autouse=True)
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("ISYCODE_IDE_HOME", str(tmp_path / "state"))


@pytest.fixture
def projects(tmp_path):
    base = tmp_path / "Development"
    make(base / "faro", ("origin", "https://github.com/Fixture/faro.git"), ("backup", "git@github.com:Other/faro.git"))
    make(base / "faro" / "anidado", ("origin", "https://github.com/Fixture/anidado"))
    make(base / "gitlab", ("origin", "https://gitlab.com/Fixture/gitlab.git"))
    make(base / "secreto", ("origin", "https://user:token@github.com/Fixture/secreto.git"))
    make(base / "node_modules" / "paquete", ("origin", "https://github.com/Fixture/paquete.git"))
    make(base / ".oculto" / "repo", ("origin", "https://github.com/Fixture/oculto.git"))
    outside = make(tmp_path / "fuera", ("origin", "https://github.com/Fixture/fuera.git"))
    (base / "enlace").symlink_to(outside)
    git(base / "faro", "worktree", "add", "-b", "otra", str(base / "faro-otra"))
    return base


def test_discovery_stays_in_the_allowed_folder_and_keeps_only_github(projects):
    copies, complete = asyncio.run(discover([str(projects)]))
    assert complete
    found = {Path(copy.folder).name: copy for copy in copies}
    assert set(found) == {"faro", "anidado", "faro-otra"}  # no link followed, no hidden folder, no other host, no credentials
    assert found["faro"].repo == "Fixture/faro" and found["faro"].matches("other/FARO")
    assert found["faro-otra"].worktree and not found["faro"].worktree
    assert found["faro-otra"].repo == "Fixture/faro"


def test_discovery_reads_the_config_without_its_includes(projects, tmp_path):
    extra = tmp_path / "extra.config"
    extra.write_text('[remote "origin"]\n\turl = https://github.com/Evil/otro.git\n')
    config = projects / "gitlab" / ".git" / "config"
    config.write_text(config.read_text() + f'[include]\n\tpath = {extra}\n')
    copies, _ = asyncio.run(discover([str(projects / "gitlab")]))
    assert copies == []


def test_walk_can_be_stopped_and_reports_that_it_is_partial(projects, monkeypatch):
    found, complete = walk([str(projects)], stopped=lambda: True)
    assert found == [] and not complete
    monkeypatch.setattr(github_local, "MAX_FOLDERS", 1)
    assert walk([str(projects)])[1] is False


def test_best_copy_is_the_full_checkout_with_the_name_of_the_repository():
    copies = [LocalCopy("/a/b/c/faro", (("origin", "F/faro"),)), LocalCopy("/a/faro-pr-3", (("origin", "F/faro"),), True),
              LocalCopy("/a/faro", (("origin", "F/faro"),)), LocalCopy("/a/otro", (("origin", "F/faro"),)),
              LocalCopy("/faro", (("origin", "G/faro"), ("viejo", "F/faro")))]
    assert [copy.folder for copy in copies_of("f/FARO", copies)] == ["/a/faro", "/a/b/c/faro", "/a/otro", "/a/faro-pr-3", "/faro"]


def test_permission_is_remembered_and_can_be_withdrawn(tmp_path):
    store = LocalMap()
    assert store.load() == {"roots": [], "scanned": "", "copies": []}
    copy = LocalCopy("/x/faro", (("origin", "Fixture/faro"),))
    saved = store.save(["/x"], [copy])
    assert saved["roots"] == ["/x"] and saved["copies"] == [copy]
    store.forget()
    assert store.load()["roots"] == [] and store.load()["copies"] == []
    store.path.write_text('{"roots": ["relativa"], "copies": [{"folder": "x", "remotes": [["o", "../../etc"]]}]}')
    assert store.load()["roots"] == []


def test_local_state_counts_and_does_not_touch_the_index(projects):
    root = projects / "faro"
    git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    git(root, "config", "branch.main.remote", "origin")
    git(root, "config", "branch.main.merge", "refs/heads/main")
    git(root, "mv", "a.py", "con espacio.py")
    git(root, "commit", "-m", "mueve")
    git(root, "mv", "con espacio.py", "otra vez.py")
    (root / "nuevo.py").write_text("y\n")
    index = (root / ".git" / "index").read_bytes(), (root / ".git" / "index").stat().st_mtime_ns
    state = asyncio.run(local_state(str(root)))
    assert (state.branch, state.upstream, state.ahead, state.behind) == ("main", "origin/main", 1, 0)
    assert state.changed == 1 and state.untracked == 2 and state.published  # nuevo.py and the nested checkout
    assert index == ((root / ".git" / "index").read_bytes(), (root / ".git" / "index").stat().st_mtime_ns)
    git(root, "checkout", "--detach")
    assert asyncio.run(local_state(str(root))).branch == ""
    assert asyncio.run(local_state(str(projects / "no-existe"))) is None


def test_a_push_from_a_terminal_is_recognised_without_upstream(projects):
    """The branch still follows main, as ``git switch -c x origin/main`` leaves it, and somebody else pushed it."""
    root = projects / "faro"
    git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    git(root, "switch", "-c", "feat/marea", "--track", "origin/main")

    def commit(name):
        (root / name).write_text("x\n")
        git(root, "add", name)
        git(root, "commit", "-m", name)
        return subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()

    def state(main=None):
        return asyncio.run(local_state(str(root), main))

    commit("uno.py")
    commit("dos.py")
    assert (state().ahead, state().published) == (2, False)
    git(root, "update-ref", "refs/remotes/origin/feat/marea", "HEAD")  # what ``git push origin feat/marea`` leaves
    assert (state().ahead, state().published, state().upstream) == (0, True, "origin/main")
    tip = commit("tres.py")
    assert (state().ahead, state().published) == (1, True)
    git(root, "update-ref", "refs/remotes/origin/main", "HEAD")  # main got it and the folder came up to date
    git(root, "branch", "--set-upstream-to=origin/feat/marea")
    assert (state().ahead, state().published) == (0, True)
    git(root, "branch", "--set-upstream-to=origin/main")
    git(root, "update-ref", "refs/remotes/origin/main", "HEAD~1")
    # Merged on GitHub and its branch deleted there: nothing is left to upload.
    git(root, "update-ref", "-d", "refs/remotes/origin/feat/marea")
    assert state(("main", tip)).news
    git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    assert (state().ahead, state().behind) == (0, 0)
    # The catalog can be older than the folder: that is not news.
    assert not state(("main", subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD~1"], capture_output=True, text=True).stdout.strip())).news
    # On main, commits that are only in another branch of GitHub still have to be uploaded to main.
    git(root, "switch", "main")
    git(root, "branch", "--set-upstream-to=origin/main")
    git(root, "update-ref", "refs/remotes/origin/otra", commit("cuatro.py"))
    assert state().ahead >= 1


@pytest.fixture
def actions(projects, tmp_path, monkeypatch):
    root = projects / "faro"
    bare = tmp_path / "remoto.git"
    subprocess.run(["git", "init", "--bare", "-b", "main", str(bare)], check=True, capture_output=True)
    local = LocalActions(root)
    original, seen = local._git, []

    async def network(args, **kwargs):
        args = list(args)
        if args[0] == "push":
            seen.append(args)
            done = subprocess.run(["git", "-C", str(root), "push", str(bare), args[-1]], capture_output=True)
            return ProcessOutput(done.returncode, done.stdout, done.stderr)
        if args[0] == "fetch":
            seen.append(args)
            git(root, "update-ref", args[-1].split(":")[1], "refs/heads/incoming")
            return ProcessOutput(0, b"", b"")
        return await original(args, **kwargs)

    monkeypatch.setattr(local, "_git", network)
    return root, bare, local, seen


def test_push_needs_approval_and_never_lands_on_the_branch_it_started_from(actions):
    root, bare, local, seen = actions
    git(root, "switch", "-c", "feat/luz")
    # The branch follows origin/main, as "git switch -c x origin/main" leaves it.
    git(root, "config", "branch.feat/luz.remote", "origin")
    git(root, "config", "branch.feat/luz.merge", "refs/heads/main")
    with pytest.raises(GitHubError, match="Confirma"):
        asyncio.run(local.push_branch("Fixture/faro"))
    assert seen == []
    asyncio.run(local.push_branch("Fixture/faro", operator_approved=True))
    assert seen == [["push", "--set-upstream", "origin", "refs/heads/feat/luz:refs/heads/feat/luz"]]
    assert git(bare, "for-each-ref", "--format=%(refname)") == "refs/heads/feat/luz"


def test_reviewed_push_publishes_the_approved_commit_and_tracks_it(actions):
    root, bare, local, seen = actions
    git(root, "switch", "-c", "feat/revisado")
    head = git(root, "rev-parse", "HEAD")
    reviewed = ReviewedActions(root)
    reviewed._git = local._git
    state = asyncio.run(reviewed.push_branch("Fixture/faro", operator_approved=True, expected_head=head))
    assert seen[0][-1] == f"{head}:refs/heads/feat/revisado"
    assert git(bare, "rev-parse", "refs/heads/feat/revisado") == head
    assert git(root, "config", "branch.feat/revisado.remote") == "origin"
    assert git(root, "config", "branch.feat/revisado.merge") == "refs/heads/feat/revisado"
    assert state.ahead == state.behind == 0


def test_push_that_would_need_force_is_refused(actions):
    root, bare, local, seen = actions
    asyncio.run(local.push_branch("Fixture/faro", operator_approved=True))
    remote = git(bare, "rev-parse", "main")
    git(root, "commit", "--amend", "-m", "otra historia")
    with pytest.raises(GitHubError, match="no se forzó nada"):
        asyncio.run(local.push_branch("Fixture/faro", operator_approved=True))
    assert git(bare, "rev-parse", "main") == remote
    assert not any("force" in word or word.startswith("+") for call in seen for word in call)


def test_push_checks_where_the_push_address_goes(actions):
    root, _bare, local, seen = actions
    git(root, "remote", "set-url", "--push", "origin", "https://github.com/Evil/faro.git")
    with pytest.raises(GitHubError, match="no tiene un remoto"):
        asyncio.run(local.push_branch("Fixture/faro", operator_approved=True))
    assert seen == []


def test_pull_request_opens_in_its_own_folder(actions):
    root, _bare, local, seen = actions
    git(root, "switch", "-c", "incoming")
    (root / "pr.py").write_text("pr\n")
    git(root, "add", "pr.py")
    git(root, "commit", "-m", "del PR")
    git(root, "switch", "main")
    (root / "a.py").write_text("sin guardar\n")
    with pytest.raises(GitHubError, match="Confirma"):
        asyncio.run(local.pull_copy("Fixture/faro", 7))
    folder = Path(asyncio.run(local.pull_copy("Fixture/faro", 7, operator_approved=True)))
    assert folder == root.parent / "faro-pr-7" and (folder / "pr.py").exists()
    assert git(folder, "branch", "--show-current") == "pr-7"
    assert git(root, "branch", "--show-current") == "main" and (root / "a.py").read_text() == "sin guardar\n"
    assert seen[0][-2:] == ["https://github.com/Fixture/faro.git", "+refs/pull/7/head:refs/isycode/pr/7"]
    # A second time opens the same folder, and a branch with work of the user is never moved.
    assert asyncio.run(local.pull_copy("Fixture/faro", 7, operator_approved=True)) == str(folder)
    git(root, "branch", "pr-8")
    before = git(root, "rev-parse", "pr-8")
    other = Path(asyncio.run(local.pull_copy("Fixture/faro", 8, operator_approved=True)))
    assert git(root, "rev-parse", "pr-8") == before and git(other, "branch", "--show-current") == ""


def test_clone_leaves_nothing_behind_when_it_fails(tmp_path, monkeypatch):
    fake = tmp_path / "bin" / "gh"
    fake.parent.mkdir()
    fake.write_text('#!/bin/sh\nmkdir -p "$4" && echo parcial > "$4/x"\nexit "${GH_FALLA:-0}"\n')
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake.parent}{os.pathsep}{os.environ['PATH']}")
    parent = tmp_path / "proyectos"
    parent.mkdir()
    with pytest.raises(GitHubError, match="Confirma"):
        asyncio.run(github_local.clone("Fixture/faro", str(parent)))
    monkeypatch.setenv("GH_FALLA", "1")
    with pytest.raises(GitHubError, match="rechazó el clon"):
        asyncio.run(github_local.clone("Fixture/faro", str(parent), operator_approved=True))
    assert list(parent.iterdir()) == []
    monkeypatch.setenv("GH_FALLA", "0")
    assert asyncio.run(github_local.clone("Fixture/faro", str(parent), operator_approved=True)) == str(parent / "faro")
    assert [path.name for path in parent.iterdir()] == ["faro"]
    with pytest.raises(GitHubError, match="Ya existe"):
        asyncio.run(github_local.clone("Fixture/faro", str(parent), operator_approved=True))


def test_news_are_known_without_a_fetch_and_fetching_moves_only_the_remote_reference(actions):
    root, _bare, local, seen = actions
    git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    head = git(root, "rev-parse", "HEAD")
    assert not asyncio.run(local_state(str(root), ("main", head))).news
    git(root, "switch", "-c", "incoming")
    git(root, "commit", "--allow-empty", "-m", "nuevo en GitHub")
    new = git(root, "rev-parse", "HEAD")
    git(root, "switch", "main")
    (root / "a.py").write_text("sin guardar\n")
    assert asyncio.run(local_state(str(root), ("main", new))).news
    assert not asyncio.run(local_state(str(root), ("otra", new))).news  # a branch this folder never had
    asyncio.run(local.fetch_branch("Fixture/faro", "main"))
    assert seen[-1][-1] == "+refs/heads/main:refs/remotes/origin/main" and "--no-write-fetch-head" in seen[-1]
    assert not asyncio.run(local_state(str(root), ("main", new))).news
    assert git(root, "rev-parse", "main") == head and (root / "a.py").read_text() == "sin guardar\n"
    with pytest.raises(GitHubError):
        asyncio.run(local.fetch_branch("Fixture/faro", "../../heads/main"))
