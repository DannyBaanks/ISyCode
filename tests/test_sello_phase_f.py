"""Sello ISyCo phase F: restored sessions and one shared motion clock.

Display only. A restored note becomes a Sello card only when the recorded call
(provider function name + arguments, or the approved argv of the command tool)
identifies an ISyCo integration; nothing is inferred from the output and
nothing runs again.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import isycode.tool_presentation as tp

FIX = Path(__file__).resolve().parent / "fixtures"


def _ziggrep_note() -> dict:
    argv = (FIX / "ziggrep" / "n.argv").read_text(encoding="utf-8").splitlines()
    output = (FIX / "ziggrep" / "n.out").read_text(encoding="utf-8")
    return {"name": "workspace_run", "arguments": json.dumps({"argv": argv}),
            "result": json.dumps({"exit_code": 0, "output": output, "timed_out": False})}


def _isymem_note() -> dict:
    result = (FIX / "sello" / "isymem" / "call_card.json").read_text(encoding="utf-8")
    return {"name": "isymem", "arguments": json.dumps({"action": "card", "target": "isycode"}),
            "result": result}


def test_restore_rebuilds_a_command_card_from_its_argv():
    restored = tp.restore_note(_ziggrep_note())
    assert restored is not None
    assert restored.identification.identity.key == "ziggrep"
    assert restored.title == "ziggrep -n foo ."
    assert restored.presentation is not None
    assert "foo bar" in restored.raw


def test_restore_rebuilds_a_native_call_card():
    restored = tp.restore_note(_isymem_note())
    assert restored is not None and restored.identification.identity.key == "isymem"
    assert restored.presentation.summary == "isycode · 6 open todo · 7 open fail · 3 memories"


def test_restore_never_guesses():
    plain = {"exit_code": 0, "output": "a.txt:2:foo", "timed_out": False}
    for note in (
        {"name": "workspace_run", "arguments": json.dumps({"argv": ["bash", "-c", "ziggrep foo ."]}),
         "result": json.dumps(plain)},                                    # a shell is never a tool
        {"name": "workspace_read", "arguments": json.dumps({"path": "a"}), "result": "{}"},
        {"name": "workspace_run", "arguments": "not json", "result": json.dumps(plain)},
        {"name": "workspace_run", "arguments": json.dumps({"argv": ["ziggrep", "foo", "."]}),
         "result": "[redacted]"},                                         # result without its shape
        {"name": "isymem", "arguments": json.dumps({"action": "rm -rf"}), "result": "{}"},
        {"name": "isymem"},                                               # malformed note
        "not a note",
    ):
        assert tp.restore_note(note) is None, note


def test_restore_keeps_a_timed_out_command_raw():
    note = _ziggrep_note()
    note["result"] = json.dumps({"exit_code": None, "output": "partial", "timed_out": True})
    restored = tp.restore_note(note)
    assert restored is not None and restored.presentation is None and restored.raw == "partial"


def test_restored_session_repaints_sello_cards_and_keeps_the_rest(tmp_path, monkeypatch):
    from textual.widgets import Collapsible
    from isycode.tui import TUIApp
    from isycode.tui_widgets import CommandOutputCard
    from test_daily_tui import configure

    configure(tmp_path, monkeypatch)
    generic = {"name": "workspace_read", "arguments": json.dumps({"path": "a.py"}),
               "result": json.dumps({"status": "ok"})}

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(100, 40)) as pilot:
            await pilot.pause()
            lane = app._foreground_lane()
            lane.tool_history = [generic, _ziggrep_note(), _isymem_note()]
            app._repaint_conversation()
            await pilot.pause()
            cards = list(app.query(CommandOutputCard))
            assert [card.identification.identity.key for card in cards] == ["ziggrep", "isymem"]
            for card in cards:
                assert card.has_class("sello-restored")
                assert card.status == "Earlier · not run again"
                assert card.presentation is not None
                assert card._spinner_timer is None        # restored cards never animate
            history = [box for box in app.query(Collapsible) if box.has_class("tool-history")]
            assert len(history) == 1                      # only the generic note is left there
            assert "· 1 ·" in str(history[0].title)
    asyncio.run(scenario())


def test_one_shared_clock_for_every_running_card(tmp_path, monkeypatch):
    from isycode.tui import TUIApp
    from isycode.tui_widgets import CommandOutputCard
    from test_daily_tui import configure

    configure(tmp_path, monkeypatch)

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(100, 40)) as pilot:
            await pilot.pause()
            app._reduced_motion = False
            chat = app.query_one("ChatArea")
            cards = [CommandOutputCard(f"ziggrep -n foo{i} .", argv=("ziggrep", "-n", f"foo{i}", "."))
                     for i in range(5)]
            for card in cards:
                await chat.mount(card)
            await pilot.pause()
            clock = app._motion_clock
            assert clock.timer is not None
            assert len([s for s in clock.subscribers if s.callback.__self__ in cards]) == 5
            before = cards[0]._spinner_idx
            await pilot.pause(0.4)
            assert cards[0]._spinner_idx != before        # the shared tick drives every card
            for card in cards:
                card.finish("Completed", output="")
            await pilot.pause()
            assert all(card._spinner_timer is None for card in cards)
            # Nothing else running: the clock holds no timer at all.
            if not clock.subscribers:
                assert clock.timer is None
    asyncio.run(scenario())


def test_motion_clock_stops_when_the_last_subscriber_leaves():
    from isycode.tui_widgets import MotionClock

    class FakeTimer:
        stopped = False

        def stop(self):
            self.stopped = True

    class FakeApp:
        made = []

        def set_interval(self, interval, callback):
            timer = FakeTimer()
            self.made.append((interval, callback, timer))
            return timer

    app = FakeApp()
    clock = MotionClock(app)
    seen = []
    first = clock.subscribe(lambda: seen.append("a"))
    second = clock.subscribe(lambda: (seen.append("b"), second.stop()))
    assert len(app.made) == 1                            # one timer, not one per subscriber
    clock._fire()
    assert seen == ["a", "b"]
    first.stop()
    assert clock.timer is None and app.made[0][2].stopped
    third = clock.subscribe(lambda: None)
    assert len(app.made) == 2 and clock.timer is app.made[1][2]
    third.stop()


def test_reopened_session_places_anchored_tools_in_their_turns_and_collapses_legacy_at_top(tmp_path, monkeypatch):
    from textual.widgets import Collapsible
    from isycode.chat_sessions import ChatSession
    from isycode.tui import TUIApp
    from isycode.tui_widgets import ChatArea, CommandOutputCard, SelectableText
    from test_daily_tui import configure

    configure(tmp_path, monkeypatch)
    generic = {"name": "workspace_read", "arguments": json.dumps({"path": "a.py"}),
               "result": json.dumps({"status": "ok"})}

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(100, 40)) as pilot:
            await pilot.pause()
            # 1) Anchored session: Turn 1 has a ziggrep call; Turn 2 has a generic call;
            # Turn 3 has NO tools at all. Each tool must sit between its turn's user and assistant.
            anchored_session = ChatSession(
                session_id="anchored1",
                title="Anchored",
                messages=[
                    {"role": "user", "content": "turn 1 user"},
                    {"role": "assistant", "content": "turn 1 answer"},
                    {"role": "user", "content": "turn 2 user"},
                    {"role": "assistant", "content": "turn 2 answer"},
                    {"role": "user", "content": "turn 3 user"},
                    {"role": "assistant", "content": "turn 3 answer"},
                ],
                created_at=1.0,
                updated_at=2.0,
                state={"tool_history": [
                    {**_ziggrep_note(), "after_message": 1},
                    {**generic, "after_message": 3},
                ]},
            )
            await app._load_session_into_lane(app._foreground_lane(), anchored_session)
            await pilot.pause()
            chat = app.query_one(ChatArea)
            kinds = []
            for child in chat.children:
                if isinstance(child, SelectableText) and child.has_class("user-turn"):
                    kinds.append(("user", child.selection_text))
                elif isinstance(child, SelectableText) and child.has_class("assistant-turn"):
                    kinds.append(("assistant", child.selection_text))
                elif isinstance(child, CommandOutputCard) and child.has_class("sello-restored"):
                    kinds.append(("sello", child.identification.identity.key))
                elif isinstance(child, Collapsible) and child.has_class("tool-history"):
                    kinds.append(("tools", str(child.title)))
            assert [k[0] for k in kinds] == [
                "user", "sello", "assistant",
                "user", "tools", "assistant",
                "user", "assistant",
            ], kinds
            assert kinds[-1] == ("assistant", "turn 3 answer")

            # 2) Legacy session (no after_message): tools stay collapsed at the TOP,
            # never dumped below the final assistant message.
            legacy_session = ChatSession(
                session_id="legacy1",
                title="Legacy",
                messages=[
                    {"role": "user", "content": "old user"},
                    {"role": "assistant", "content": "old final answer"},
                ],
                created_at=1.0,
                updated_at=2.0,
                state={"tool_history": [generic, _ziggrep_note(), _isymem_note()]},
            )
            await app._load_session_into_lane(app._foreground_lane(), legacy_session)
            await pilot.pause()
            legacy_kinds = []
            for child in chat.children:
                if isinstance(child, SelectableText) and child.has_class("user-turn"):
                    legacy_kinds.append(("user", child.selection_text))
                elif isinstance(child, SelectableText) and child.has_class("assistant-turn"):
                    legacy_kinds.append(("assistant", child.selection_text))
                elif isinstance(child, CommandOutputCard) and child.has_class("sello-restored"):
                    legacy_kinds.append(("sello", child.identification.identity.key))
                elif isinstance(child, Collapsible) and child.has_class("tool-history"):
                    legacy_kinds.append(("tools", child.collapsed))
            assert legacy_kinds == [
                ("tools", True),
                ("user", "old user"),
                ("assistant", "old final answer"),
            ], legacy_kinds
            # Sello cards still exist inside the collapsed legacy box (nothing lost).
            cards = list(chat.query(CommandOutputCard))
            assert [card.identification.identity.key for card in cards] == ["ziggrep", "isymem"]
    asyncio.run(scenario())


def test_legacy_session_recovers_turn_slots_from_session_context_markdown(tmp_path, monkeypatch):
    from textual.widgets import Collapsible
    from isycode.chat_sessions import ChatSession
    from isycode.session_context import SessionContextFile
    from isycode.tui import TUIApp
    from isycode.tui_widgets import ChatArea, CommandOutputCard, SelectableText
    from test_daily_tui import configure

    configure(tmp_path, monkeypatch)
    generic = {"name": "workspace_read", "arguments": json.dumps({"path": "a.py"}),
               "result": json.dumps({"status": "ok"})}
    ziggrep = _ziggrep_note()
    isymem = _isymem_note()

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(100, 40)) as pilot:
            await pilot.pause()
            sid = "legacyctx1"
            ctx = SessionContextFile(app._workspace_root, sid, mode="flow")
            ctx.ensure_initialized()
            ctx.path.write_text(
                "# ISyCode Session Context\n"
                "<!-- isycode-session-turns -->\n\n"
                "## Turn — 2026-12-12T07:00:00-06:00 [user] (mode: flow)\n\nfirst prompt\n\n"
                "### Tool `workspace_run` (2026-12-12T07:00:05-06:00)\n\n"
                "### Assistant (2026-12-12T07:00:10-06:00)\n\nfirst answer\n\n"
                "## Turn — 2026-12-12T07:01:00-06:00 [user] (mode: flow)\n\naborted try\n\n"
                "### Tool `workspace_read` (2026-12-12T07:01:03-06:00)\n\n"
                "### Interrupted (2026-12-12T07:01:05-06:00 · provider_error)\n\n"
                "## Turn — 2026-12-12T07:02:00-06:00 [user] (mode: flow)\n\nsecond prompt\n\n"
                "### Tool `isymem` (2026-12-12T07:02:02-06:00)\n\n"
                "### Assistant (2026-12-12T07:02:10-06:00)\n\nsecond answer\n\n"
                "## Turn — 2026-12-12T07:03:00-06:00 [user] (mode: flow)\n\nfinal prompt\n\n"
                "### Assistant (2026-12-12T07:03:05-06:00)\n\nfinal answer\n",
                encoding="utf-8",
            )
            # Legacy JSON: zero after_message anchors, plus one newer anchored turn optional.
            legacy_with_ctx = ChatSession(
                session_id=sid,
                title="Legacy With Context",
                messages=[
                    {"role": "user", "content": "first prompt", "sent_at": "2026-12-12T07:00:00-06:00"},
                    {"role": "assistant", "content": "first answer", "sent_at": "2026-12-12T07:00:09-06:00"},
                    {"role": "user", "content": "second prompt", "sent_at": "2026-12-12T07:02:00-06:00"},
                    {"role": "assistant", "content": "second answer", "sent_at": "2026-12-12T07:02:09-06:00"},
                    {"role": "user", "content": "final prompt", "sent_at": "2026-12-12T07:03:00-06:00"},
                    {"role": "assistant", "content": "final answer", "sent_at": "2026-12-12T07:03:04-06:00"},
                ],
                created_at=1.0,
                updated_at=2.0,
                state={"tool_history": [ziggrep, generic, isymem]},
            )
            await app._load_session_into_lane(app._foreground_lane(), legacy_with_ctx)
            await pilot.pause()
            chat = app.query_one(ChatArea)
            kinds = []
            for child in chat.children:
                if isinstance(child, SelectableText) and child.has_class("user-turn"):
                    kinds.append(("user", child.selection_text))
                elif isinstance(child, SelectableText) and child.has_class("assistant-turn"):
                    kinds.append(("assistant", child.selection_text))
                elif isinstance(child, CommandOutputCard) and child.has_class("sello-restored"):
                    kinds.append(("sello", child.identification.identity.key))
                elif isinstance(child, Collapsible) and child.has_class("tool-history"):
                    kinds.append(("tools", str(child.title)))
            assert [k[0] for k in kinds] == [
                "user", "sello", "assistant",
                "tools",
                "user", "sello", "assistant",
                "user", "assistant",
            ], kinds
            assert kinds[1] == ("sello", "ziggrep")
            assert kinds[5] == ("sello", "isymem")
            assert kinds[-1] == ("assistant", "final answer")
    asyncio.run(scenario())


def test_live_interrupted_and_resumed_turns_keep_exact_reopen_anchors(tmp_path, monkeypatch):
    from textual.widgets import Collapsible
    from isycode import continuity_recovery
    from isycode.streaming import StreamError
    from isycode.tui import TUIApp
    from isycode.tui_widgets import ChatArea, SelectableText
    from isycode.user_defaults import UserDefaultsStore
    from test_daily_tui import configure

    configure(tmp_path, monkeypatch)
    UserDefaultsStore().update(new_workspace="recurring")

    async def no_wait(_delay):
        return None

    monkeypatch.setattr(continuity_recovery, "wait_fixed", no_wait)

    async def scenario():
        mode = {"phase": "t1"}
        calls_seen = {"n": 0}

        async def complete(provider, messages, **kwargs):
            calls_seen["n"] += 1
            p = mode["phase"]
            if p == "t1":
                if calls_seen["n"] == 1:
                    return {"text": "", "tool_calls": [{"id": "c1", "type": "function",
                            "function": {"name": "workspace_read", "arguments": '{"path":"t1.py"}'}}]}
                return {"text": "answer 1", "tool_calls": []}
            if p == "fail_turn":
                if calls_seen["n"] == 1:
                    return {"text": "", "tool_calls": [{"id": "c2", "type": "function",
                            "function": {"name": "workspace_read", "arguments": '{"path":"aborted.py"}'}}]}
                raise StreamError("dropped mid-turn")
            if p == "resume_turn":
                return {"text": "resumed answer", "tool_calls": []}
            if p == "t_after_fail":
                if calls_seen["n"] == 1:
                    return {"text": "", "tool_calls": [{"id": "c3", "type": "function",
                            "function": {"name": "workspace_read", "arguments": '{"path":"t3.py"}'}}]}
                return {"text": "answer 3", "tool_calls": []}
            return {"text": "final plain answer", "tool_calls": []}

        async def dispatch(call):
            return call["id"], '{"status":"ok"}'

        monkeypatch.setattr("isycode.tui.provider_complete", complete)
        app = TUIApp()
        async with app.run_test(size=(100, 40)) as pilot:
            await app.wait_for_ready()
            assert app._sessions_enabled()
            monkeypatch.setattr(app, "_dispatch_chat_tool_impl", dispatch)
            # Turn 1: succeeds with tool c1 -> msg 1 (user), c1 (after=1), msg 2 (assistant)
            await app._run_chat("prompt 1")
            # Turn 2 keeps the unanswered prompt at slot 3, followed by c2.
            mode["phase"] = "fail_turn"
            calls_seen["n"] = 0
            await app._run_chat("aborted prompt")
            assert app._foreground_lane().persisted_messages == 3
            assert app._tool_history[-1]["after_message"] == 3
            # Abandon the interrupted turn explicitly so Turn 3 tests an unresumed brand-new prompt
            # (normal follow-ups auto-continue an active interrupted turn).
            app._interrupted_turn = None
            # Turn 3: brand-new prompt (not /resume) -> msg 4 (user), c3 (after=4), msg 5 (assistant)
            mode["phase"] = "t_after_fail"
            calls_seen["n"] = 0
            await app._run_chat("prompt 3")
            # Turn 4: plain answer, no tools -> msg 6 (user), msg 7 (assistant)
            mode["phase"] = "plain"
            calls_seen["n"] = 0
            await app._run_chat("prompt 4")
            sid = app._active_chat_session_id
            assert sid is not None
            outcome, saved = app._chat_session_owner.resume(sid)
            assert outcome.decision == "ALLOW" and saved is not None
            assert [t.get("after_message") for t in saved.state["tool_history"]] == [1, 3, 4]
            # Reopen cold from disk through the real resume path and check exact visual widget order.
            app._start_new_conversation()
            await pilot.pause()
            app._lanes.pop(sid, None)
            await app._resume_chat_session(sid)
            await pilot.pause()
            assert app._active_chat_session_id == sid
            chat = app.query_one(ChatArea)
            order = []
            for child in chat.children:
                if isinstance(child, SelectableText) and child.has_class("user-turn"):
                    order.append(("user", child.selection_text))
                elif isinstance(child, SelectableText) and child.has_class("assistant-turn"):
                    order.append(("assistant", child.selection_text))
                elif isinstance(child, Collapsible) and child.has_class("tool-history"):
                    order.append(("tools", str(child.title)))
            assert [k[0] for k in order] == [
                "user", "tools", "assistant",
                "user", "tools",
                "user", "tools", "assistant",
                "user", "assistant",
            ], order
            assert order[3] == ("user", "aborted prompt")
            assert order[-1] == ("assistant", "final plain answer")

            # /resume keeps the original prompt and its tool at the same slot.
            mode["phase"] = "fail_turn"
            calls_seen["n"] = 0
            await app._run_chat("resumable prompt")
            assert app._tool_history[-1]["after_message"] == 8
            assert app._interrupted_turn is not None
            interrupted = app._interrupted_turn
            app._interrupted_turn = None
            mode["phase"] = "resume_turn"
            calls_seen["n"] = 0
            await app._run_chat(interrupted.prompt, resume=interrupted)
            _, saved2 = app._chat_session_owner.resume(sid)
            assert saved2 is not None
            assert saved2.state["tool_history"][-1]["after_message"] == 8
            assert len(saved2.messages) == 9
            assert [m["content"] for m in saved2.messages[-2:]] == [
                "resumable prompt", "resumed answer"]
    asyncio.run(scenario())


def test_mixed_legacy_context_and_new_anchored_turns_keep_slots_on_reopen(tmp_path, monkeypatch):
    from textual.widgets import Collapsible
    from isycode.chat_sessions import ChatSession
    from isycode.session_context import SessionContextFile
    from isycode.tui import TUIApp
    from isycode.tui_widgets import ChatArea, CommandOutputCard, SelectableText
    from test_daily_tui import configure

    configure(tmp_path, monkeypatch)
    ziggrep = _ziggrep_note()
    new_anchored = {
        "name": "workspace_read",
        "arguments": json.dumps({"path": "new.py"}),
        "result": json.dumps({"status": "ok"}),
        "after_message": 3,
    }

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(100, 40)) as pilot:
            await pilot.pause()
            sid = "mixedlegacy1"
            ctx = SessionContextFile(app._workspace_root, sid, mode="flow")
            ctx.ensure_initialized()
            ctx.path.write_text(
                "# ISyCode Session Context\n"
                "<!-- isycode-session-turns -->\n\n"
                "## Turn — 2026-12-12T07:00:00-06:00 [user] (mode: flow)\n\nold prompt\n\n"
                "### Tool `workspace_run` (2026-12-12T07:00:02-06:00)\n\n"
                "### Assistant (2026-12-12T07:00:05-06:00)\n\nold answer\n\n"
                "## Turn — 2026-12-12T07:05:00-06:00 [user] (mode: flow)\n\nnew prompt\n\n"
                "### Tool `workspace_read` (2026-12-12T07:05:02-06:00)\n\n"
                "### Assistant (2026-12-12T07:05:05-06:00)\n\nnew answer\n",
                encoding="utf-8",
            )
            mixed = ChatSession(
                session_id=sid,
                title="Mixed Legacy + New",
                messages=[
                    {"role": "user", "content": "old prompt", "sent_at": "2026-12-12T07:00:00-06:00"},
                    {"role": "assistant", "content": "old answer", "sent_at": "2026-12-12T07:00:05-06:00"},
                    {"role": "user", "content": "new prompt", "sent_at": "2026-12-12T07:05:00-06:00"},
                    {"role": "assistant", "content": "new answer", "sent_at": "2026-12-12T07:05:05-06:00"},
                ],
                created_at=1.0,
                updated_at=2.0,
                state={"tool_history": [ziggrep, new_anchored]},
            )
            await app._load_session_into_lane(app._foreground_lane(), mixed)
            await pilot.pause()
            chat = app.query_one(ChatArea)
            kinds = []
            for child in chat.children:
                if isinstance(child, SelectableText) and child.has_class("user-turn"):
                    kinds.append(("user", child.selection_text))
                elif isinstance(child, SelectableText) and child.has_class("assistant-turn"):
                    kinds.append(("assistant", child.selection_text))
                elif isinstance(child, CommandOutputCard) and child.has_class("sello-restored"):
                    kinds.append(("sello", child.identification.identity.key))
                elif isinstance(child, Collapsible) and child.has_class("tool-history"):
                    kinds.append(("tools", str(child.title)))
            assert [k[0] for k in kinds] == [
                "user", "sello", "assistant",
                "user", "tools", "assistant",
            ], kinds
            assert kinds[-1] == ("assistant", "new answer")
    asyncio.run(scenario())
