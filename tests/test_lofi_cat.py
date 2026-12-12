"""The cat observes the foreground turn, including tools which finish between ticks."""

import asyncio
import time

import pytest
from rich.cells import cell_len

from isycode import lofi_cat
from isycode.conversation_lane import ConversationLane


def test_lofi_clips_fit_loop_and_preserve_the_caption():
    for width in (20, 25, 35, 40, 80):
        for name, length in lofi_cat.CLIPS.items():
            first = lofi_cat.room(width, name)
            assert first == lofi_cat.room(width, name, length)
            rows = first.plain.splitlines()
            assert len(rows) == 5
            assert all(cell_len(row) == min(width, 40) for row in rows)
            if length > 1:
                assert first != lofi_cat.room(width, name, 5)
    for label in ("Chat listo", "聊天就绪", "Chat ready"):
        picture = lofi_cat.room(35, "sleep", caption=label)
        assert label in picture.plain
        assert all(cell_len(row) == 35 for row in picture.plain.splitlines())
    assert lofi_cat.room(15, "walk") is None
    assert lofi_cat.room(35, "sleep", caption="See the transcript for more details") is None


def test_no_picture_if_asset_unavailable(tmp_path, monkeypatch):
    monkeypatch.setattr(lofi_cat, "ASSET", tmp_path / "missing.rgbz")
    lofi_cat._picture.cache_clear()
    assert lofi_cat.room(35, "walk") is None


def test_cues_are_local_to_a_turn_and_do_not_depend_on_tool_output():
    lane = ConversationLane("memory")
    lane.turn_started_at = 2
    lane.operation_kind = "tool"
    lane.cat_cue = ("yarn", 3)
    assert lofi_cat.active_clip(lane, 40) == "yarn"
    assert lofi_cat.active_clip(ConversationLane("memory-2"), 3) == "walk"
    lane.operation_kind = "tool_result"
    assert lofi_cat.active_clip(lane, 3.5) == "yarn"
    assert lofi_cat.active_clip(lane, 4.5) == "walk"
    lane.turn_started_at = 3.2
    assert lofi_cat.active_clip(lane, 3.5) == "walk"
    lane.operation_kind = "streaming"
    lane.partial_reason_chunks = ["thinking"]
    assert lofi_cat.active_clip(lane, 5) == "walk"
    lane.partial = "Hi"
    assert lofi_cat.active_clip(lane, 6) == "type"


@pytest.mark.asyncio
async def test_real_tool_dispatch_drives_the_room_without_an_extra_timer(tmp_path, monkeypatch):
    from isycode.tui import TUIApp, plain_text
    from test_daily_tui import configure

    configure(tmp_path, monkeypatch)
    app = TUIApp()
    entered, release = asyncio.Event(), asyncio.Event()

    async def fake_tool(call):
        entered.set()
        await release.wait()
        return call["id"], "ok"

    monkeypatch.setattr(app, "_dispatch_chat_tool_impl", fake_tool)
    async with app.run_test(size=(190, 41)) as pilot:
        await app.wait_for_ready(timeout=30)
        await pilot.pause()
        status = app.query_one("#activity-status")
        assert status.content_size.height == 5
        assert "Chat ready" in plain_text(status)
        assert not status.region.overlaps(app.query_one("#prompt-input").region)
        for name, expected in [
            ("workspace_run", "yarn"),
            ("workspace_read", "watch"),
            ("workspace_pack", "watch"),
            ("workspace_edit", "type"),
            ("workspace_edit_pack", "type"),
            ("mcp__studio__demo", "yarn"),
        ]:
            entered.clear()
            release.clear()
            call = {"id": name, "function": {"name": name, "arguments": "{}"}}
            app._start_operation(app._dispatch_chat_tool(call), "test")
            task = app._loop_task
            try:
                await asyncio.wait_for(entered.wait(), 5)
                assert lofi_cat.active_clip(app._foreground_lane(), time.monotonic()) == expected
                app._animate_activity()
                picture = lofi_cat.room(status.content_size.width, expected, app._activity_frame)
                assert plain_text(status) == picture.plain
                app._reduced_motion = True
                frame = app._activity_frame
                app._animate_activity()
                assert app._activity_frame == frame
                app._reduced_motion = False
            finally:
                release.set()
                await task
            await pilot.pause()
            assert app._activity_timer is None
            assert "Chat ready" in plain_text(status)
        gate = asyncio.Event()
        app._start_operation(gate.wait(), "test")
        task = app._loop_task
        await pilot.pause(0.05)
        assert lofi_cat.active_clip(app._foreground_lane(), time.monotonic()) == "walk"
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await pilot.pause()
        assert app._activity_timer is None
        assert "Interrupted" in plain_text(status)
        await pilot.resize_terminal(80, 24)
        await pilot.pause()
        assert status.content_size.height == 1
