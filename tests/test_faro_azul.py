"""Faro Azul's generated frames and the welcome-board lifecycle."""

import os

import pytest
from rich.cells import cell_len

from isycode import startup_art as art


def test_atlas_is_complete_and_the_lantern_and_moon_stay_in_place():
    assert len(art._atlas()) == art.FRAME_COUNT
    assert len(art._unpack(art._atlas()[0])) == 600 * 240 * 3
    box = (0, 0, 1200, 480)
    frames = []
    for i in range(art.FRAME_COUNT):
        assert len(art._unpack(art._atlas()[i])) == 600 * 240 * 3
        pixels = art.frame_pixels(i, box, 90, 18)

        def brightness(x, y, pixels=pixels):
            offset = (y * 180 + x) * 3
            return sum(pixels[offset : offset + 3])

        assert brightness(84, 5) > 550
        assert brightness(153, 4) > 620
        frames.append(pixels)
    assert len(set(frames)) == art.FRAME_COUNT
    assert frames[0] == art.frame_pixels(art.FRAME_COUNT, box, 90, 18)

    # A disappearing train or a snapping beam should not give the seam a spike.
    def distance(a, b):
        return sum(abs(x - y) for x, y in zip(a, b))

    assert distance(frames[-1], frames[0]) <= max(map(distance, frames, frames[1:]))
    assert sum(frames[0][(7 * 180 + 130) * 3 : (7 * 180 + 131) * 3]) > sum(
        frames[30][(7 * 180 + 130) * 3 : (7 * 180 + 131) * 3]
    )


@pytest.mark.parametrize("width,rows", [(52, 8), (80, 12), (120, 36), (181, 21), (200, 8)])
def test_animated_strips_match_the_static_layout(width, rows):
    strips = art.animation_strips(width, rows, 0)
    assert [s.text for s in strips] == art.render_landscape(width, rows).plain.splitlines()
    assert all(cell_len(s.text) == s.cell_length == width for s in strips)
    _, _, (left, top, right, bottom) = art.plan_landscape(width, rows)
    assert left < 530 and right > 1052 and top == 0 and bottom >= 180


def test_every_changed_cell_is_repainted_including_the_centred_strip():
    for width, budget in [(181, 21), (200, 8)]:
        old, new = (art.animation_strips(width, budget, i) for i in (0, 1))
        regions = list(art.scene_changes(old, new, width))
        assert not list(art.scene_changes(new, new, width))
        assert len(regions) == len({r.y for r in regions})
        assert sum(r.width for r in regions) < width * len(new)
        for y, (a, b) in enumerate(zip(old, new)):
            x = 0
            for before, after in zip(a, b):
                if before != after:
                    assert any(r.contains(x, y) for r in regions)
                x += after.cell_length


@pytest.mark.asyncio
async def test_motion_only_repaints_the_visible_scene(tmp_path, monkeypatch):
    from isycode.tui import TUIApp
    from test_daily_tui import configure

    configure(tmp_path, monkeypatch)
    app = TUIApp()
    async with app.run_test(size=(184, 45)) as pilot:
        await app.wait_for_ready(timeout=30)
        await pilot.pause()
        board = app.query_one("#idle-board")
        assert board._scene_timer is None  # headless
        app._reduced_motion = False
        await board._advance_scene()
        await pilot.pause()
        assert board._scene_frame == 1
        n = len(board._scene_strips)
        assert n >= 8
        status = board.render_line(n).text
        assert board.render_line(3) == board._scene_strips[3].simplify()
        if directory := os.getenv("FARO_CAPTURE_DIR"):
            app.save_screenshot("Faro-terminal.svg", path=directory)
        board.add_class("modal-covered")
        await board._advance_scene()
        assert board._scene_frame == 1
        board.remove_class("modal-covered")
        app._reduced_motion = True
        await board._advance_scene()
        assert not board._scene_strips
        app._reduced_motion = False
        await pilot.pause()
        await board._advance_scene()
        assert board._scene_frame == 2 and board.render_line(n).text == status
        app._dismiss_idle()
        await board._advance_scene()
        assert not board._scene_strips and board._scene_timer is None
