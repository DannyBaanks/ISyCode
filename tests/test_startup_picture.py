"""The Christmas header as a real picture in terminals that can draw one."""

import base64
import re
import zlib

import pytest

from isycode import startup_art as art
from isycode import startup_picture as picture

KITTY = {"COLORTERM": "truecolor", "KITTY_WINDOW_ID": "1"}


@pytest.fixture
def kitty(monkeypatch):
    monkeypatch.setenv("ISYCODE_SEASON", "on")
    monkeypatch.setattr(picture, "_supported", True)
    monkeypatch.setattr(picture, "cell_size", lambda: (8, 18))


@pytest.mark.parametrize("env, asks", [
    (KITTY, True), ({"COLORTERM": "truecolor", "TERM": "xterm-kitty"}, True), ({}, False),
    ({"COLORTERM": "truecolor", "VTE_VERSION": "7600"}, False), ({**KITTY, "TMUX": "x"}, False),
    ({**KITTY, "SSH_CONNECTION": "x"}, False), ({**KITTY, "NO_COLOR": "1"}, False),
    ({**KITTY, "ISYCODE_CELLS": "sextants"}, False), ({"KITTY_WINDOW_ID": "1"}, False),
    ({"COLORTERM": "truecolor", "ISYCODE_CELLS": "image"}, True),
])
def test_only_asks_terminals_that_may_draw_pictures(env, asks):
    assert picture.wanted(env) is asks


def test_no_answer_means_no_picture(monkeypatch):
    monkeypatch.setattr(picture, "_supported", False)
    monkeypatch.setattr(picture, "wanted", lambda: True)
    for reply in (lambda: False, lambda: (_ for _ in ()).throw(OSError())):
        monkeypatch.setattr(picture, "_ask", reply)
        assert picture.probe() is False and not picture.available()


def test_marks_are_kittys_table():
    assert len(set(picture.MARKS)) == 297
    assert [ord(picture.MARKS[i]) for i in (0, 1, 2, 296)] == [0x305, 0x30D, 0x30E, 0x1D244]


def test_every_kind_of_frame_travels_whole():
    start, end, _, chunks = picture._atlas(picture.PICTURE_PATH)
    assert (start, end) == (art.TITLE_START, art.TITLE_END)
    assert len(chunks) == art.FRAME_COUNT + len(art.FLYBY)
    seen = set()
    for frame in (0, 1, start, start + 3, art.FLYBY.start + 9, art.FLYBY.start + 9 + art.FRAME_COUNT):
        palette, pixels = picture.frame_indices(frame % art.FRAME_COUNT, art._chunk(frame))
        assert len(palette) == 768 and len(pixels) == picture.WIDTH * picture.HEIGHT
        data = picture.png(palette, pixels)
        sent = picture.transmit(picture.IMAGES[0], 150, 27, data)
        parts = re.findall("\x1b_G([^;]*);([^\x1b]*)\x1b\\\\", sent)
        assert max(len(body) for _, body in parts) <= 4096
        assert "U=1" in parts[0][0] and "c=150,r=27" in parts[0][0]
        assert [keys[-1] for keys, _ in parts] == ["1"] * (len(parts) - 1) + ["0"]
        assert base64.b64decode("".join(body for _, body in parts)) == data
        start_of_data = data.index(b"IDAT") + 4
        rows = zlib.decompressobj().decompress(data[start_of_data:])
        assert rows[1:1201] == pixels[:1200]
        seen.add(pixels)
    assert len(seen) == 6  # the sleigh's take differs from the usual one


@pytest.mark.parametrize("width, rows", [(150, 36), (100, 30), (60, 20), (180, 12)])
def test_picture_fills_the_same_cells_as_the_text(kitty, width, rows):
    for frame in (0, 25):
        data, strips = art.picture_strips(width, rows, frame, picture.IMAGES[1])
        assert data.startswith("\x1b_Ga=T,U=1,i=1425631")
        assert len(strips) == len(art.render_landscape(width, rows).plain.splitlines())
        assert {strip.cell_length for strip in strips} == {width}
        first = next(segment for segment in strips[0] if segment.text.strip())
        assert first.style.color.triplet == (0x15, 0xC0, 0xDF)
        # A dialog may cut a row anywhere: each cell keeps its three code points.
        for cut in range(1, width):
            left, right = strips[2].divide([cut, width])
            assert left.cell_length == cut and len(left.text) == 3 * cut
            assert right.text.startswith("\U0010eeee")


def test_too_wide_a_grid_and_a_damaged_atlas_fall_back(kitty, monkeypatch, tmp_path):
    assert picture.grid(300, (0, 0, 1200, 480), (8, 18)) is None
    broken = tmp_path / "broken.rgbz"
    broken.write_bytes(picture.PICTURE_PATH.read_bytes()[:5000])
    monkeypatch.setattr(picture, "PICTURE_PATH", broken)
    assert not art.uses_picture() and art.plan_landscape(150)


def test_later_loops_reuse_the_drawn_cells(monkeypatch):
    monkeypatch.setenv("ISYCODE_SEASON", "on")
    monkeypatch.setenv("ISYCODE_CELLS", "sextants")
    first = art.animation_strips(60, 12, 3)
    monkeypatch.setattr(art, "frame_pixels", None)
    assert art.animation_strips(60, 12, 3 + art.FRAME_COUNT) == first


@pytest.mark.asyncio
async def test_board_swaps_two_images_and_frees_them(tmp_path, monkeypatch, kitty):
    from test_daily_tui import configure

    from isycode.tui import TUIApp

    configure(tmp_path, monkeypatch)
    app = TUIApp()
    async with app.run_test(size=(184, 45)) as pilot:
        await app.wait_for_ready(timeout=30)
        board = app.query_one("#idle-board")
        settled = 0
        for _ in range(100):  # the first layout pass measures a narrower board
            settled = settled + 1 if board._visible_grid() else 0
            if settled == 6:
                break
            await pilot.pause(0.05)
        sent = []
        monkeypatch.setattr(board, "_to_terminal", sent.append)
        await board._advance_scene()
        await board._advance_scene()
        assert [re.search(r"i=(\d+)", data)[1] for data in sent] == [str(image) for image in picture.IMAGES]
        assert "\U0010eeee" in board.render_line(3).text
        # Nobody is looking: the frame stays and nothing is sent.
        app.app_focus = False
        await board._advance_scene()
        assert len(sent) == 2 and board._scene_frame == 2
        app.app_focus = True
        # Reduced motion keeps the picture, still, on the first frame.
        app._reduced_motion = True
        await board._advance_scene()
        await board._advance_scene()
        assert len(sent) == 3 and board._scene_frame == 0 and board._scene_image
        app._dismiss_idle()
        await board._advance_scene()
        assert sent[-1] == picture.forget() and not board._scene_image
        assert "\U0010eeee" not in board.render_line(3).text
