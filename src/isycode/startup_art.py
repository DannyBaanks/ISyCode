"""Faro Azul, a responsive header compiled from ISyVG paths.

Quadrant cells (four quarters, two colours each) keep the source proportions
at twice the horizontal detail of half blocks. The scene is drawn only
where it stays legible: a wide chat gets the whole panorama, a narrow one
gets the lighthouse and the moon at a readable scale, a shallow one gets a
centred strip, and a chat too small for any of those gets no picture at all.
"""

from __future__ import annotations

import struct
import zlib
from functools import lru_cache
from pathlib import Path

from rich.cells import cell_len
from rich.text import Text

from isycode.terminal_art import _box_resize, quadrant_lines, sample_region

RASTER_PATH = Path(__file__).resolve().parent / "assets" / "isycode_landscape.rgbz"
FRAME_PATH = RASTER_PATH.with_name("faro_azul.rgbz")
FRAME_COUNT = 80
FRAME_SECONDS = 16 / FRAME_COUNT
# The beam faces us while the signature is drawn over the village.
TITLE_START, TITLE_END = 15, 35
_HEADER = struct.Struct(">8sHHHHH")
_WIDTH, _HEIGHT = 600, 240
# Header height ceiling; the chat can request a smaller viewport.
MAX_SCENE_ROWS = 36
# Below this grid the scene is a smear of cells, so it is not drawn.
MIN_SCENE_COLUMNS = 52
MIN_SCENE_ROWS = 8
# Half-cell pixels per source pixel. Shrinking the whole panorama further
# turns it to noise, so narrower chats crop toward the lighthouse instead.
_MIN_SCALE = 0.08
# Source rows that hold the moon, the lantern, its beam and the peaks. A
# shallow header narrows before it shows less than this band.
_SKY_BAND = 180
# Where a horizontal crop sits between the left edge (0) and the right (1):
# far enough right to keep both the lighthouse and the moon.
_CROP_ANCHOR = 0.86


def source_size() -> tuple[int, int]:
    # Layout uses the vector canvas. The terminal atlas is stored at half size.
    return _WIDTH * 2, _HEIGHT * 2


@lru_cache(maxsize=1)
def _atlas():
    data = memoryview(FRAME_PATH.read_bytes())
    if _HEADER.unpack_from(data) != (
        b"ISYFARO3", _WIDTH, _HEIGHT, FRAME_COUNT, TITLE_START, TITLE_END
    ):
        raise ValueError("invalid lighthouse atlas")
    sizes = struct.unpack_from(f">{FRAME_COUNT}I", data, _HEADER.size)
    start = _HEADER.size + 4 * FRAME_COUNT
    if start + sum(sizes) != len(data):
        raise ValueError("incomplete lighthouse atlas")
    chunks = []
    for size in sizes:
        chunks.append(data[start : start + size])
        start += size
    return chunks


def _unpack(chunk) -> bytes:
    decoder = zlib.decompressobj()
    rgb = decoder.decompress(chunk, _WIDTH * _HEIGHT * 3 + 1)
    if len(rgb) != _WIDTH * _HEIGHT * 3 or not decoder.eof or decoder.unused_data:
        raise ValueError("invalid lighthouse frame")
    return rgb


@lru_cache(maxsize=2)
def _base(index: int) -> int:
    return int.from_bytes(_unpack(_atlas()[index]), "little")


