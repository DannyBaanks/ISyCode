"""The seasonal village, the sextant cells and the lights on a frame's own border."""

from datetime import date

import pytest
from rich.cells import cell_len
from rich.segment import Segment
from rich.style import Style

from isycode import festive
from isycode import startup_art as art
from isycode.terminal_art import cell_rows, sextant_cell
from isycode.user_defaults import UserDefaultsStore

BOX = (0, 0, 1200, 480)


@pytest.fixture
def december(monkeypatch):
    monkeypatch.setenv("ISYCODE_SEASON", "on")


def test_season_dates_and_override(monkeypatch):
    assert all(map(festive.in_season, (date(2026, 12, 1), date(2026, 12, 31), date(2027, 1, 6))))
    assert not any(map(festive.in_season, (date(2026, 11, 30), date(2027, 1, 7), date(2026, 6, 1))))
    monkeypatch.setattr(festive, "in_season", lambda day: True)
    monkeypatch.setattr(festive, "_allowed", True)
    assert not festive.active()  # the suite's own override
    monkeypatch.delenv("ISYCODE_SEASON")
    assert festive.active()
    festive.allow(False)
    assert not festive.active()
    monkeypatch.setenv("ISYCODE_SEASON", "on")
    assert festive.active()


def test_preference_round_trips_and_rejects_other_types(tmp_path):
    # A folder the store creates itself: on Windows pytest's own is not private.
    store = UserDefaultsStore(tmp_path / "state")
    assert store.load()["festive_lights"] is True
    store.update(festive_lights=False)
    assert store.load()["festive_lights"] is False
    with pytest.raises(ValueError):
        store.update(festive_lights="yes")


