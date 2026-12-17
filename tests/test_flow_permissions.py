"""Full access is a revocable delegation to one live Flow chat."""
import asyncio
import json
import os

import pytest

from isycode.conversation_lane import open_lane
from isycode.tui import TUIApp
from isycode.tui_screens_approval import BatchApprovalScreen, ConfirmScreen, MemoryConfirmScreen
from isycode.user_defaults import UserDefaultsStore
from isycode.workspace_authority import WorkspaceAuthority
from test_daily_tui import configure
from test_flow_commit import _git


async def command(app, text="/permissions"):
    _, cmd, arg = app._plugins.route(text)
    await cmd.handler(app, arg)


async def enable(screen):
    assert isinstance(screen, ConfirmScreen)
    return True


@pytest.mark.asyncio
@pytest.mark.parametrize("locale,size", [("es", (80, 24)), ("en", (120, 40))])
async def test_full_access_requires_a_person_and_stays_in_one_chat(tmp_path, monkeypatch, locale, size):
    root = configure(tmp_path, monkeypatch)
    UserDefaultsStore().update(locale=locale)
    app = TUIApp()
    async with app.run_test(size=size) as pilot:
        await app.wait_for_ready()
        authority = WorkspaceAuthority(root)
        for mode in ("classic", "security"):
            authority.set_mode(mode)
            await asyncio.wait_for(command(app), 2)
            assert not app._flow_full_access()
        authority.set_mode("flow")
        for accept in (False, True):
            task = asyncio.create_task(command(app))
            for _ in range(50):
                await pilot.pause(.04)
                if isinstance(app.screen, ConfirmScreen) or task.done():
                    break
            if task.done():
                await task
            await pilot.pause()
            assert isinstance(app.screen, ConfirmScreen)
            assert app.focused.id == "tailscale-cancel"
            button = app.screen.query_one("#tailscale-confirm")
            assert button.region.bottom <= size[1] and button.region.right <= size[0]
            if accept:
                if capture := os.getenv("FLOW_CAPTURE_DIR"):
                    app.save_screenshot(f"permissions-{locale}.svg", path=capture)
                await pilot.click("#tailscale-confirm")
            else:
                await pilot.press("escape")
            await asyncio.wait_for(task, 3)
            assert app._flow_full_access() is accept
        await command(app, "/permissions status")
        lane = app._foreground_lane()
        app._show_lane(open_lane(app, None))
        assert not app._flow_full_access()
        app._show_lane(lane)
        assert app._flow_full_access()
        authority.set_mode("classic")
        authority.set_mode("flow")
        assert not app._flow_full_access()
        app._await_screen = enable
        await command(app, "/permissions full")
        assert app._flow_full_access()
        app._clear_open_conversation()
        assert not app._flow_full_access()


@pytest.mark.asyncio
async def test_delegated_pack_commit_and_memory_do_not_change_grants(tmp_path, monkeypatch):
    root = configure(tmp_path, monkeypatch)
    _git(root, "init", "-q")
    for path in ("a.txt", "b.txt"):
        (root / path).write_text("base\n")
    _git(root, "add", "--", "a.txt", "b.txt")
    _git(root, "commit", "-qm", "base")
    app = TUIApp()
    async with app.run_test(size=(120, 40)):
        await app.wait_for_ready()
        authority = WorkspaceAuthority(root)
        authority.set_mode("flow")
        original = authority.policy_path.read_bytes()
        app._await_screen = enable
        await command(app)
        assert app._flow_full_access()
        assert authority.policy_path.read_bytes() == original
        topics = json.loads(await app._call_workspace_memory("memory_list_topics", {}))
        assert "topics" in topics["data"], topics
        edits = {"edits": [{"path": path, "content": "updated\n"} for path in ("a.txt", "b.txt")]}
        result = json.loads(await app._dispatch_edit_pack(edits))
        assert result.get("approval_mode") == "delegated", result
        assert not result["approved_by_user"]
        result = json.loads(await app._git_tool("git_commit", {"message": "update", "paths": ["a.txt"]}))
        assert result.get("commit"), result
        changes = json.loads(await app._git_tool("git_status", {}))["changes"]
        assert {"path": "b.txt", "status": " M"} in changes
        assert not any(c["path"] == "a.txt" for c in changes)
        seen = []

        async def reject(screen):
            seen.append(type(screen))
            return False

        app._await_screen = reject
        stored = json.loads(await app._call_workspace_memory("memory_store", {"topic": "demo", "content": "test"}))
        assert stored["stored"] and not seen
        await command(app, "/permissions off")
        assert not app._flow_full_access()
        # In normal Flow (without /permissions full), memory read/write run directly without modal,
        # while destructive forget, edit_pack and git_commit still prompt for review.
        reviewed = json.loads(await app._call_workspace_memory("memory_store", {"topic": "demo", "content": "reviewed"}))
        assert reviewed["stored"] and not seen
        listed = json.loads(await app._call_workspace_memory("memory_list_topics", {}))
        assert "topics" in listed["data"] and not seen
        await app._call_workspace_memory("memory_forget", {"id": stored["id"]})
        assert seen == [MemoryConfirmScreen]
        await app._dispatch_edit_pack({"edits": [{"path": "a.txt", "content": "third\n"},
                                                 {"path": "b.txt", "content": "third\n"}]})
        await app._git_tool("git_commit", {"message": "other", "paths": ["b.txt"]})
        assert seen[1:2] == [BatchApprovalScreen]
        assert seen[-1].__name__ == "CommitApprovalScreen"
        authority.set_grant("workspace.memory.read", enabled=False)
        app._await_screen = enable
        await command(app)
        assert json.loads(await app._call_workspace_memory("memory_list_topics", {}))["decision"] == "DENY"
