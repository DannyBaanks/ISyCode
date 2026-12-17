import asyncio
from unittest.mock import AsyncMock

from textual.widgets import Button, OptionList

from isycode.clipboard_owner import MAX_COPY_BYTES
from isycode.conversation_lane import ConversationLane
from isycode.tui import PromptArea, TUIApp
from isycode.tui_chat_copy import ChatCopyScreen, CopyEntry, copy_entries
from test_daily_tui import configure


async def _copy_screen(app, pilot):
    """Slow runners need more than one frame to mount and lay out the dialog."""
    for _ in range(50):
        await pilot.pause(0.05)
        screen = app.screen
        if isinstance(screen, ChatCopyScreen) and screen.query_one("#copy-list").region.area:
            return screen
    return app.screen


async def _copied(copy, pilot):
    """The dismiss callback copies after the dialog closes, which can take more
    than one frame on slow runners (a Windows run once saw zero awaits)."""
    for _ in range(50):
        await pilot.pause(0.05)
        if copy.await_count:
            return


def test_saved_calls_keep_their_places_and_use_the_displayed_detail():
    lane = ConversationLane("memory")
    lane.lines = [("user", "one", None), ("assistant", "two", None)]
    lane.tool_history = [
        {"name": "workspace_read", "result": '{"text":"file body","ignored":"hidden"}',
         "after_message": 1},
    ]
    first, tool, last = copy_entries(lane)
    assert first == CopyEntry("user", "one")
    assert tool.role == "tool" and tool.text.endswith("\nfile body") and "hidden" not in tool.text
    assert last == CopyEntry("assistant", "two")


def test_copy_select_and_reverse_range_at_80_columns(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)

    async def run():
        app = TUIApp()
        copy = AsyncMock()
        monkeypatch.setattr(app, "_request_clipboard_copy", copy)
        async with app.run_test(size=(80, 24)) as pilot:
            await app.wait_for_ready()
            lane = app._foreground_lane()
            lane.lines = [
                ("user", "  [bold]hola[/bold]\n", None),
                ("reasoning", "not chat", None),
                ("assistant", "Entendido", None),
                ("tool", "workspace_run", {"notes": "command output"}),
                ("pending_user", "queued", {}),
                ("pending_user", "hola", {"responding": True}),
                ("assistant", "Entendido", None),
            ]
            app._accept_prompt(app.query_one(PromptArea), "/copy")
            screen = await _copy_screen(app, pilot)
            assert isinstance(screen, ChatCopyScreen)
            listing = screen.query_one(OptionList)
            assert listing.option_count == 4 and listing.highlighted == 3
            assert listing.region.height >= 4 and screen.query_one("#copy-ok", Button).disabled
            await pilot.press("a", "up", "b")
            await pilot.click("#copy-list", offset=(3, 0))
            await pilot.click("#copy-ok")
            await _copied(copy, pilot)
            copy.assert_awaited_once_with("  [bold]hola[/bold]\n\n\nhola\n\nEntendido", "selection")

    asyncio.run(run())


def test_tools_mouse_range_and_streaming_snapshot(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)

    async def run():
        app = TUIApp()
        copy = AsyncMock()
        monkeypatch.setattr(app, "_request_clipboard_copy", copy)
        async with app.run_test(size=(126, 37)) as pilot:
            await app.wait_for_ready()
            lane = app._foreground_lane()
            lane.lines = [("user", "question", None), ("tool", "workspace_run", {"notes": "test"})]
            lane.partial = "partial"
            turn = asyncio.create_task(asyncio.Event().wait())
            lane.loop_task = turn
            try:
                app._accept_prompt(app.query_one(PromptArea), "/copy")
                screen = await _copy_screen(app, pilot)
                listing = screen.query_one(OptionList)
                assert listing.option_count == 2
                lane.partial = "more text"
                await pilot.click("#copy-tools")
                assert listing.option_count == 3
                await pilot.click("#copy-all")
                await pilot.press("t")
                assert listing.option_count == 2
                await pilot.press("t")
                assert screen._checked == {0, 2}
                await pilot.press("home", "space")
                await pilot.click("#copy-start")
                await pilot.press("end")
                await pilot.click("#copy-finish")
                await pilot.press("c")
                await _copied(copy, pilot)
                copy.assert_awaited_once_with("question\n\nworkspace_run\ntest\n\npartial", "selection")
                assert lane.loop_task is turn and not turn.done()
            finally:
                turn.cancel()
                await asyncio.gather(turn, return_exceptions=True)

    asyncio.run(run())


def test_empty_oversize_and_cancel_never_copy(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)

    async def run():
        app = TUIApp()
        copy = AsyncMock()
        monkeypatch.setattr(app, "_request_clipboard_copy", copy)
        async with app.run_test(size=(80, 24)) as pilot:
            await app.wait_for_ready()
            for lines in ([], [("user", "é" * (MAX_COPY_BYTES // 2 + 1), None)]):
                app._foreground_lane().lines = lines
                app._accept_prompt(app.query_one(PromptArea), "/copy")
                await _copy_screen(app, pilot)
                await pilot.press("ctrl+a", "c")
                assert app.screen.query_one("#copy-ok", Button).disabled
                await pilot.press("escape")
                await pilot.pause()
                assert not isinstance(app.screen, ChatCopyScreen)
            copy.assert_not_awaited()

    asyncio.run(run())
