"""Exercise the actual tool router without a provider or shell permission prompts."""

import json
import os

import pytest

from isycode.flow_folders import GIT, FlowFolderAuthority
from isycode.git_owner import GitOwner
from isycode.tui import TUIApp
from isycode.workspace_authority import WorkspaceAuthority
from test_daily_tui import configure
from test_flow_commit import _git
from test_flow_permissions import command, enable


def _ran_in(output: str, folder) -> bool:
    """True when the host execution report names `folder` as its working directory.

    `pwd` is not portable (Git for Windows prints ``/c/Users/...``) and JSON
    escapes the backslashes of a Windows path, so the report's own ``cwd`` field
    is compared after normalising both sides for the running platform.
    """
    report = json.loads(output)
    return report.get("exit_code") == 0 and (
        os.path.normcase(os.path.normpath(report.get("cwd") or ""))
        == os.path.normcase(os.path.normpath(str(folder)))
    )


@pytest.mark.asyncio
async def test_host_flow_targets_other_folders_without_switching_projects(tmp_path, monkeypatch):
    root = configure(tmp_path, monkeypatch)
    authority = WorkspaceAuthority(root)
    other = tmp_path / "Other Repo"
    other.mkdir()
    (other / "demo.txt").write_text("before\n")
    _git(other, "init", "-q")
    _git(other, "config", "user.name", "tester")
    _git(other, "config", "user.email", "test@example.com")
    _git(other, "add", "demo.txt")
    _git(other, "commit", "-qm", "first")
    (other / "demo.txt").write_text("after\n")
    app = TUIApp()
    async with app.run_test(size=(145, 40)) as pilot:
        await app.wait_for_ready(timeout=30)
        authority.set_mode("flow")

        async def unexpected(screen):
            pytest.fail(type(screen).__name__)

        app._await_screen = unexpected

        async def call(name, **args):
            _, text = await app._dispatch_chat_tool_impl(
                {"id": name, "function": {"name": name, "arguments": json.dumps(args)}}
            )
            return text

        for path in (str(other), "../Other Repo"):
            result = json.loads(await call("git_status", repository=path))
            assert result.get("repository") == str(other), result
            assert result["changes"] == [{"path": "demo.txt", "status": " M"}]
            assert "+after" in json.loads(await call("git_diff", repository=path))["diff"]
            assert "demo.txt" in await call("workspace_list", folder=path)
            assert "after" in await call("workspace_read", folder=path, path="demo.txt")
            assert "after" in await call(
                "workspace_pack", folder=path, paths=["demo.txt"], token_budget=500
            )
            assert _ran_in(await call("workspace_run", folder=path, argv=["pwd"]), other)
        assert not WorkspaceAuthority(other).policy_path.exists()
        app._folder_store().add("other", str(other), editable=True)
        original = WorkspaceAuthority(other).policy_path.read_bytes()
        assert json.loads(await call("git_status", repository="other"))["repository"] == str(other)
        assert _ran_in(await call("workspace_run", folder="other", argv=["pwd"]), other)
        assert "after" in await call("workspace_grep", folder="other", query="after")
        edited = json.loads(
            await call(
                "workspace_edit", folder="other", path="demo.txt", old_text="after", new_text="v2"
            )
        )
        assert edited.get("status") == "written", edited
        app._await_screen = enable
        await command(app, "/permissions on")
        assert app._flow_full_access()
        app._await_screen = unexpected
        await command(app, "/permissions on")
        assert _ran_in(await call("workspace_run", folder="other", argv=["pwd"]), other)
        assert "v2" in await call("workspace_read", folder="other", path="demo.txt")
        result = json.loads(
            await call(
                "workspace_edit_pack",
                folder="other",
                edits=[
                    {"path": "demo.txt", "content": "final\n"},
                    {"path": "two.txt", "content": "second\n"},
                ],
            )
        )
        assert result.get("status") == "written" and result["undoable"] is False, result
        assert (other / "demo.txt").read_text() == "final\n"
        result = json.loads(
            await call("git_commit", repository="other", paths=["demo.txt"], message="local")
        )
        assert result.get("commit"), result
        assert WorkspaceAuthority(other).policy_path.read_bytes() == original
        assert not (root / "demo.txt").exists()
        assert "error" in json.loads(await call("git_status", repository="absent"))
        authority.set_mode("classic")
        assert "error" in json.loads(await call("git_status", repository=str(other)))
        assert "error" in json.loads(await call("workspace_run", folder=str(other), argv=["pwd"]))
        await pilot.pause()


def test_flow_scope_revocation_and_worker_isolation(tmp_path, monkeypatch):
    root = configure(tmp_path, monkeypatch)
    origin = WorkspaceAuthority(root)
    other = tmp_path / "sibling"
    other.mkdir()
    _git(other, "init", "-q")
    for mode in ("classic", "security"):
        origin.set_mode(mode)
        with pytest.raises(ValueError):
            FlowFolderAuthority(origin, str(other), GIT)
    origin.set_mode("flow")
    with pytest.raises(ValueError):
        FlowFolderAuthority(
            WorkspaceAuthority(root, ishyp_role="fix", ishyp_flow=True), str(other), GIT
        )
    target = FlowFolderAuthority(origin, str(other), GIT)
    git = GitOwner(other, target, repository=".")
    assert git.status().decision == "ALLOW"
    origin.set_mode("classic")
    assert git.status().decision == "DENY"
    origin.set_mode("flow")
    WorkspaceAuthority(other).set_grant("git.status", enabled=False)
    assert git.status().decision == "DENY"


def test_timeout_is_staged_only_never_clean(tmp_path, monkeypatch):
    import subprocess

    root = configure(tmp_path, monkeypatch)
    _git(root, "init", "-q")
    (root / "index.txt").write_text("staged")
    (root / "untracked").write_text("not staged")
    _git(root, "add", "index.txt")
    owner = GitOwner(root, WorkspaceAuthority(root))

    def timeout(*, grouped):
        assert grouped
        raise subprocess.TimeoutExpired("git status", 10)

    monkeypatch.setattr(owner, "_status_entries", timeout)
    result = json.loads(owner.status().text)
    assert result["partial"] and result["scope"] == "staged_only"
    assert result["clean"] is None and result["changes"] == [{"path": "index.txt", "status": "A "}]


@pytest.mark.asyncio
async def test_noninteractive_flow_folder_and_git_schema(tmp_path, monkeypatch):
    from io import StringIO

    from isycode.headless import _dispatch_async, available_tools

    root = configure(tmp_path, monkeypatch)
    other = tmp_path / "Outside"
    other.mkdir()
    _git(other, "init", "-q")
    (other / "sample.txt").write_text("untracked text")
    authority = WorkspaceAuthority(root)
    authority.set_mode("flow")
    tools = {
        t["function"]["name"]: t["function"]["parameters"]["properties"]
        for t in available_tools(root, authority, flow=True)
    }
    assert "folder" in tools["workspace_read"] and "repository" in tools["git_diff"]
    for name, args, expected in [
        ("git_status", {"repository": str(other)}, "sample.txt"),
        ("workspace_read", {"folder": str(other), "path": "sample.txt"}, "untracked text"),
        ("git_diff", {"repository": str(other)}, '"diff"'),
    ]:
        call = {"id": "test", "function": {"name": name, "arguments": json.dumps(args)}}
        _, out = await _dispatch_async(root, authority, call, StringIO(), flow=True)
        assert expected in out, out
