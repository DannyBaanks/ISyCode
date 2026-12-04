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
