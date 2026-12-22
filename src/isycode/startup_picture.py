"""The Christmas header as a real picture, for terminals that can draw one.

kitty places an image behind ordinary text cells, the "Unicode placeholders" of
its graphics protocol. Each cell names its image in the text colour and its
own row and column in two combining marks. The terminal therefore clips, covers and
scrolls the picture like any other text, and Textual needs no special case.

Two images take turns. A frame is sent to the hidden one, then the cells change
colour to show it, so the picture never blinks and the terminal holds two frames.
"""

from __future__ import annotations

import base64
import os
import re
import struct
import sys
import time
import zlib
from functools import lru_cache
from pathlib import Path

PICTURE_PATH = Path(__file__).resolve().parent / "assets" / "faro_navidad_real.rgbz"
WIDTH, HEIGHT = 1200, 480
MAGIC = b"ISYREAL1"
HEADER = struct.Struct(">8sHHHHH")
# Image numbers travel as a 24-bit text colour.
IMAGES = (0x15C0DE, 0x15C0DF)
_CHUNK = 4096
_PLACEHOLDER = "\U0010eeee"
# kitty's rowcolumn-diacritics table: the mark at index n stands for row or column n.
_MARK_RANGES = (
    "305 30d-30e 310 312 33d-33f 346 34a-34c 350-352 357 35b 363-36f 483-487 592-595 597-599 59c-5a1 "
    "5a8-5a9 5ab-5ac 5af 5c4 610-617 657-65b 65d-65e 6d6-6dc 6df-6e2 6e4 6e7-6e8 6eb-6ec 730 732-733 "
    "735-736 73a 73d 73f-741 743 745 747 749-74a 7eb-7f1 7f3 816-819 81b-823 825-827 829-82d 951 953-954 "
    "f82-f83 f86-f87 135d-135f 17dd 193a 1a17 1a75-1a7c 1b6b 1b6d-1b73 1cd0-1cd2 1cda-1cdb 1ce0 1dc0-1dc1 "
    "1dc3-1dc9 1dcb-1dcc 1dd1-1de6 1dfe 20d0-20d1 20d4-20d7 20db-20dc 20e1 20e7 20e9 20f0 2cef-2cf1 "
    "2de0-2dff a66f a67c-a67d a6f0-a6f1 a8e0-a8f1 aab0 aab2-aab3 aab7-aab8 aabe-aabf aac1 fe20-fe26 "
    "10a0f 10a38 1d185-1d189 1d1aa-1d1ad 1d242-1d244"
)
MARKS = tuple(
    chr(code)
    for first, _, last in (item.partition("-") for item in _MARK_RANGES.split())
    for code in range(int(first, 16), int(last or first, 16) + 1)
)
# Shown in the few pixels a whole number of cells can leave around the picture.
_SKY = "#050a1e"

_supported = False


def wanted(env=None) -> bool:
    """Whether it is worth asking this terminal for pictures.

    Multiplexers and remote shells keep the cells: the first need passthrough,
    the second would carry about a megabyte per second. ``ISYCODE_CELLS=image``
    asks any other terminal.
    """
    env = os.environ if env is None else env
    forced = env.get("ISYCODE_CELLS", "").strip().lower()
    if forced in {"sextants", "quadrants"} or env.get("NO_COLOR"):
        return False
    if any(env.get(name) for name in ("TMUX", "STY", "ZELLIJ", "SSH_CONNECTION", "SSH_TTY")):
        return False
    if env.get("COLORTERM", "").lower() not in {"truecolor", "24bit"}:
        return False
    return forced == "image" or bool(env.get("KITTY_WINDOW_ID")) or env.get("TERM") == "xterm-kitty"


def _ask(timeout: float = 0.5) -> bool:
    """Send a one-pixel query, then one every terminal answers, so nobody waits in vain."""
    import select
    import termios
    import tty

    source, sink = sys.__stdin__, sys.__stderr__
    if source is None or sink is None or not (source.isatty() and sink.isatty()):
        return False
    fd = source.fileno()
    saved = termios.tcgetattr(fd)
    answer = b""
    try:
        tty.setcbreak(fd, termios.TCSANOW)
        sink.write("\x1b_Gi=1,s=1,v=1,a=q,t=d,f=24;AAAA\x1b\\\x1b[c")
        sink.flush()
        deadline = time.monotonic() + timeout
        while not re.search(rb"\x1b\[\?[\d;]*c", answer):
            left = deadline - time.monotonic()
            if left <= 0 or not select.select([fd], [], [], left)[0]:
                return False
            answer += os.read(fd, 1024)
    finally:
        termios.tcsetattr(fd, termios.TCSANOW, saved)
    return b"\x1b_Gi=1;OK\x1b\\" in answer


def probe() -> bool:
    """Ask once, before Textual owns the keyboard: the answer arrives as typed input."""
    global _supported
    try:
        _supported = wanted() and _ask()
    except (ImportError, OSError, ValueError):  # no termios on Windows, or a closed stream
        _supported = False
    return _supported


def cell_size() -> tuple[int, int] | None:
    """Pixels of one cell. It changes when the reader zooms, so it is never kept."""
    try:
        import fcntl
        import termios

        data = fcntl.ioctl(sys.__stderr__.fileno(), termios.TIOCGWINSZ, bytes(8))
    except (ImportError, OSError, ValueError, AttributeError):
        return None
    rows, columns, width, height = struct.unpack("4H", data)
    if not (rows and columns and width >= columns and height >= rows):
        return None
    return width // columns, height // rows