def frame_pixels(frame, box, columns, rows):
    """Read a random-access delta, then average in linear light for this grid."""
    try:
        index = frame % FRAME_COUNT
        rgb = _unpack(_atlas()[index])
        keyframe = TITLE_START if TITLE_START <= index <= TITLE_END else 0
        if index != keyframe:
            rgb = (int.from_bytes(rgb, "little") ^ _base(keyframe)).to_bytes(len(rgb), "little")
    except (OSError, ValueError, struct.error, zlib.error):
        return sample_region(RASTER_PATH, box, 2 * columns, 2 * rows)
    left, top, right, bottom = (v // 2 for v in box)
    if left == 0 and right == _WIDTH:
        cropped = rgb[top * _WIDTH * 3 : bottom * _WIDTH * 3]
    else:
        cropped = b"".join(
            rgb[3 * (i * _WIDTH + left) : 3 * (i * _WIDTH + right)] for i in range(top, bottom)
        )
    return _box_resize(right - left, bottom - top, cropped, columns * 2, rows * 2)


def plan_landscape(
    width: int, max_rows: int | None = None
) -> tuple[int, int, tuple[int, int, int, int]] | None:
    """Columns, rows and source rectangle for this budget, or None when it cannot be legible."""
    width = int(width)
    limit = MAX_SCENE_ROWS if max_rows is None else min(MAX_SCENE_ROWS, int(max_rows))
    if width < MIN_SCENE_COLUMNS or limit < MIN_SCENE_ROWS:
        return None
    source_width, source_height = source_size()
    scale = max(width / source_width, _MIN_SCALE)
    scale = min(scale, limit * 2 / _SKY_BAND)
    columns = min(width, max(1, round(source_width * scale)))
    rows = min(limit, max(1, int(source_height * scale / 2)))
    crop_width = min(source_width, max(1, round(columns / scale)))
    crop_height = min(source_height, max(1, round(rows * 2 / scale)))
    left = round((source_width - crop_width) * _CROP_ANCHOR)
    return columns, rows, (left, 0, left + crop_width, crop_height)


def landscape_fits(width: int, max_rows: int | None = None) -> bool:
    return plan_landscape(width, max_rows) is not None


@lru_cache(maxsize=16384)
def _cell(quarters: bytes):
    """Stationary quarters share both glyph and true-colour style across frames."""
    from rich.segment import Segment
    from rich.style import Style

    (line,) = quadrant_lines(1, 1, quarters)
    return Segment(line.plain, Style.parse(line.spans[0].style))


def _camera_box(box, frame):
    """Ease tight crops out to fit the lettering without cutting away the village."""
    index = frame % FRAME_COUNT
    distance = max(0, TITLE_START - index, index - TITLE_END)
    if distance >= 8:
        return box
    left, top, right, bottom = box
    width = max(950, right - left)
    centre = _WIDTH  # Half of the 1200-unit vector canvas.
    target = centre - width // 2, top, centre + width // 2, max(292, bottom)
    u = 1 - distance / 8
    ease = u * u * (3 - 2 * u)
    return tuple(round(a + (b - a) * ease) for a, b in zip(box, target))


def animation_strips(width: int, budget: int, frame: int):
    """Paint just the picture, leaving Textual's layout and status text untouched."""
    from rich.segment import Segment
    from textual.strip import Strip

    plan = plan_landscape(width, budget)
    if not plan:
        return ()
    columns, rows, box = plan
    box = _camera_box(box, frame)
    pixels = frame_pixels(frame, box, columns, rows)
    gap = width - columns
    stride = columns * 6
    strips = []
    for row in range(rows):
        start = row * stride * 2
        cells = [
            _cell(pixels[i : i + 6] + pixels[i + stride : i + stride + 6])
            for i in range(start, start + stride, 6)
        ]
        if gap:
            cells.insert(0, Segment(" " * (gap // 2)))
            cells.append(Segment(" " * (gap - gap // 2)))
        strips.append(Strip(cells, width))
    return tuple(strips)


def scene_changes(previous, current, width):
    """One dirty span per row. Textual emits the row prefix for each separate span."""
    from textual.geometry import Region

    if len(previous) != len(current):
        yield Region(0, 0, width, len(current))
        return
    for y, (old, new) in enumerate(zip(previous, current)):
        start = end = x = 0
        # Both strips have the same margins and one segment per picture cell.
        for before, after in zip(old, new):
            length = after.cell_length
            if before is not after and before != after:
                if not end:
                    start = x
                end = x + length
            x += length
        if end:
            yield Region(start, y, end - start, 1)


@lru_cache(maxsize=8)
def _scene_lines(columns: int, rows: int, box: tuple[int, int, int, int]) -> tuple[Text, ...]:
    return tuple(quadrant_lines(columns, rows, frame_pixels(0, box, columns, rows)))


def render_landscape(width: int, max_rows: int | None = None) -> Text:
    """The scene centred in ``width`` cells, or an empty Text when it does not fit."""
    plan = plan_landscape(width, max_rows)
    result = Text()
    if plan is None:
        return result
    columns, rows, box = plan
    lines = _scene_lines(columns, rows, box)
    for index, line in enumerate(lines):
        gap = int(width) - cell_len(line.plain)
        if gap > 0:
            result.append(" " * (gap // 2))
        result.append(line)
        if gap > 0:
            result.append(" " * (gap - gap // 2))
        if index < len(lines) - 1:
            result.append("\n")
    return result


__all__ = [
    "MAX_SCENE_ROWS",
    "MIN_SCENE_COLUMNS",
    "MIN_SCENE_ROWS",
    "RASTER_PATH",
    "landscape_fits",
    "plan_landscape",
    "render_landscape",
    "source_size",
]
