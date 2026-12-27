"""Faro Azul, a responsive header compiled from ISyVG paths.

Each cell holds two colours over four quarters, or over six parts where the
terminal draws sextants. In December the village is dressed for Christmas, and
kitty shows it as a real picture. The scene is drawn only where it stays legible: a wide chat gets the whole panorama, a narrow one
gets the lighthouse and the moon at a readable scale, a shallow one crops like
a PNG cover instead of letterboxing, and a chat too small for any of those
gets no picture at all.
"""

from __future__ import annotations

import struct
import zlib
from functools import lru_cache
from pathlib import Path

from rich.cells import cell_len
from rich.text import Text

from isycode import festive, startup_picture
from isycode.terminal_art import (
    _box_resize,
    cell_rows,
    quadrant_lines,
    sample_region,
    sextant_cell,
)

RASTER_PATH = Path(__file__).resolve().parent / "assets" / "isycode_landscape.rgbz"
FRAME_PATH = RASTER_PATH.with_name("faro_azul.rgbz")
FESTIVE_PATH = RASTER_PATH.with_name("faro_navidad.rgbz")
FRAME_COUNT = 80
FRAME_SECONDS = 16 / FRAME_COUNT
# The beam faces us while the signature is drawn over the village.
TITLE_START, TITLE_END = 15, 35
# The festive atlas keeps a second take of these frames, with Santa's sleigh.
# It replaces the usual one on the first loop and then every fourth.
FLYBY = range(48, 73)
FLYBY_LOOPS = 4
LOOP_FRAMES = FRAME_COUNT * FLYBY_LOOPS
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
# Where a horizontal crop sits between the left edge (0) and the right (1):
# far enough right to keep both the lighthouse and the moon.
_CROP_ANCHOR = 0.86


def source_size() -> tuple[int, int]:
    # Layout uses the vector canvas. The terminal atlas is stored at half size.
    return _WIDTH * 2, _HEIGHT * 2


def scene_path() -> Path:
    return FESTIVE_PATH if festive.active() else FRAME_PATH


@lru_cache(maxsize=2)
def _atlas(path: Path = FRAME_PATH):
    data = memoryview(path.read_bytes())
    magic, width, height, count, *title = _HEADER.unpack_from(data)
    if (magic, width, height, title) != (
        b"ISYFARO3", _WIDTH, _HEIGHT, [TITLE_START, TITLE_END]
    ) or count not in (FRAME_COUNT, FRAME_COUNT + len(FLYBY)):
        raise ValueError("invalid lighthouse atlas")
    sizes = struct.unpack_from(f">{count}I", data, _HEADER.size)
    start = _HEADER.size + 4 * count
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
def _base(path: Path, index: int) -> int:
    return int.from_bytes(_unpack(_atlas(path)[index]), "little")


def _chunk(frame: int) -> int:
    """Where the festive atlases keep this frame: the sleigh's take goes after the loop."""
    index = frame % FRAME_COUNT
    visit = index in FLYBY and frame % LOOP_FRAMES < FRAME_COUNT
    return FRAME_COUNT + index - FLYBY.start if visit else index


def _frame(path: Path, frame: int) -> bytes:
    index = frame % FRAME_COUNT
    chunks = _atlas(path)
    rgb = _unpack(chunks[_chunk(frame) if len(chunks) > FRAME_COUNT else index])
    keyframe = TITLE_START if TITLE_START <= index <= TITLE_END else 0
    if index != keyframe:
        rgb = (int.from_bytes(rgb, "little") ^ _base(path, keyframe)).to_bytes(len(rgb), "little")
    return rgb


