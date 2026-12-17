"""Git status/diff/commit behind Authority, GitBoundary and approval; hostile repos refused."""
import json
import os
import subprocess
from pathlib import Path

import pytest

from isycode.action_audit import ActionAuditJournal
from isycode.action_runtime import ProductActionGate
from isycode.approvals import ActionApprovalStore
from isycode.git_owner import GitOwner, git_executable
from isycode.security import ActionRequest
from isycode.workspace_authority import WorkspaceAuthority

pytestmark = pytest.mark.skipif(git_executable() is None, reason="git is not installed")


def _git(root, *args):
    env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "HOME": str(root.parent)}
    return subprocess.run(["git", *args], cwd=root, env=env, check=True,
                          capture_output=True, text=True).stdout


@pytest.fixture
def repo(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".gitconfig").write_text("[user]\n\tname = Test\n\temail = test@example.com\n")
    root = tmp_path / "project"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    (root / "app.py").write_text("x = 1\n")
    (root / ".env").write_text("TOKEN=secret\n")
    _git(root, "add", "app.py", ".env")
    _git(root, "commit", "-q", "-m", "init")
    authority = WorkspaceAuthority(root, state_directory=tmp_path / "state" / "authority")
    approvals = ActionApprovalStore()
    return GitOwner(root, authority, approvals), authority, approvals, root.resolve()


def _grant(authority, *actions):
    for action in actions:
        authority.set_grant(action, enabled=True)


def test_nothing_runs_without_a_grant(repo):
    owner, *_ = repo
    assert owner.status().decision == "DENY"
    assert owner.diff().decision == "DENY"


def test_status_and_diff_hide_sensitive_files(repo):
    owner, authority, _, root = repo
    _grant(authority, "git.status", "git.diff")
    (root / "app.py").write_text("x = 2\n")
    (root / ".env").write_text("TOKEN=rotated\n")
    (root / "new.py").write_text("y = 1\n")
    status = json.loads(owner.status().text)
    assert status["branch"].startswith("main")
    assert {(e["status"], e["path"]) for e in status["changes"]} == {(" M", "app.py"), ("??", "new.py")}
    diff = owner.diff()
    assert diff.decision == "ALLOW" and "+x = 2" in json.loads(diff.text)["diff"]
    assert "TOKEN" not in diff.text
    assert owner.diff(".env").decision == "DENY"
    assert ActionAuditJournal(root).verify().receipts == 2


def test_status_pagination_is_bounded_complete_and_rejects_stale_cursors(repo):
    owner, authority, _, root = repo
    _grant(authority, "git.status")
    paths = {f"{i:04}-{'á' * 90}.txt" for i in range(1200)}
    for path in paths:
        (root / path).touch()
    cursor, seen = None, []
    while True:
        result = owner.status(cursor)
        assert result.decision == "ALLOW", result.reason
        assert len(result.text.encode()) <= 8192
        page = json.loads(result.text)
        assert page["total_changes"] == len(paths) and not page["clean"]
        assert 0 < len(page["changes"]) <= 80
        seen.extend(entry["path"] for entry in page["changes"])
        if not page["next_cursor"]:
            break
        assert len(seen) < len(paths)
        cursor = page["next_cursor"]
    assert len(seen) == len(paths) and set(seen) == paths
    (root / "another.txt").touch()
    assert "stale" in owner.status(cursor).reason
    assert owner.status(1).decision == "ERROR"


def test_is_path_tracked_is_bound_to_git_status_and_only_checks_isycode(repo):
    owner, authority, _, root = repo
    assert owner.is_path_tracked(".isycode").decision == "DENY"
    _grant(authority, "git.status")
    result = owner.is_path_tracked(".isycode")
    assert result.decision == "ALLOW" and json.loads(result.text)["tracked"] is False
    assert owner.is_path_tracked(".env").decision == "DENY"

    (root / ".isycode").mkdir()
    (root / ".isycode" / "config.json").write_text('{"version":1}\n')
    _git(root, "add", ".isycode/config.json")
    _git(root, "commit", "-q", "-m", "track config")
    tracked = owner.is_path_tracked(".isycode")
    assert tracked.decision == "ALLOW"
    assert json.loads(tracked.text)["tracked_paths"] == [".isycode/config.json"]


def test_classic_mode_reads_git_and_commits_only_after_exact_approval(repo):
    owner, authority, approvals, root = repo
    authority.set_mode("classic")
    (root / "app.py").write_text("x = 3\n")
    assert owner.status().decision == "ALLOW"
    preview = owner.preview_commit("change")
    assert owner.commit(preview, None).decision == "DENY"
    outcome = owner.commit(preview, approvals.issue(preview.request))
    assert outcome.decision == "ALLOW"
    assert _git(root, "log", "-1", "--format=%s").strip() == "change"