@pytest.mark.parametrize("env,rows", [
    ({}, 2), ({"VTE_VERSION": "7600"}, 3), ({"VTE_VERSION": "5202"}, 2), ({"VTE_VERSION": "x"}, 2),
    ({"KITTY_WINDOW_ID": "1"}, 3), ({"TERM": "foot"}, 3),
    ({"VTE_VERSION": "7600", "ISYCODE_CELLS": "quadrants"}, 2), ({"ISYCODE_CELLS": "sextants"}, 3),
])
def test_sextants_only_where_the_terminal_draws_them(monkeypatch, env, rows):
    for name in ("ISYCODE_CELLS", "VTE_VERSION", "KITTY_WINDOW_ID", "GHOSTTY_RESOURCES_DIR",
                 "WEZTERM_PANE", "TERM"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    assert cell_rows() == rows


def test_sextant_glyphs_match_their_unicode_names():
    import unicodedata

    white, black = b"\xff" * 3, bytes(3)
    for mask in range(1, 63, 2):
        glyph, style = sextant_cell(b"".join(white if mask >> i & 1 else black for i in range(6)))
        lit = "".join(str(i + 1) for i in range(6) if mask >> i & 1)
        assert glyph == "▌" if lit == "135" else unicodedata.name(glyph) == f"BLOCK SEXTANT-{lit}"
        assert style == "#ffffff on #000000" and cell_len(glyph) == 1
    assert sextant_cell(b"\x20" * 18)[1] == "#202020 on #202020"


def test_festive_atlas_is_whole_and_differs_from_the_everyday_one(december):
    assert art.scene_path() == art.FESTIVE_PATH
    for index in range(art.FRAME_COUNT):
        assert len(art._unpack(art._atlas(art.FESTIVE_PATH)[index])) == 600 * 240 * 3
    festive_scene = art.frame_pixels(0, BOX, 90, 18, path=art.FESTIVE_PATH)
    assert festive_scene != art.frame_pixels(0, BOX, 90, 18)


def test_the_sleigh_visits_one_loop_in_four_and_only_the_sky():
    def shot(frame):
        return art.frame_pixels(frame, BOX, 90, 18, path=art.FESTIVE_PATH)

    middle = art.FLYBY[len(art.FLYBY) // 2]
    visit, usual = shot(middle), shot(middle + art.FRAME_COUNT)
    assert visit != usual
    assert usual == shot(middle + 2 * art.FRAME_COUNT) == shot(middle - art.FRAME_COUNT)
    assert visit == shot(middle + art.LOOP_FRAMES)
    # Below the skyline only a faint reflection crosses the bay.
    gap = [abs(a - b) for a, b in zip(visit, usual)]
    assert max(gap[: 8 * 540]) > 100 and max(gap[8 * 540 :]) < 32
    outside = art.FLYBY.start - 1
    assert shot(outside) == shot(outside + art.FRAME_COUNT)


def test_the_festive_night_stays_dark_behind_a_bright_title():
    frames = [art.frame_pixels(i, BOX, 90, 18, path=art.FESTIVE_PATH) for i in range(art.FRAME_COUNT)]
    exposure = [sum(frame) / len(frame) for frame in frames]
    assert max(exposure) < 1.2 * min(exposure)

    def lettering(frame):
        # Warm, bright pixels where the letters stand.
        pixels = (frame[3 * (180 * y + x) :][:3] for y in range(15, 25) for x in range(42, 140))
        return sum(red > 200 and red > blue + 40 for red, _, blue in pixels)

    assert lettering(frames[art.TITLE_END - 4]) > lettering(frames[0]) + 100


@pytest.mark.parametrize("width,rows", [(52, 8), (80, 12), (120, 36), (200, 8)])
def test_the_camera_shows_the_whole_festive_title(width, rows):
    _, _, box = art.plan_landscape(width, rows)
    left, top, right, bottom = art._camera_box(box, art.TITLE_START, 344)
    assert left <= 260 and right >= 960 and top <= 165 and 344 <= bottom <= 480
    assert art._camera_box(box, art.TITLE_START - 8, 344) == box


def test_damaged_festive_atlas_falls_back_to_the_everyday_village(tmp_path):
    broken = tmp_path / "broken.rgbz"
    broken.write_bytes(b"nope")
    for path in (broken, tmp_path / "missing.rgbz"):
        assert art.frame_pixels(3, BOX, 60, 12, path=path) == art.frame_pixels(3, BOX, 60, 12)


@pytest.mark.parametrize("width,rows", [(52, 8), (80, 12), (181, 21), (200, 8)])
def test_sextant_strips_keep_the_layout(december, monkeypatch, width, rows):
    monkeypatch.setenv("ISYCODE_CELLS", "sextants")
    strips = art.animation_strips(width, rows, 0)
    assert [s.text for s in strips] == art.render_landscape(width, rows).plain.splitlines()
    assert all(cell_len(s.text) == s.cell_length == width for s in strips)
    assert any("\U0001fb00" <= char <= "\U0001fb3b" for s in strips for char in s.text)
    monkeypatch.setenv("ISYCODE_CELLS", "quadrants")
    assert len(art.animation_strips(width, rows, 0)) == len(strips)


def test_bulbs_replace_only_wire_and_line_up_across_partial_repaints():
    style = Style(color="#484650", bgcolor="#101010")
    row = [Segment("╭", style), Segment("─" * 10 + " Title ─ ok " + "─" * 30, style), Segment("╮", style)]
    text = "".join(s.text for s in row)
    lit = festive.string_lights(row, 0, len(text), 0)
    drawn = "".join(s.text for s in lit)
    assert len(drawn) == len(text) and drawn.count(festive.BULB) >= 4
    assert all(a == b or (a, b) == ("─", festive.BULB) for a, b in zip(text, drawn))
    assert all(s.style.bgcolor == style.bgcolor for s in lit)
    part = festive.string_lights([Segment(text[13:], style)], 13, len(text), 0)
    assert "".join(s.text for s in part) == drawn[13:]
    colours = [[s.style.color.name for s in festive.string_lights(row, 0, len(text), phase)
                if s.text == festive.BULB] for phase in (None, 0, 1, 2)]
    assert len({tuple(c) for c in colours}) == 4
    assert not set(colours[0]) & set(festive._DIMMED)


@pytest.mark.asyncio
async def test_lights_take_no_room_and_follow_the_setting(tmp_path, monkeypatch, december):
    from isycode.tui import TUIApp
    from test_daily_tui import configure

    configure(tmp_path, monkeypatch)
    app = TUIApp()
    async with app.run_test(size=(120, 40)) as pilot:
        await app.wait_for_ready(timeout=30)
        await pilot.pause()
        prompt = app.query_one("#prompt-input")

        def top():
            from textual.geometry import Region
            return prompt.render_lines(Region(0, 0, prompt.outer_size.width, 1))[0].text

        size = prompt.outer_size
        assert festive.BULB in top() and app._lights.timer is None  # headless: no blink
        first = [s.style for s in app.screen._compositor.render_strips()[prompt.region.y]]
        app._lights.beat()
        await pilot.pause()
        second = [s.style for s in app.screen._compositor.render_strips()[prompt.region.y]]
        assert first != second
        app._ascii_only = True
        assert festive.BULB not in top()
        app._ascii_only = False
        monkeypatch.delenv("ISYCODE_SEASON")
        monkeypatch.setattr(festive, "in_season", lambda day: True)
        monkeypatch.setattr(festive, "_allowed", True)
        assert festive.BULB in top()
        app._menu_festive_toggle({})
        assert festive.BULB not in top() and prompt.outer_size == size
        assert UserDefaultsStore().load()["festive_lights"] is False


@pytest.mark.asyncio
async def test_lights_hang_on_every_frame_but_never_on_a_decision(tmp_path, monkeypatch, december):
    from textual.app import App
    from textual.containers import Vertical, VerticalScroll
    from textual.screen import ModalScreen
    from textual.widgets import Button, Static

    class QuickHelpScreen(ModalScreen):
        def compose(self):
            yield Static("help", id="card")

    class NewConsentScreen(QuickHelpScreen):
        pass

    class Frames(App):
        CSS = """
        Static, Vertical, Button { width: 40; height: 3; border: round white; }
        #under { border: none; border-bottom: solid white; }
        #small { width: 12; } #plain { border: none; } #far { margin-top: 60; }
        """

        def compose(self):
            with VerticalScroll():
                yield Static("a", id="box")
                yield Static("b", id="under")
                yield Static("c", id="small")
                yield Static("d", id="plain")
                yield Button("e", id="button")
                yield Vertical(id="group")
                yield Static("f", id="far")

    app = Frames()
    async with app.run_test(size=(60, 30)) as pilot:
        def rows():
            app.screen.refresh()
            return ["".join(s.text for s in strip) for strip in app.screen._compositor.render_strips()]

        assert not any(festive.BULB in row for row in rows())  # not installed: another app's frames
        lights = festive.install(app)
        await pilot.pause()

        def lit():
            return {w.id for w in app.screen.query("*") if w.id and w.region.bottom <= 30
                    and any(festive.BULB in row for row in rows()[max(w.region.y, 0):w.region.bottom])}

        assert lit() == {"box", "under", "group"}
        assert festive.BULB in rows()[app.query_one("#under").region.bottom - 1]
        assert "far" not in {w.id for w in lights._painted}
        for _ in range(3):
            lights.beat()
            await pilot.pause()
            assert {"box", "under", "group"} <= {w.id for w in lights._painted}
        app.push_screen(NewConsentScreen())
        await pilot.pause()
        card = app.screen.query_one("#card")
        assert festive.BULB not in card.render_lines(card.size.region)[0].text
        app.pop_screen()
        app.push_screen(QuickHelpScreen())
        await pilot.pause()
        card = app.screen.query_one("#card")
        assert festive.BULB in card.render_lines(card.size.region)[0].text


def test_no_screen_that_asks_for_consent_is_lit():
    import importlib
    import pkgutil

    import isycode
    from isycode.tui_screens_approval import ApprovalScreen
    from textual.screen import ModalScreen

    for name in ("tui", "bridge_tools", "case_screen", "file_preview", "hive_mailbox_tui", "rtk_tui",
                 "tui_app_rail", "tui_chat_copy", "tui_copy", "work_list"):
        importlib.import_module(f"isycode.{name}")
    for info in pkgutil.iter_modules(isycode.__path__):
        if info.name.startswith("tui_screens"):
            importlib.import_module(f"isycode.{info.name}")

    def below(cls):
        for child in cls.__subclasses__():
            yield child
            yield from below(child)

    screens = {c.__name__: c for c in below(ModalScreen) if c.__module__.startswith("isycode.")}
    assert festive.LIT_SCREENS <= set(screens)
    assert not any(issubclass(screens[name], ApprovalScreen) for name in festive.LIT_SCREENS)
    assert not any(word in name for name in festive.LIT_SCREENS
                   for word in ("Approval", "Confirm", "Consent", "Grant", "Warning", "Access"))
