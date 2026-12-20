"""Dialogs stay inside the main column and keep their copy readable.

A modal card used to be centered on the whole terminal, so it painted over the
right rail and clipped its labels. The onboarding copy also used to run past
the bottom of the card, cutting the sentence that explains what the choice
does. These tests pin the geometry that fixed both.
"""
import asyncio
import io

import pytest
from rich.console import Console
from textual.widgets import Button, OptionList

from isycode.tui import SidePanel, TUIApp
from isycode.tui_screens_grants import QuickStartScreen, WorkspaceModeScreen
from test_daily_tui import configure


def _overlap(first, second) -> int:
    """Columns shared by two regions."""
    return max(0, min(first.right, second.right) - max(first.x, second.x))


def _visible_text(app) -> list[str]:
    """What the terminal shows: the active screen over its dimmed base screens."""
    width, height = app.size
    console = Console(width=width, height=height, file=io.StringIO(), force_terminal=True,
                      color_system="truecolor", record=True, legacy_windows=False, safe_box=False)
    console.print(app.screen._compositor.render_update(
        full=True, screen_stack=app._background_screens))
    return console.export_text(styles=False).splitlines()


def _rail_text(app, rail) -> str:
    lines = _visible_text(app)[rail.region.y:rail.region.bottom]
    return "\n".join(line[rail.region.x:rail.region.right] for line in lines)


@pytest.mark.parametrize("screen_name", ["mode", "quick", "confirm"])
def test_modal_keeps_the_rail_visible_behind_the_overlay(tmp_path, monkeypatch, screen_name):
    """The rail stays on screen, dimmed, while a dialog sits over the chat.

    Reserving the rail as right padding on the ModalScreen made Textual paint
    those columns solid black: it only draws the dimmed base screen inside the
    modal screen's content region. The rail's own text must still be there.
    """
    from isycode.tui_screens_approval import ConfirmScreen

    configure(tmp_path, monkeypatch)

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            if not app.query_one(SidePanel).display:
                app.action_toggle_sidebar()
                await pilot.pause()
            rail = app.query_one(SidePanel)
            assert rail.display, "the rail must be visible for this geometry"
            before = _rail_text(app, rail)
            assert "Overvie" in before, before
            if screen_name == "quick":
                screen = QuickStartScreen(tmp_path, provider_ready=False)
            elif screen_name == "mode":
                screen = WorkspaceModeScreen(tmp_path)
            else:
                screen = ConfirmScreen("Trust this folder?", "Body", "Trust this folder")
            app.push_screen(screen)
            await pilot.pause()
            await pilot.pause()
            behind = _rail_text(app, rail)
            # The rail is still drawn, only tinted by the overlay: nothing is
            # blacked out. Its status rows may update meanwhile (the LSP check
            # finishes in the background), so compare structure, not every word.
            for label in ("Overvie", "Files", "Sentinel", "Workspace"):
                assert label in behind, behind
            drawn_before = [bool(line.strip("│ ")) for line in before.splitlines()]
            drawn_behind = [bool(line.strip("│ ")) for line in behind.splitlines()]
            assert drawn_behind == drawn_before, behind
            card = app.screen.query_one(".isy-dialog")
            assert _overlap(card.region, rail.region) == 0, (card.region, rail.region)
            app.pop_screen()
            await pilot.pause()

    asyncio.run(scenario())


@pytest.mark.parametrize("screen_name", ["mode", "quick"])
@pytest.mark.parametrize("size", [(140, 40), (120, 40)])
def test_modal_card_never_covers_the_right_rail(tmp_path, monkeypatch, screen_name, size):
    configure(tmp_path, monkeypatch)

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=size) as pilot:
            await pilot.pause()
            if not app.query_one(SidePanel).display:
                app.action_toggle_sidebar()
                await pilot.pause()
            rail = app.query_one(SidePanel)
            assert rail.display, "the rail must be visible for this geometry"
            screen = (QuickStartScreen(tmp_path, provider_ready=False)
                      if screen_name == "quick" else WorkspaceModeScreen(tmp_path))
            app.push_screen(screen)
            await pilot.pause()
            await pilot.pause()
            card = app.screen.query_one(".isy-dialog")
            assert _overlap(card.region, rail.region) == 0, (card.region, rail.region)
            # The dialog keeps a readable width instead of being squeezed.
            assert card.region.width >= 60, card.region
            app.pop_screen()
            await pilot.pause()

    asyncio.run(scenario())


