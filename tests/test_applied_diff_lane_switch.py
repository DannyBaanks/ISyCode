"""A diff applied without a review screen keeps its side-by-side view across conversation switches."""
import asyncio
import json

from textual.widgets import Collapsible

from isycode.conversation_lane import conversation_lane_context, open_lane
from isycode.tui_chat_copy import copy_entries
from isycode.tui_diff import DiffView
from isycode.workspace_authority import WorkspaceAuthority
from isycode.workspace_trust import WorkspaceTrust


async def _wait_for(pilot, predicate, description, timeout=10.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        if predicate():
            return
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise AssertionError(f"Timed out waiting for {description}")
        await pilot.pause(min(0.05, remaining))


def _edit_call(call_id, old, new):
    return {
        "id": call_id,
        "type": "function",
        "function": {
            "name": "workspace_edit",
            "arguments": json.dumps({"path": "notes.txt", "old_text": old, "new_text": new}),
        },
    }


def _applied_diffs(app):
    return [card for card in app.query(Collapsible) if card.has_class("applied-diff")]


def test_applied_diff_survives_switching_conversations(tmp_path, monkeypatch, capsys):
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    (project_dir / "notes.txt").write_text("hola\n")
    monkeypatch.chdir(project_dir)
    monkeypatch.setenv("ISYCODE_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    from isycode.tui import TUIApp, ConfirmScreen
    from isycode.user_defaults import UserDefaultsStore

    UserDefaultsStore().update(new_workspace="recurring", new_workspace_mode="classic")

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(140, 45)) as pilot:
            authority = WorkspaceAuthority(project_dir.resolve())
            await _wait_for(
                pilot,
                lambda: isinstance(app.screen, ConfirmScreen) or WorkspaceTrust().trusted(authority),
                "quiet Classic trust prompt",
            )
            if isinstance(app.screen, ConfirmScreen):
                await pilot.press("y")
            await _wait_for(pilot, lambda: WorkspaceTrust().trusted(authority),
                            "saved quiet Classic trust decision")
            owner = app._foreground_lane()

            # On screen: the diff is mounted live inside the tool's card.
            await app._dispatch_chat_tool(_edit_call("call-1", "hola", "hola mundo"))
            await pilot.pause()
            assert len(_applied_diffs(app)) == 1

            # Off screen: the agent keeps editing while another conversation is shown.
            other = open_lane(app, None)
            app._show_lane(other)
            await pilot.pause()
            assert _applied_diffs(app) == []
            token = conversation_lane_context.set(owner)
            try:
                assert not app._lane_on_screen()
                await app._dispatch_chat_tool(_edit_call("call-2", "mundo", "mundo feliz"))
            finally:
                conversation_lane_context.reset(token)
            assert not any(kind == "note" and str(text).startswith("Diff ·")
                           for kind, text, *_ in owner.lines)

            # Coming back rebuilds both as side-by-side diffs, not raw unified text.
            app._show_lane(owner)
            await pilot.pause()
            cards = _applied_diffs(app)
            assert len(cards) == 2, [str(card.title) for card in cards]
            assert all("notes.txt" in str(card.title) for card in cards)
            views = [card.query_one(DiffView) for card in cards]
            assert all(view.show_paths is False for view in views)
            assert "+hola mundo" in views[0].diff and "+hola mundo feliz" in views[1].diff
            for card in cards:
                leaf = next(a for a in card.ancestors if isinstance(a, Collapsible)
                            and a.has_class("tool-activity-leaf"))
                assert "workspace_edit" in str(leaf.title)

            # Expanded, the rebuilt view is the side-by-side comparison.
            for card in cards:
                for box in [card, *card.ancestors]:
                    if isinstance(box, Collapsible):
                        box.collapsed = False
            await pilot.pause()
            await pilot.pause()
            assert views[0]._mapping, "expanded diff should lay out side by side"
            assert not views[0].has_class("hidden")

            # Switching once more still rebuilds them.
            app._show_lane(other)
            await pilot.pause()
            app._show_lane(owner)
            await pilot.pause()
            assert len(_applied_diffs(app)) == 2

            copied = "\n".join(row.text for row in copy_entries(owner) if row.role == "tool")
            assert {"+hola mundo", "+hola mundo feliz"} <= set(copied.splitlines())

    with capsys.disabled():
        asyncio.run(scenario())
