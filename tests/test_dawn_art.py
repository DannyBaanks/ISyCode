"""The lighthouse header as a living dot field (ascii.rest style)."""
import time

from rich.cells import cell_len

from isycode.dawn_art import DOT_GLYPHS, SCENE_GLYPHS, dot_lines
from isycode.startup_art import plan_landscape, render_landscape


def _frame(t, width=180, rows=36):
    columns, rows, box = plan_landscape(width, rows)
    return columns, rows, dot_lines(columns, rows, box, t)


def test_every_cell_is_one_dot_glyph_with_a_colour_on_a_dimmer_ground():
    columns, rows, lines = _frame(3.0)
    assert len(lines) == rows
    for line in lines:
        assert len(line.plain) == cell_len(line.plain) == columns
        assert set(line.plain) <= SCENE_GLYPHS
        for span in line.spans:
            assert span.style.color is not None and span.style.bgcolor is not None
    used = {char for line in lines for char in line.plain}
    assert used == set(DOT_GLYPHS), "the dither must use the whole dot ramp"


def test_still_frame_is_stable_and_motion_changes_only_some_cells():
    _, _, still_a = _frame(None)
    _, _, still_b = _frame(None)
    assert [l.markup for l in still_a] == [l.markup for l in still_b]
    _, _, early = _frame(1.0)
    _, _, late = _frame(5.0)
    early_cells = "".join(l.markup for l in early)
    late_cells = "".join(l.markup for l in late)
    assert early_cells != late_cells
    # The village itself stays put: most of the frame does not change.
    changed = sum(a != b for a, b in zip("".join(l.plain for l in early),
                                         "".join(l.plain for l in late)))
    assert changed < 0.25 * sum(len(l.plain) for l in early)


def test_lighthouse_beam_sweeps_to_both_sides_of_the_tower():
    from isycode.dawn_art import _beam_strength, _LANTERN
    right = (_LANTERN[0] + 250, _LANTERN[1] + 30)
    left = (_LANTERN[0] - 250, _LANTERN[1] + 30)
    assert _beam_strength(*right, 0.0) > 0.2 and _beam_strength(*left, 0.0) == 0
    assert _beam_strength(*left, 6.0) > 0.2 and _beam_strength(*right, 6.0) == 0
    # Facing the viewer the beam collapses to a glare around the lantern.
    assert _beam_strength(*right, 3.0) == 0 and _beam_strength(*left, 3.0) == 0


def test_animated_header_keeps_the_same_footprint_as_the_still_one():
    for width, budget in [(90, 40), (180, 36), (247, 36), (200, 8), (61, 9)]:
        still = render_landscape(width, budget).plain.splitlines()
        moving = render_landscape(width, budget, 7.25).plain.splitlines()
        assert len(still) == len(moving)
        assert [cell_len(line) for line in still] == [cell_len(line) for line in moving]


def test_a_frame_is_cheap_enough_to_animate():
    columns, rows, box = plan_landscape(247, 36)
    dot_lines(columns, rows, box, 0.0)
    started = time.perf_counter()
    for frame in range(8):
        dot_lines(columns, rows, box, frame * 0.25)
    assert (time.perf_counter() - started) / 8 < 0.08


def test_tui_animates_the_splash_and_stops_when_archived_or_motion_is_reduced(tmp_path, monkeypatch, capsys):
    import asyncio

    from test_daily_tui import configure
    from isycode.tui import TUIApp, plain_text

    configure(tmp_path, monkeypatch)

    async def scenario():
        app = TUIApp()
        app._animate_headless = True
        async with app.run_test(size=(160, 45)) as pilot:
            await app.wait_for_ready()
            await pilot.pause(0.3)
            board = app.query_one("#idle-board")
            assert app._landscape_timer is not None
            frames = set()
            for _ in range(12):
                await pilot.pause(0.3)
                frames.add(plain_text(board))
            assert len(frames) > 1, "the splash never changed"
            app._menu_motion_toggle({})                  # reduce motion
            await pilot.pause(0.6)
            assert app._landscape_timer is None
            still = plain_text(board)
            await pilot.pause(0.6)
            assert plain_text(board) == still
            app._menu_motion_toggle({})                  # motion back on
            await pilot.pause(0.3)
            assert app._landscape_timer is not None
            app._mount_user_turn("hola")
            await pilot.pause(0.8)
            assert app._landscape_timer is None and board.has_class("startup-archived")

    with capsys.disabled():
        asyncio.run(scenario())