@pytest.mark.parametrize("screen_name", ["mode", "quick"])
def test_onboarding_copy_fits_without_hiding_the_choice(tmp_path, monkeypatch, screen_name):
    configure(tmp_path, monkeypatch)

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            screen = (QuickStartScreen(tmp_path, provider_ready=False)
                      if screen_name == "quick" else WorkspaceModeScreen(tmp_path))
            app.push_screen(screen)
            await pilot.pause()
            await pilot.pause()
            copy = screen.query_one("#quick-start-copy" if screen_name == "quick"
                                    else "#workspace-mode-copy")
            options = screen.query_one(OptionList)
            # The copy is bounded by its own card, never by the terminal: a
            # long workspace path wraps, so the region may scroll, but the
            # choices and the buttons stay inside the terminal.
            assert copy.styles.max_height.value == 11, copy.styles.max_height
            assert screen.region.contains_region(copy.region)
            assert screen.region.y + screen.region.height <= 24, screen.region
            # Choices and both actions stay on screen at 80x24.
            assert screen.region.contains_region(options.region)
            for button in screen.query("Button"):
                assert screen.region.contains_region(button.region)
            assert options.content_size.height >= 2
            app.pop_screen()
            await pilot.pause()

    asyncio.run(scenario())


@pytest.mark.parametrize("screen_name", ["mode", "quick"])
def test_onboarding_survives_a_very_long_workspace_path(tmp_path, monkeypatch, screen_name):
    """CI and Windows paths wrap to many more lines than a short temp name.

    A long path must not push the choices or the buttons out of an 80x24
    terminal: the copy scrolls inside its own card instead. The monkeypatch is
    the fixture, not a fresh instance: an unreverted patch leaks into the rest
    of the session and breaks the tests that run after this one.
    """

    async def scenario():
        root = tmp_path.joinpath(*["segment-" + "x" * 40 for _ in range(3)])
        root.mkdir(parents=True)
        configure(root, monkeypatch)
        app = TUIApp()
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            screen = (QuickStartScreen(root, provider_ready=False)
                      if screen_name == "quick" else WorkspaceModeScreen(root))
            app.push_screen(screen)
            await pilot.pause()
            await pilot.pause()
            copy = screen.query_one("#quick-start-copy" if screen_name == "quick"
                                    else "#workspace-mode-copy")
            options = screen.query_one(OptionList)
            assert copy.styles.max_height.value == 11
            assert screen.region.y + screen.region.height <= 24, screen.region
            assert screen.region.contains_region(options.region)
            assert screen.region.contains_region(copy.region)
            for button in screen.query(Button):
                assert screen.region.contains_region(button.region)
            app.pop_screen()
            await pilot.pause()

    asyncio.run(scenario())


def test_confirm_screen_keeps_action_buttons_visible_at_80x24(tmp_path, monkeypatch):
    from isycode.tui_screens_approval import ConfirmScreen
    from isycode.workspace_trust import onboarding_brief

    configure(tmp_path, monkeypatch)

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            brief = onboarding_brief(
                root=tmp_path / "sample-project",
                mode="Classic",
                provider="nvidia",
                sends_workspace_context=True,
            )
            screen = ConfirmScreen(
                "Trust this folder?",
                brief,
                "Trust this folder",
                owner="workspace trust",
                scope=str(tmp_path / "sample-project"),
                duration="persistent workspace trust",
                not_granted="commits, secrets, authority changes",
            )
            app.push_screen(screen)
            await pilot.pause()
            await pilot.pause()
            assert screen.region.y + screen.region.height <= 24
            for button_id in ("#tailscale-cancel", "#tailscale-confirm"):
                button = screen.query_one(button_id, Button)
                assert screen.region.contains_region(button.region), (button_id, button.region, screen.region)
            app.pop_screen()
            await pilot.pause()

    asyncio.run(scenario())
