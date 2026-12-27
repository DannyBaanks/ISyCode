"""Diverged branch exits and the commit lock that used to hang in silence."""
import asyncio
import fcntl
import os
import subprocess
import time
from pathlib import Path

import pytest

from core.github_local import LocalActions
from core.github_service import GitHubError
from core.ide_state import async_state_lock

REPO = "Fixture/faro"


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def diverged(tmp_path):
    """master with 1 local commit and 3 remote ones, like Club-AutotalPlay."""
    bare = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "-b", "master", str(bare)], check=True, capture_output=True)
    work = tmp_path / "work"
    subprocess.run(["git", "clone", str(bare), str(work)], check=True, capture_output=True)
    for root in (work,):
        git(root, "config", "user.email", "fixture@example.invalid")
        git(root, "config", "user.name", "Fixture")
    (work / "a.txt").write_text("base\n")
    git(work, "add", "."); git(work, "commit", "-m", "base"); git(work, "push", "origin", "master")
    other = tmp_path / "other"
    subprocess.run(["git", "clone", str(bare), str(other)], check=True, capture_output=True)
    git(other, "config", "user.email", "fixture@example.invalid")
    git(other, "config", "user.name", "Fixture")
    for i in range(3):
        (other / f"r{i}.txt").write_text(f"remoto {i}\n")
        git(other, "add", "."); git(other, "commit", "-m", f"remoto {i}")
    git(other, "push", "origin", "master")
    (work / "mio.txt").write_text("mio\n")
    git(work, "add", "."); git(work, "commit", "-m", "mi commit")
    git(work, "fetch", "origin")
    sync = LocalActions(work)

    async def no_fetch(repo, branch):
        git(work, "fetch", "origin")
    sync.fetch_branch = no_fetch

    async def remote_name(repo, branch, push=True):
        return "origin"
    sync._remote_for = remote_name
    real_git = sync._git

    async def local_git(args, **kw):
        kw.pop("network", None)  # the fixture remote is a local bare repo, not github.com
        if args and args[0] == "push":  # production forbids file transport; the fixture needs it
            done = subprocess.run(["git", "-C", str(work), *args], capture_output=True)
            return type("R", (), {"returncode": done.returncode, "stdout": done.stdout, "stderr": done.stderr})()
        return await real_git(args, **kw)
    sync._git = local_git
    return work, sync


def test_divergence_names_both_sides(diverged):
    _work, sync = diverged
    info = asyncio.run(sync.divergence(REPO))
    assert (info["ahead"], info["behind"]) == (1, 3)
    assert "mi commit" in info["mine"][0]
    assert len(info["theirs"]) == 3


def test_rebase_integrates_and_keeps_rescue(diverged):
    work, sync = diverged
    before = git(work, "rev-parse", "HEAD")
    result = asyncio.run(sync.integrate_diverged(REPO, "rebase", operator_approved=True))
    assert git(work, "rev-list", "--count", "HEAD..origin/master") == "0"
    assert git(work, "rev-parse", result["rescue"]) == before
    assert "mi commit" in git(work, "log", "--format=%s", "-1")


def test_merge_integrates(diverged):
    work, sync = diverged
    asyncio.run(sync.integrate_diverged(REPO, "merge", operator_approved=True))
    assert git(work, "rev-list", "--count", "HEAD..origin/master") == "0"
    assert len(git(work, "rev-list", "--parents", "-n", "1", "HEAD").split()) == 3


def test_publish_as_branch_leaves_master_alone(diverged):
    work, sync = diverged
    before = git(work, "rev-parse", "HEAD")
    name = asyncio.run(sync.publish_as_branch(REPO, "isycode/master-abc", operator_approved=True))
    assert git(work, "ls-remote", "origin", f"refs/heads/{name}").split()[0] == before
    assert git(work, "rev-parse", "HEAD") == before


def test_force_with_lease_refuses_stale_target(diverged):
    _work, sync = diverged
    with pytest.raises(GitHubError, match="no se forzó"):
        asyncio.run(sync.force_with_lease(REPO, "0" * 40, operator_approved=True))


def test_force_with_lease_and_rescue(diverged):
    work, sync = diverged
    info = asyncio.run(sync.divergence(REPO))
    result = asyncio.run(sync.force_with_lease(REPO, info["target"], reviewed=info, operator_approved=True))
    assert git(work, "ls-remote", "origin", "refs/heads/master").split()[0] == info["head"]
    assert git(work, "rev-parse", result["rescue"]) == info["head"]


def test_held_lock_times_out_with_a_reason(tmp_path):
    path = tmp_path / "github-commit.lock"
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    started = time.monotonic()
    with pytest.raises(TimeoutError, match="bloqueada"):
        asyncio.run(_grab(path))
    assert time.monotonic() - started < 5
    os.close(fd)


async def _grab(path: Path):
    async with async_state_lock(path, timeout=0.3):
        pass


def test_lease_sends_reviewed_sha_even_if_head_moves_after_validation(diverged, monkeypatch):
    work, sync = diverged
    reviewed = asyncio.run(sync.divergence(REPO))
    original = sync._rescue_branch

    async def move_after_rescue(branch, head):
        backup = await original(branch, head)
        git(work, "commit", "--allow-empty", "-m", "otro cambio local")
        return backup

    monkeypatch.setattr(sync, "_rescue_branch", move_after_rescue)
    asyncio.run(sync.force_with_lease(REPO, reviewed["target"], reviewed=reviewed, operator_approved=True))
    assert git(work, "rev-parse", "HEAD") != reviewed["head"]
    assert git(work, "ls-remote", "origin", "refs/heads/master").split()[0] == reviewed["head"]