def test_commit_needs_approval_and_commits_exactly_the_reviewed_files(repo):
    owner, authority, approvals, root = repo
    _grant(authority, "git.commit")
    (root / "app.py").write_text("x = 2\n")
    (root / "new.py").write_text("y = 1\n")
    (root / ".env").write_text("TOKEN=rotated\n")
    preview = owner.preview_commit("Update app")
    assert preview.paths == ("app.py", "new.py")
    assert "+y = 1" in preview.diff and "TOKEN" not in preview.diff
    assert owner.commit(preview, None).decision == "DENY"
    outcome = owner.commit(preview, approvals.issue(preview.request))
    assert outcome.decision == "ALLOW"
    assert _git(root, "log", "-1", "--format=%s").strip() == "Update app"
    assert _git(root, "rev-parse", "HEAD^{tree}").strip() == preview.tree
    assert _git(root, "show", "--name-only", "--format=", "HEAD").split() == ["app.py", "new.py"]
    assert _git(root, "diff", "--cached", "--name-only").strip() == ""
    assert " M .env" in _git(root, "status", "--porcelain")


def test_a_change_after_review_is_not_committed(repo):
    owner, authority, approvals, root = repo
    _grant(authority, "git.commit")
    (root / "app.py").write_text("x = 2\n")
    preview = owner.preview_commit("Update app")
    (root / "app.py").write_text("x = 99\n")
    outcome = owner.commit(preview, approvals.issue(preview.request))
    assert outcome.decision == "DENY" and "changed after review" in outcome.reason
    assert _git(root, "log", "--format=%s").split() == ["init"]


def test_a_change_during_authorization_is_not_committed(repo, monkeypatch):
    owner, authority, approvals, root = repo
    _grant(authority, "git.commit")
    (root / "app.py").write_text("x = 2\n")
    preview = owner.preview_commit("Update app")
    authorize = owner._authorize

    def authorize_then_change(request, approval=None):
        reason = authorize(request, approval)
        if reason is None:
            (root / "app.py").write_text("x = 99\n")
        return reason

    monkeypatch.setattr(owner, "_authorize", authorize_then_change)
    outcome = owner.commit(preview, approvals.issue(preview.request))
    assert outcome.decision == "DENY" and "changed after review" in outcome.reason
    assert _git(root, "log", "--format=%s").split() == ["init"]


def test_a_concurrent_ref_update_is_not_overwritten(repo, monkeypatch):
    owner, authority, approvals, root = repo
    _grant(authority, "git.commit")
    (root / "app.py").write_text("x = 2\n")
    preview = owner.preview_commit("Update app")
    run_git = owner._git
    concurrent = None

    def update_ref_after_commit_tree(*args, **kwargs):
        nonlocal concurrent
        result = run_git(*args, **kwargs)
        if args[0] == "commit-tree" and concurrent is None:
            old_tree, _ = run_git("rev-parse", f"{preview.parent}^{{tree}}")
            concurrent, _ = run_git("commit-tree", old_tree.strip(), "-p", preview.parent,
                                    "-m", "concurrent commit")
            concurrent = concurrent.strip()
            run_git("update-ref", preview.ref, concurrent, preview.parent)
        return result

    monkeypatch.setattr(owner, "_git", update_ref_after_commit_tree)
    outcome = owner.commit(preview, approvals.issue(preview.request))
    assert outcome.decision == "ERROR"
    assert _git(root, "rev-parse", "HEAD").strip() == concurrent


def test_hooks_never_run_on_commit(repo):
    owner, authority, approvals, root = repo
    _grant(authority, "git.commit")
    marker = root.parent / "hook-ran"
    for hook in ("pre-commit", "commit-msg", "post-commit"):
        path = root / ".git" / "hooks" / hook
        path.write_text(f"#!/bin/sh\ntouch {marker}\n")
        path.chmod(0o755)
    (root / "app.py").write_text("x = 2\n")
    preview = owner.preview_commit("Update")
    assert owner.commit(preview, approvals.issue(preview.request)).decision == "ALLOW"
    assert not marker.exists()


@pytest.mark.parametrize("key, value", [
    ("core.fsmonitor", "touch /tmp/isycode-pwned"),
    ("core.pager", "sh"),
    ("filter.evil.clean", "sh -c id"),
    ("diff.evil.textconv", "sh"),
    ("include.path", "/tmp/other"),
    ("core.hooksPath", "/tmp/hooks"),
    ("credential.helper", "store"),
])
def test_repositories_that_configure_programs_are_refused(repo, key, value):
    owner, authority, _, root = repo
    _grant(authority, "git.status", "git.diff", "git.commit")
    _git(root, "config", key, value)
    outcome = owner.status()
    assert outcome.decision == "DENY" and "programs git would run" in outcome.reason
    with pytest.raises(ValueError):
        owner.preview_commit("x", ["app.py"])


