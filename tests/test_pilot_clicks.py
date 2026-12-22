"""The suite's clicks wait for a dialog that is still being laid out."""
from __future__ import annotations

import asyncio

from textual.app import App, ComposeResult
from textual.widgets import Button, Static


class Settling(App):
    """A button pushed down a few rows, step by step, as a slow layout does."""

    CSS = "#above { height: 1; }"

    def __init__(self) -> None:
        super().__init__()
        self.presses = 0

    def compose(self) -> ComposeResult:
        yield Static("", id="above")
        yield Button("Confirm", id="confirm")

    def start_moving(self) -> None:
        for step in range(1, 5):
            self.set_timer(0.02 * step, lambda rows=1 + 4 * step: self.grow(rows))

    def grow(self, rows: int) -> None:
        self.query_one("#above").styles.height = rows

    def on_button_pressed(self) -> None:
        self.presses += 1


def test_a_click_lands_on_a_button_that_was_still_moving():
    async def scenario():
        app = Settling()
        async with app.run_test(size=(80, 30)) as pilot:
            await pilot.pause()
            before = app.query_one("#confirm").region
            app.start_moving()
            assert await pilot.click("#confirm")
            await pilot.pause()
            assert app.query_one("#confirm").region != before
            assert app.presses == 1

    asyncio.run(scenario())


def test_a_hidden_button_is_still_reported_as_missed():
    async def scenario():
        app = Settling()
        async with app.run_test(size=(80, 30)) as pilot:
            app.query_one("#confirm").display = False
            await pilot.pause()
            assert not await pilot.click("#confirm")
            assert app.presses == 0

    asyncio.run(scenario())