@lru_cache(maxsize=1)
def _atlas(path: Path):
    """Title range, two palettes and the compressed frames."""
    data = memoryview(path.read_bytes())
    magic, width, height, count, start, end = HEADER.unpack_from(data)
    if (magic, width, height) != (MAGIC, WIDTH, HEIGHT) or not start < end < count:
        raise ValueError("invalid picture atlas")
    sizes = struct.unpack_from(f">{count}I", data, HEADER.size)
    offset = HEADER.size + 4 * count
    palettes = bytes(data[offset : offset + 768]), bytes(data[offset + 768 : offset + 1536])
    offset += 1536
    if offset + sum(sizes) != len(data):
        raise ValueError("incomplete picture atlas")
    chunks = []
    for size in sizes:
        chunks.append(data[offset : offset + size])
        offset += size
    return start, end, palettes, chunks


def _unpack(chunk) -> bytes:
    decoder = zlib.decompressobj()
    pixels = decoder.decompress(chunk, WIDTH * HEIGHT + 1)
    if len(pixels) != WIDTH * HEIGHT or not decoder.eof or decoder.unused_data:
        raise ValueError("invalid picture frame")
    return pixels


@lru_cache(maxsize=2)
def _base(path: Path, index: int) -> int:
    return int.from_bytes(_unpack(_atlas(path)[3][index]), "little")


def available() -> bool:
    """The terminal draws pictures and the atlas is sound."""
    if not _supported:
        return False
    try:
        _atlas(PICTURE_PATH)
    except (OSError, ValueError, struct.error):
        return False
    return True


def frame_indices(index: int, chunk: int, path: Path = PICTURE_PATH) -> tuple[bytes, bytes]:
    """Palette and one byte per pixel. ``chunk`` differs from ``index`` for the sleigh."""
    start, end, palettes, chunks = _atlas(path)
    title = start <= index <= end
    key = start if title else 0
    pixels = _unpack(chunks[chunk])
    if chunk != key:
        pixels = (int.from_bytes(pixels, "little") ^ _base(path, key)).to_bytes(len(pixels), "little")
    return palettes[title], pixels


def png(palette: bytes, pixels: bytes) -> bytes:
    def block(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    rows = b"".join(b"\0" + pixels[i : i + WIDTH] for i in range(0, len(pixels), WIDTH))
    return (b"\x89PNG\r\n\x1a\n" + block(b"IHDR", struct.pack(">IIBBBBB", WIDTH, HEIGHT, 8, 3, 0, 0, 0))
            + block(b"PLTE", palette) + block(b"IDAT", zlib.compress(rows, 1)) + block(b"IEND", b""))


def transmit(image: int, columns: int, rows: int, data: bytes) -> str:
    """Replace ``image`` and stretch it over a virtual grid. ``q=2`` keeps the terminal quiet."""
    payload = base64.b64encode(data).decode("ascii")
    parts = []
    for start in range(0, len(payload), _CHUNK):
        more = int(start + _CHUNK < len(payload))
        keys = f"a=T,U=1,i={image},c={columns},r={rows},f=100,t=d,q=2,m={more}" if not start else f"q=2,m={more}"
        parts.append(f"\x1b_G{keys};{payload[start:start + _CHUNK]}\x1b\\")
    return "".join(parts)


def forget() -> str:
    """Free both images in the terminal."""
    return "".join(f"\x1b_Ga=d,d=I,i={image},q=2\x1b\\" for image in IMAGES)


def grid(columns: int, box, cell: tuple[int, int]) -> tuple[int, int, int, int] | None:
    """Cells the whole picture covers at this zoom, and the first column and row in view.

    kitty keeps the picture's proportions inside the grid and centres it.
    Rounding the rows up leaves at most half a cell of sky above it.
    """
    left, top, right, _ = box
    total = max(columns, round(columns * WIDTH / (right - left)))
    rows = -(-total * cell[0] * HEIGHT // (WIDTH * cell[1]))
    if max(total, rows) > len(MARKS):
        return None
    return total, rows, min(total - columns, round(left * total / WIDTH)), round(top * rows / HEIGHT)


@lru_cache(maxsize=4)
def _rows_text(columns: int, rows: int, total: int, total_rows: int, left: int, top: int) -> tuple[str, ...]:
    # Every cell states both marks, so a dialog can cut a row anywhere. Rich finds
    # the cut by proportion and rounds down, which could strand a mark. One more on the last
    # cell tips it over. It is the high byte of the image number, and here means 0.
    return tuple(
        "".join(_PLACEHOLDER + MARKS[row] + MARKS[column] for column in range(left, left + columns)) + MARKS[0]
        if row < total_rows else " " * columns
        for row in range(top, top + rows)
    )


def strips(width: int, columns: int, rows: int, layout, image: int):
    """The text that shows ``image``, one segment per row."""
    from rich.color import Color
    from rich.segment import Segment
    from rich.style import Style
    from textual.strip import Strip

    style = Style(color=Color.from_rgb(image >> 16, image >> 8 & 255, image & 255), bgcolor=_SKY)
    gap = width - columns
    result = []
    for text in _rows_text(columns, rows, *layout):
        cells = [Segment(text, style)]
        if gap:
            cells = [Segment(" " * (gap // 2)), *cells, Segment(" " * (gap - gap // 2))]
        result.append(Strip(cells, width))
    return tuple(result)


__all__ = ["IMAGES", "MARKS", "PICTURE_PATH", "available", "cell_size", "forget", "frame_indices", "grid", "png",
           "probe", "strips", "transmit", "wanted"]
