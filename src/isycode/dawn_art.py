"""The lighthouse village redrawn as a living dot field, in the style of ascii.rest.

The source painting stays the map of the scene: it says where the sky, the
moon, the lantern, the lake, the river, the falls and the lit windows are and
what colour each one has. Everything that moves is code on top of it:

* every cell is one dot glyph (``·``, ``•``, ``●``) picked by an ordered 4x4
  Bayer dither of its light, over a dimmed copy of its own colour, so the
  picture reads as a halftone instead of a block mosaic;
* stars twinkle in the dark sky, the moon's halo breathes, the lighthouse beam
  sweeps across the sky, the lake and the river ripple and glitter, the falls
  run downward and the windows flicker like lamps.

A frame is a pure function of ``(width, rows, t)``: the analysis of the source
is cached per grid size, so one frame only re-tints cached cells. ``t=None``
gives the still frame used when motion is off or the board is archived.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from functools import lru_cache

from rich.style import Style
from rich.text import Text

from isycode.terminal_art import sample_region


# Dot ramp, darkest to brightest. Each one is a single terminal cell.
DOT_GLYPHS = ("·", "•", "●")
SCENE_GLYPHS = frozenset(DOT_GLYPHS)
# Frames per second the TUI asks for; the scene is slow on purpose.
FRAME_SECONDS = 0.25

_BAYER = (
    (0, 8, 2, 10),
    (12, 4, 14, 6),
    (3, 11, 1, 9),
    (15, 7, 13, 5),
)

# Landmarks of the 1224x816 source painting, in source pixels.
_MOON = (1060.0, 63.0, 34.0)            # centre x, centre y, radius
_LANTERN = (593.0, 88.0)
_BEAM_REST = math.atan2(130.0 - 88.0, 950.0 - 593.0)   # where the painted beam points
_SKY_BOTTOM = 245.0
_LAKE = (700.0, 245.0, 1135.0, 312.0)
_RIVER = (240.0, 615.0, 800.0, 816.0)
_FALLS = ((128.0, 540.0, 215.0, 640.0), (215.0, 585.0, 300.0, 712.0),
          (1098.0, 228.0, 1124.0, 300.0))

# Cell kinds; one cell has exactly one.
_PLAIN, _SKY, _MOONLIT, _LAMP, _WATER, _FALL, _BEAM = range(7)


@dataclass(frozen=True)
class _Cell:
    kind: int
    rgb: tuple[int, int, int]
    light: float           # 0..1 perceived brightness
    sx: float              # source coordinates of the cell centre
    sy: float
    seed: float            # stable per-cell noise in [0, 1)


def _hash(x: int, y: int) -> float:
    n = (x * 374761393 + y * 668265263) & 0xFFFFFFFF
    n = ((n ^ (n >> 13)) * 1274126177) & 0xFFFFFFFF
    return ((n ^ (n >> 16)) & 0xFFFF) / 65536.0


def _inside(box: tuple[float, float, float, float], x: float, y: float) -> bool:
    return box[0] <= x < box[2] and box[1] <= y < box[3]


def _classify(rgb: tuple[int, int, int], sx: float, sy: float) -> int:
    red, green, blue = rgb
    light = (0.2126 * red + 0.7152 * green + 0.0722 * blue) / 255
    warm = red > 150 and red - blue > 70 and green > 90
    if math.hypot(sx - _MOON[0], sy - _MOON[1]) < _MOON[2] * 2.2:
        return _MOONLIT
    if warm and light > 0.45:
        return _LAMP
    if any(_inside(box, sx, sy) for box in _FALLS) and light > 0.45 and max(rgb) - min(rgb) < 60:
        return _FALL
    if _inside(_LAKE, sx, sy) or (_inside(_RIVER, sx, sy) and (light < 0.22 or warm)):
        return _WATER
    if sy < _SKY_BOTTOM and light < 0.16:
        return _SKY
    # The painted beam: warm haze in the sky band right of the lantern.
    if sy < 180 and sx > _LANTERN[0] + 20 and red > green > blue and red - blue > 25 and light < 0.55:
        return _BEAM
    return _PLAIN


@lru_cache(maxsize=8)
def _analyse(columns: int, rows: int, box: tuple[int, int, int, int]) -> tuple[_Cell, ...]:
    from isycode.startup_art import RASTER_PATH

    pixels = sample_region(RASTER_PATH, box, columns, rows)
    left, top, right, bottom = box
    step_x = (right - left) / columns
    step_y = (bottom - top) / rows
    cells = []
    for y in range(rows):
        for x in range(columns):
            start = (y * columns + x) * 3
            rgb = (pixels[start], pixels[start + 1], pixels[start + 2])
            sx = left + (x + 0.5) * step_x
            sy = top + (y + 0.5) * step_y
            light = (0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]) / 255
            cells.append(_Cell(_classify(rgb, sx, sy), rgb, light, sx, sy,
                               _hash(round(sx), round(sy))))
    return tuple(cells)


def _clamp(value: float) -> int:
    return 0 if value < 0 else 255 if value > 255 else int(value)


def _mix(rgb, target, amount: float) -> tuple[float, float, float]:
    return (rgb[0] + (target[0] - rgb[0]) * amount,
            rgb[1] + (target[1] - rgb[1]) * amount,
            rgb[2] + (target[2] - rgb[2]) * amount)


_STAR = (236, 232, 255)
_GOLD = (255, 214, 140)
_MOONGLOW = (214, 222, 255)
_NIGHT = (6, 8, 16)
# Share of dark sky cells that hold a twinkling star.
_STAR_SEED = 0.982


def _beam_strength(sx: float, sy: float, t: float) -> float:
    """Light of the rotating lantern at one sky point.

    The lantern turns once every 12 seconds. Seen from the side, the beam is
    long when it points across the valley and shrinks to a glare when it faces
    the viewer or the sea behind the tower.
    """
    angle = t * (2 * math.pi / 12.0)
    reach = math.cos(angle)                    # signed: right (+) or left (-)
    dx, dy = sx - _LANTERN[0], sy - _LANTERN[1]
    distance = math.hypot(dx, dy)
    if distance < 1:
        return 1.0
    length = 520 * abs(reach) + 30
    if distance > length:
        return 0.0
    direction = _BEAM_REST if reach >= 0 else math.pi - _BEAM_REST
    spread = 0.09 + 0.05 * (1 - abs(reach))
    off = abs(math.atan2(math.sin(math.atan2(dy, dx) - direction),
                         math.cos(math.atan2(dy, dx) - direction)))
    if off > spread:
        return 0.0
    return (1 - off / spread) * (1 - distance / length) ** 0.7


def _tint(cell: _Cell, t: float | None, x: int, y: int) -> tuple[tuple[float, float, float], float, int]:
    """Colour, light and dither phase of one cell at time ``t``."""
    rgb: tuple[float, float, float] = cell.rgb
    light = cell.light
    phase = 0
    kind = cell.kind
    if t is None:
        if kind == _SKY and cell.seed > 0.985:  # the brightest stars stay in the still frame
            return _mix(rgb, _STAR, 0.7), 0.75, 0
        return rgb, light, 0
    if kind == _BEAM:
        # The painted beam fades as the moving one sweeps elsewhere.
        rgb = _mix(rgb, _NIGHT, 0.7)
        light *= 0.4
        kind = _SKY
    if kind == _SKY:
        if cell.seed > _STAR_SEED:
            twinkle = 0.5 + 0.5 * math.sin(t * (1.3 + cell.seed * 9) + cell.seed * 40)
            rgb = _mix(rgb, _STAR, 0.35 + 0.55 * twinkle)
            light = 0.25 + 0.6 * twinkle
    elif kind == _MOONLIT:
        distance = math.hypot(cell.sx - _MOON[0], cell.sy - _MOON[1]) / _MOON[2]
        if distance > 1.05:
            halo = (0.12 + 0.05 * math.sin(t * 2 * math.pi / 8)) * max(0.0, 2.2 - distance) / 1.15
            rgb = _mix(rgb, _MOONGLOW, halo)
            light += halo * 0.6
    elif kind == _LAMP:
        flicker = 0.88 + 0.12 * math.sin(t * (5 + cell.seed * 7) + cell.seed * 30) \
            * math.sin(t * 1.7 + cell.seed * 11)
        rgb = (rgb[0] * flicker, rgb[1] * flicker, rgb[2] * flicker)
        light *= flicker
    elif kind == _WATER:
        ripple = math.sin(cell.sx * 0.045 + t * 1.6 + math.sin(cell.sy * 0.21 + t * 0.7) * 2.2)
        light = light * (0.8 + 0.25 * ripple)
        rgb = (rgb[0] * (0.85 + 0.2 * ripple), rgb[1] * (0.85 + 0.2 * ripple),
               rgb[2] * (0.9 + 0.2 * ripple))
        glint = cell.seed > 0.93 and math.sin(t * 3.1 + cell.seed * 60) > 0.86
        if glint or (cell.light > 0.3 and ripple > 0.75):
            rgb = _mix(rgb, _GOLD if cell.rgb[0] > cell.rgb[2] + 30 else _MOONGLOW, 0.55)
            light = max(light, 0.7)
        phase = int(t * 2)
    elif kind == _FALL:
        phase = -int(t * 8)
    if cell.sy < _SKY_BOTTOM + 40:
        beam = _beam_strength(cell.sx, cell.sy, t)
        if beam > 0:
            rgb = _mix(rgb, _GOLD, min(0.8, beam * 0.75))
            light = light + (1 - light) * beam * 0.6
    return rgb, light, phase


def _cell_style(rgb, light: float, x: int, y: int, phase: int, styles: dict) -> tuple[str, Style]:
    threshold = (_BAYER[(y + phase) & 3][x & 3] + 0.5) / 16
    # The square root spreads a night scene's dark half over the whole ramp.
    level = math.sqrt(max(0.0, light)) * 2.9 + threshold - 0.9
    index = 0 if level < 0.5 else 1 if level < 1.5 else 2
    glyph = DOT_GLYPHS[index]
    lift = 1.45 + 0.3 * index
    fg = (_clamp(rgb[0] * lift + 26), _clamp(rgb[1] * lift + 26), _clamp(rgb[2] * lift + 34))
    bg = (_clamp(rgb[0] * 0.42), _clamp(rgb[1] * 0.42), _clamp(rgb[2] * 0.42 + 2))
    # Coarse colour steps keep the style table small without visible banding.
    key = (fg[0] >> 2, fg[1] >> 2, fg[2] >> 2, bg[0] >> 2, bg[1] >> 2, bg[2] >> 2)
    style = styles.get(key)
    if style is None:
        style = Style.parse("#{:02x}{:02x}{:02x} on #{:02x}{:02x}{:02x}".format(
            *(c & ~3 for c in fg), *(c & ~3 for c in bg)))
        styles[key] = style
    return glyph, style


_STYLES: dict = {}


def _beam_reaches(cell: _Cell) -> bool:
    """Whether the sweeping beam can ever light this cell (either side of the tower)."""
    if cell.sy >= _SKY_BOTTOM + 40:
        return False
    dx, dy = cell.sx - _LANTERN[0], cell.sy - _LANTERN[1]
    if math.hypot(dx, dy) > 552:
        return False
    angle = math.atan2(dy, dx)
    for direction in (_BEAM_REST, math.pi - _BEAM_REST):
        if abs(math.atan2(math.sin(angle - direction), math.cos(angle - direction))) <= 0.15:
            return True
    return False


@lru_cache(maxsize=8)
def _still_parts(columns: int, rows: int, box: tuple[int, int, int, int]
                 ) -> tuple[tuple[tuple[str, Style], ...], tuple[int, ...]]:
    """Cells that never move, painted once, and the indices of the ones that do."""
    cells = _analyse(columns, rows, box)
    painted = []
    moving = []
    for index, cell in enumerate(cells):
        y, x = divmod(index, columns)
        quiet = cell.kind == _PLAIN or (cell.kind == _SKY and cell.seed <= _STAR_SEED)
        if quiet and not _beam_reaches(cell):
            rgb, light, phase = _tint(cell, None, x, y)
            painted.append(_cell_style(rgb, light, x, y, phase, _STYLES))
        else:
            painted.append(("", None))
            moving.append(index)
    return tuple(painted), tuple(moving)


def dot_lines(columns: int, rows: int, box: tuple[int, int, int, int],
              t: float | None = None) -> list[Text]:
    """One frame of the scene as ``rows`` lines of ``columns`` dot cells."""
    box = tuple(int(edge) for edge in box)
    if len(_STYLES) > 20000:
        _STYLES.clear()
        _still_parts.cache_clear()
    cells = _analyse(columns, rows, box)
    still, moving = _still_parts(columns, rows, box)
    frame = list(still)
    for index in moving:
        y, x = divmod(index, columns)
        rgb, light, phase = _tint(cells[index], t, x, y)
        frame[index] = _cell_style(rgb, light, x, y, phase, _STYLES)
    lines = []
    for y in range(rows):
        line = Text()
        run_text: list[str] = []
        run_style = None
        for glyph, style in frame[y * columns:(y + 1) * columns]:
            if style is not run_style and run_text:
                line.append("".join(run_text), run_style)
                run_text = []
            run_style = style
            run_text.append(glyph)
        if run_text:
            line.append("".join(run_text), run_style)
        lines.append(line)
    return lines


__all__ = ["DOT_GLYPHS", "FRAME_SECONDS", "SCENE_GLYPHS", "dot_lines"]
