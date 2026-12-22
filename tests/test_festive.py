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
    store = UserDefaultsStore(tmp_path)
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
        assert festive.BULB in top() and prompt._garland_timer is None  # headless: no blink
        first = [s.style for s in app.screen._compositor.render_strips()[prompt.region.y]]
        prompt._blink_garland()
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