def test_worktree_links_and_missing_repositories_are_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    root = tmp_path / "plain"
    root.mkdir()
    authority = WorkspaceAuthority(root, state_directory=tmp_path / "state" / "authority")
    _grant(authority, "git.status")
    owner = GitOwner(root, authority)
    assert "not a git repository" in owner.status().reason
    (root / ".git").write_text("gitdir: /elsewhere\n")
    outcome = owner.status()
    assert outcome.decision == "DENY"
    assert "worktree link" in outcome.reason


@pytest.mark.parametrize("paths", [[".env"], ["../x"], ["missing.py"], []])
def test_commit_paths_must_be_changed_non_sensitive_files(repo, paths):
    owner, authority, _, root = repo
    (root / ".env").write_text("TOKEN=rotated\n")
    with pytest.raises(ValueError):
        owner.preview_commit("x", paths)


@pytest.mark.parametrize("change", [
    {"git": "/tmp/git"}, {"message": ""}, {"paths": (".env",)}, {"paths": ()},
    {"diff_sha256": "x"}, {"tree": "x"}, {"parent": "x"}, {"ref": "refs/tags/x"},
    {"extra": 1},
])
def test_boundary_rejects_forged_commit_requests(repo, change):
    owner, authority, approvals, root = repo
    _grant(authority, "git.commit")
    (root / "app.py").write_text("x = 2\n")
    preview = owner.preview_commit("Update")
    params = {**dict(preview.request.parameters), **change}
    request = ActionRequest("git.commit", root, str(root), params, execution_owner="workspace_git")
    gate = ProductActionGate(root, authority, owner_id="workspace_git")
    _, decision = gate.authorize(request, approvals=approvals, approval=approvals.issue(request))
    assert not decision.allowed


def test_commit_screen_rejects_by_default(repo):
    import asyncio

    from textual.app import App
    from isycode.tui import CommitApprovalScreen

    owner, _, _, root = repo
    (root / "app.py").write_text("x = 2\n")
    preview = owner.preview_commit("Update")
    results = []

    class Host(App):
        def on_mount(self):
            self.push_screen(CommitApprovalScreen(preview), results.append)

    async def scenario(action):
        async with Host().run_test() as pilot:
            await pilot.pause()
            await action(pilot)
            await pilot.pause()

    asyncio.run(scenario(lambda pilot: pilot.press("escape")))
    asyncio.run(scenario(lambda pilot: pilot.press("enter")))
    asyncio.run(scenario(lambda pilot: pilot.click("#commit-approval-apply")))
    assert results == [False, False, True]


def test_worktree_config_is_allowed_but_its_file_is_still_checked(repo):
    owner, authority, _, root = repo
    _grant(authority, "git.status")
    _git(root, "config", "extensions.worktreeConfig", "true")
    assert owner.status().decision == "ALLOW"
    (root / ".git" / "config.worktree").write_text("[core]\n\tfsmonitor = touch /tmp/x\n")
    outcome = owner.status()
    assert outcome.decision == "DENY" and "core.fsmonitor" in outcome.reason


def test_multi_repository_parent_workspace_lists_sorted_children_over_128(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".gitconfig").write_text("[user]\n\tname = Test\n\temail = test@example.com\n")
    workspace = tmp_path / "multi_ws"
    workspace.mkdir()
    for i in range(135):
        child = workspace / f"repo_{i:03d}"
        (child / ".git").mkdir(parents=True)
    authority = WorkspaceAuthority(workspace, state_directory=tmp_path / "state" / "authority")
    _grant(authority, "git.status")
    outcome = GitOwner(workspace, authority).status()
    assert outcome.decision == "DENY"
    assert "multiple repositories found: repo_000, repo_001" in outcome.reason


