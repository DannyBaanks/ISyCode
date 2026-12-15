"""A click that lands on an option list emptied a frame earlier must not end the app.

Textual 8.2.8 indexes ``self._options`` with the index recorded in the click's
painted style. ``clear_options()`` empties the list and repaints later, so the
queued-message box could crash the TUI with ``IndexError`` right after a turn
drained the queue.
"""
import asyncio

from rich.style import Style
from textual import events

from isycode.tui import TUIApp
from isycode.user_defaults import UserDefaultsStore
from test_daily_tui import configure


def _stale_click(widget, index=0):
    return events.Click(
        widget, 0, 0, 0, 0, 1, False, False, False, 0, 0,
        style=Style(meta={"option": index}),
    )


def test_click_on_a_just_cleared_option_is_ignored(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)
    UserDefaultsStore().update(new_workspace="recurring")

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(120, 40)) as pilot:
            await app.wait_for_ready()
            base = app.screen_stack[0]
            listing = base.query_one("#queued-options")
            listing.add_options(["queued one"])
            await pilot.pause()
            listing.clear_options()
            listing.post_message(_stale_click(listing))
            await pilot.pause()
            await pilot.pause()
            assert listing.option_count == 0
            assert getattr(app, "_exception", None) is None
            assert app.is_running

    asyncio.run(scenario())


def test_a_click_on_a_live_option_still_selects_it(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)
    UserDefaultsStore().update(new_workspace="recurring")

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(120, 40)) as pilot:
            await app.wait_for_ready()
            base = app.screen_stack[0]
            listing = base.query_one("#queued-options")
            listing.add_options(["first", "second"])
            await pilot.pause()
            listing.post_message(_stale_click(listing, 1))
            await pilot.pause()
            assert listing.highlighted == 1
            assert getattr(app, "_exception", None) is None

    asyncio.run(scenario())