def frame_pixels(frame, box, columns, rows, *, tall=2, path=None):
    """Read a random-access delta, then average in linear light for this grid.

    ``tall`` is the number of pixel rows per cell. A damaged festive atlas
    falls back to the everyday one, and that one to the still raster.
    """
    rgb = None
    for source in dict.fromkeys((path or FRAME_PATH, FRAME_PATH)):
        try:
            rgb = _frame(source, frame)
            break
        except (OSError, ValueError, struct.error, zlib.error):
            continue
    if rgb is None:
        return sample_region(RASTER_PATH, box, 2 * columns, tall * rows)
    left, top, right, bottom = (v // 2 for v in box)
    if left == 0 and right == _WIDTH:
        cropped = rgb[top * _WIDTH * 3 : bottom * _WIDTH * 3]
    else:
        cropped = b"".join(
            rgb[3 * (i * _WIDTH + left) : 3 * (i * _WIDTH + right)] for i in range(top, bottom)
        )
    return _box_resize(right - left, bottom - top, cropped, columns * 2, rows * tall)


def uses_picture() -> bool:
    return festive.active() and startup_picture.available()


def _cell_aspect() -> float:
    """Height of a cell over its width. Drawn cells assume 2; a picture needs the real one."""
    cell = startup_picture.cell_size() if uses_picture() else None
    return min(3.0, max(1.5, cell[1] / cell[0])) if cell else 2.0


def plan_landscape(
    width: int, max_rows: int | None = None
) -> tuple[int, int, tuple[int, int, int, int]] | None:
    """Columns, rows and source rectangle for this budget, or None when it cannot be legible."""
    width = int(width)
    limit = MAX_SCENE_ROWS if max_rows is None else min(MAX_SCENE_ROWS, int(max_rows))
    if width < MIN_SCENE_COLUMNS or limit < MIN_SCENE_ROWS:
        return None
    source_width, source_height = source_size()
    aspect = _cell_aspect()
    # Cover, like a PNG background: the crop gives way before the sides do, so
    # a wide, shallow header crops the scene instead of letterboxing it with
    # empty margins on both sides.
    scale = max(width / source_width, _MIN_SCALE)
    columns = min(width, max(1, round(source_width * scale)))
    rows = min(limit, max(1, int(source_height * scale / aspect)))
    crop_width = min(source_width, max(1, round(columns / scale)))
    crop_height = min(source_height, max(1, round(rows * aspect / scale)))
    left = round((source_width - crop_width) * _CROP_ANCHOR)
    return columns, rows, (left, 0, left + crop_width, crop_height)


def landscape_fits(width: int, max_rows: int | None = None) -> bool:
    return plan_landscape(width, max_rows) is not None


def _packed_cell(parts: bytes) -> bytes:
    """Nine bytes: the glyph's code point and the two colours of the cell."""
    if len(parts) == 18:
        glyph, style = sextant_cell(parts)
    else:
        (line,) = quadrant_lines(1, 1, parts)
        glyph, style = line.plain, line.spans[0].style
    return ord(glyph).to_bytes(3, "big") + bytes.fromhex(style[1:7] + style[12:18])


@lru_cache(maxsize=16384)
def _cell(packed: bytes):
    """Stationary cells share both glyph and true-colour style across frames."""
    from rich.color import Color
    from rich.segment import Segment
    from rich.style import Style

    glyph = chr(int.from_bytes(packed[:3], "big"))
    return Segment(glyph, Style(color=Color.from_rgb(*packed[3:6]), bgcolor=Color.from_rgb(*packed[6:])))


@lru_cache(maxsize=FRAME_COUNT + len(FLYBY))
def _packed_frame(path: Path, frame: int, box, columns: int, rows: int, tall: int) -> bytes:
    """A drawn frame, about 25 KB. Later loops skip the unpacking, averaging and splitting."""
    pixels = frame_pixels(frame, box, columns, rows, tall=tall, path=path)
    stride = columns * 6
    packed = []
    for row in range(rows):
        start = row * stride * tall
        bands = [pixels[start + n * stride : start + (n + 1) * stride] for n in range(tall)]
        packed += [_packed_cell(b"".join([band[i : i + 6] for band in bands])) for i in range(0, stride, 6)]
    return b"".join(packed)


def _camera_box(box, frame, floor=0):
    """Ease tight crops out to fit the lettering without cutting away the village.

    ``floor`` is the lowest source row the lettering needs in view.
    """
    index = frame % FRAME_COUNT
    distance = max(0, TITLE_START - index, index - TITLE_END)
    if distance >= 8:
        return box
    left, top, right, bottom = box
    width = max(950, right - left)
    centre = _WIDTH  # Half of the 1200-unit vector canvas.
    drop = max(0, floor - max(292, bottom))
    target = centre - width // 2, top + drop, centre + width // 2, max(292, bottom) + drop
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
    path = scene_path()
    # The festive letters stand in the bay, lower than the everyday ones.
    box = _camera_box(box, frame, 344 if path == FESTIVE_PATH else 0)
    # Frames that look the same share one entry, whichever loop they belong to.
    index = frame % FRAME_COUNT
    same = index if _chunk(frame) >= FRAME_COUNT or index not in FLYBY else index + FRAME_COUNT
    packed = _packed_frame(path, same, box, columns, rows, cell_rows())
    gap = width - columns
    stride = columns * 9
    strips = []
    for start in range(0, len(packed), stride):
        cells = [_cell(packed[i : i + 9]) for i in range(start, start + stride, 9)]
        if gap:
            cells.insert(0, Segment(" " * (gap // 2)))
            cells.append(Segment(" " * (gap - gap // 2)))
        strips.append(Strip(cells, width))
    return tuple(strips)


def picture_strips(width: int, budget: int, frame: int, image: int):
    """The bytes that load this frame into ``image`` and the text that shows it, or None."""
    plan = plan_landscape(width, budget)
    cell = startup_picture.cell_size()
    if not plan or not cell:
        return None
    columns, rows, box = plan
    layout = startup_picture.grid(columns, _camera_box(box, frame, 344), cell)
    if layout is None:
        return None
    try:
        data = startup_picture.png(*startup_picture.frame_indices(frame % FRAME_COUNT, _chunk(frame)))
    except (OSError, ValueError, IndexError, struct.error, zlib.error):
        return None
    return (startup_picture.transmit(image, *layout[:2], data),
            startup_picture.strips(width, columns, rows, layout, image))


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
def _scene_lines(
    columns: int, rows: int, box: tuple[int, int, int, int], tall: int, path: Path
) -> tuple[Text, ...]:
    pixels = frame_pixels(0, box, columns, rows, tall=tall, path=path)
    if tall == 2:
        return tuple(quadrant_lines(columns, rows, pixels))
    stride = columns * 6
    lines = []
    for row in range(rows):
        start = row * stride * tall
        line = Text()
        for left in range(start, start + stride, 6):
            line.append(
                *sextant_cell(
                    b"".join(pixels[left + n * stride : left + n * stride + 6] for n in range(3))
                )
            )
        lines.append(line)
    return tuple(lines)


def render_landscape(width: int, max_rows: int | None = None) -> Text:
    """The scene centred in ``width`` cells, or an empty Text when it does not fit."""
    plan = plan_landscape(width, max_rows)
    result = Text()
    if plan is None:
        return result
    columns, rows, box = plan
    lines = _scene_lines(columns, rows, box, cell_rows(), scene_path())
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
    "uses_picture",
]