def test_diff_pages_fit_json_and_reassemble_without_losing_long_lines(repo):
    owner, authority, _, root = repo
    _grant(authority, "git.diff")
    target = root / "app.py"
    # Bytes, not write_text: Windows would encode with cp1252 and write CRLF.
    target.write_bytes(((('a = "😀"\t\n' * 900) + "長" * 6000 + "\n")).encode("utf-8"))
    first = owner.diff("app.py")
    assert len(first.text.encode()) <= 8192
    page = json.loads(first.text)
    cursor = page["next_cursor"]
    assert cursor and page["truncated"] and not page["source_truncated"]
    parts = [page["diff"]]
    while page["next_cursor"]:
        result = owner.diff("app.py", cursor=page["next_cursor"])
        assert len(result.text.encode()) <= 8192
        page = json.loads(result.text)
        assert page["diff"].startswith("diff --git a/app.py b/app.py\n@@ continuation ")
        parts.append(page["diff"][page["prefix_chars"]:])
        assert parts[-1]
    assert not page["truncated"]
    assert "".join(parts) == json.loads(owner.diff("app.py", paginate=False).text)["diff"]
    assert owner.diff(".", cursor=cursor).decision == "ERROR"
    assert owner.diff("app.py", staged=True, cursor=cursor).decision == "ERROR"
    assert owner.diff("app.py", cursor=1).decision == "ERROR"
    target.write_text("changed\n")
    assert "stale" in owner.diff("app.py", cursor=cursor).reason


@pytest.mark.parametrize("setting,expected", [("1", 1), ("60", 60), ("120", 120),
                                              ("121", 10), ("0", 10), ("bad", 10)])
def test_status_timeout_is_bounded_and_local(monkeypatch, setting, expected):
    from isycode.git_owner import _status_timeout
    monkeypatch.setenv("ISYCODE_GIT_STATUS_TIMEOUT_S", setting)
    assert _status_timeout() == expected


def test_source_truncation_is_distinct_from_paging(repo, monkeypatch):
    owner, authority, _, root = repo
    _grant(authority, "git.diff")
    monkeypatch.setattr("isycode.git_owner.MAX_GIT_OUTPUT", 12000)
    (root / "app.py").write_bytes(b"abc\n" * 12000)  # LF on every platform
    page = json.loads(owner.diff().text)
    assert page["source_truncated"] and page["next_cursor"]
    last = json.loads(owner.diff(cursor=page["next_cursor"]).text)
    assert last["source_truncated"] and last["truncated"] and last["next_cursor"] is None


def test_slow_status_respects_config_and_reports_partial_staged_data(repo, monkeypatch):
    from isycode.tool_results import model_result

    owner, authority, _, root = repo
    _grant(authority, "git.status")
    (root / "app.py").write_text("x = 2\n")
    _git(root, "add", "app.py")
    (root / "untracked.py").write_text("extra\n")
    monkeypatch.setenv("ISYCODE_GIT_STATUS_TIMEOUT_S", "17")
    original = subprocess.run
    timeouts = []

    def slow_status(argv, **kwargs):
        if "--untracked-files=normal" in argv:
            timeouts.append(kwargs["timeout"])
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
        return original(argv, **kwargs)

    monkeypatch.setattr(subprocess, "run", slow_status)
    outcome = owner.status()
    assert timeouts == [17]
    assert outcome.decision == "ALLOW" and outcome.receipt
    result = json.loads(model_result("git_status", outcome.text))
    assert result["status"] == "partial" and result["ok"] and result["error"] is None
    assert result["data"]["clean"] is None and result["data"]["scope"] == "staged_only"
    assert result["data"]["changes"] == [{"path": "app.py", "status": "M "}]


def test_diff_pages_preserve_small_hunks_and_file_boundaries(repo):
    owner, authority, _, root = repo
    _grant(authority, "git.diff")
    lines = [f"{i:04} " + "z" * 110 + "\n" for i in range(200)]
    for name in ("app.py", "other.py"):
        (root / name).write_text("".join(lines))
    _git(root, "add", "app.py", "other.py")
    for name in ("app.py", "other.py"):
        (root / name).write_text("".join("changed\n" if i % 12 == 0 else s
                                         for i, s in enumerate(lines)))
    cursor, parts = None, []
    while True:
        result = owner.diff(cursor=cursor)
        assert len(result.text.encode()) <= 8192
        page = json.loads(result.text)
        assert page["diff"].startswith("diff --git ")
        assert "@@ continuation" not in page["diff"]
        assert "\n--- a/" in page["diff"] and "\n+++ b/" in page["diff"]
        raw = page["diff"][page["prefix_chars"]:]
        assert raw.startswith(("diff --git ", "@@ -"))
        parts.append(raw)
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert len(parts) > 2
    assert "".join(parts) == json.loads(owner.diff(paginate=False).text)["diff"]


def test_diff_continuation_tracks_both_sides_and_long_line_columns():
    from isycode.git_owner import _diff_prefix

    text = "diff --git a/app b/app\n@@ -8,3 +9,2 @@\n one\n-two\n-three\n+replacement\n"
    assert "old=10 new=10 column=1" in _diff_prefix(text, text.index("-three"))
    assert "old=11 new=10 column=4" in _diff_prefix(text, text.index("+replacement") + 3)
