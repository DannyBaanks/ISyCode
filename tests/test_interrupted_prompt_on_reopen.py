"""Reopening a conversation whose last turn stopped still shows what was asked.

The prompt of an interrupted turn is saved as a message only when the turn
finishes (docs/decisions/0007, 0008). Until then the resume snapshot holds it.
Reopening used to show that turn's tools with no question above them, as if
the agent had run them unasked.
"""
import asyncio

from isycode import continuity_recovery
from isycode.streaming import StreamError
from isycode.tui import TUIApp
from isycode.tui_app_sessions import _weave_restored_tools
from isycode.tui_chat_copy import copy_entries
from isycode.tui_widgets import ChatArea, SelectableText
from isycode.turn_resume import InterruptedTurn
from isycode.user_defaults import UserDefaultsStore
from test_daily_tui import configure


def test_weave_puts_the_open_prompt_before_its_own_tools():
    lines = [("user", "earlier question", None), ("assistant", "earlier answer", None)]
    history = [
        {"name": "workspace_read", "after_message": 1},
        {"name": "workspace_search", "after_message": 2},
        {"name": "workspace_list", "after_message": 2},
    ]
    turn = InterruptedTurn(prompt="Check notes.py", messages=[], tool_history_start=1,
                           followups=["and the tests"])
    woven = _weave_restored_tools(list(lines), history, interrupted=turn)
    kinds = [entry[0] for entry in woven]
    assert kinds == ["user", "restored_tools", "assistant",
                     "interrupted_user", "interrupted_user", "restored_tools"]
    assert [entry[1] for entry in woven if entry[0] == "interrupted_user"] == [
        "Check notes.py", "and the tests"]
    assert [index for index, _ in woven[-1][2]["events"]] == [2, 3]


def test_weave_without_tools_still_shows_the_open_prompt():
    turn = InterruptedTurn(prompt="hola", messages=[], tool_history_start=0)
    assert _weave_restored_tools([], [], interrupted=turn) == [("interrupted_user", "hola", None)]


def test_weave_ignores_a_start_outside_the_saved_tools():
    history = [{"name": "workspace_read", "after_message": 0}]
    turn = InterruptedTurn(prompt="hola", messages=[], tool_history_start=7)
    woven = _weave_restored_tools([], history, interrupted=turn)
    assert [entry[0] for entry in woven] == ["restored_tools", "interrupted_user"]


def test_reopened_interrupted_turn_shows_its_prompt_once(tmp_path, monkeypatch):
    root = configure(tmp_path, monkeypatch)
    UserDefaultsStore().update(new_workspace="recurring")
    (root / "notes.py").write_text("MARKER = 1\n", encoding="utf-8")

    async def no_wait(_delay):
        return None

    monkeypatch.setattr(continuity_recovery, "wait_fixed", no_wait)
    state = {"calls": 0}

    async def complete(provider, messages, **kwargs):
        state["calls"] += 1
        if state["calls"] == 1:
            return {"text": "", "tool_calls": [{"id": "call_1", "function": {
                "name": "workspace_read", "arguments": '{"path":"notes.py"}'}}]}
        raise StreamError("provider returned HTTP 400", status=400)

    monkeypatch.setattr("isycode.tui.provider_complete", complete)

    async def scenario():
        app1 = TUIApp()
        async with app1.run_test(size=(120, 40)) as pilot:
            await app1.wait_for_ready()
            await pilot.pause()
            await app1._run_chat("Check notes.py")
            sid = app1._active_chat_session_id
            assert sid and app1._interrupted_turn is not None

        app2 = TUIApp()
        async with app2.run_test(size=(120, 40)) as pilot:
            await app2.wait_for_ready()
            await pilot.pause()
            await app2._resume_chat_session(sid)
            await pilot.pause()
            lane = app2._active_lane()
            # The prompt is saved early (before the turn stopped), so it is a
            # persisted message now; the resume snapshot still carries the turn
            # but the prompt must not be drawn a second time from it.
            assert lane.persisted_messages == 1
            assert lane.interrupted_turn is not None
            chat = app2.query_one(ChatArea)
            cards = list(chat.query(SelectableText).filter(".user-turn"))
            assert [card.selection_text for card in cards] == ["Check notes.py"]
            prompt_rows = [entry for entry in lane.lines if entry[1] == "Check notes.py"]
            assert [entry[0] for entry in prompt_rows] == ["user"]
            assert ("user", "Check notes.py") in [(row.role, row.text) for row in copy_entries(lane)]

    asyncio.run(scenario())
