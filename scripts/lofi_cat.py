"""Draw Noche de vinilo in ISyVG. One unit is one quadrant of a terminal cell."""

import argparse
import math
from itertools import groupby
from pathlib import Path

from isycode.lofi_cat import CLIPS, HEIGHT, WIDTH
from isycode.terminal_art import encode_raster

# Silver tabby. Keep the dark forehead M and the pale muzzle legible
# after the terminal reduces every 2x2 patch to two colours.
FUR = {
    "o": "a4a6aa",
    "a": "d7d6cf",
    "r": "373541",
    "w": "fff4db",
    "s": "676675",
    "k": "100f19",
    "p": "d99093",
    "e": "afce67",
    "n": "814d4f",
    "c": "7bf7eb",
    "b": "244762",
    "t": "3d889d",
    "m": "cc255f",
    "h": "ff6090",
    "l": "ffbdbe",
    "g": "ffdb48",
}
HEAD = (
    ".a........a.",
    ".apo.oo.opa.",
    ".aprorrorpa.",
    "ooaraooaraoo",
    "raekkwwkkear",
    "orawwnnwwaro",
    ".oawwwwwwao.",
    "..sraaaars..",
)
ASLEEP = (
    ".a........a.",
    ".apoaooaopa.",
    "oaororroroao",
    "rakkawwakkar",
    "orawwnnwwaro",
    ".oawwwwwwao.",
    "..wwwwwwww..",
)


class Pen:
    def __init__(self):
        self.ops = [f"CANVAS {WIDTH} {HEIGHT} #19132d", "COLOR #00000000"]
        self.fill = ""

    def rect(self, x, y, w, h, colour):
        if colour != self.fill:
            self.ops.append("FILL #" + colour)
            self.fill = colour
        self.ops.extend(
            (
                f"MOVE {x} {y}",
                f"LINE {x + w} {y}",
                f"LINE {x + w} {y + h}",
                f"LINE {x} {y + h}",
                "CLOSE",
            )
        )

    def stamp(self, x, y, rows, flip=False):
        for j, row in enumerate(rows):
            u = x
            for key, group in groupby(row[::-1] if flip else row):
                n = len(list(group))
                if key != ".":
                    self.rect(u, y + j, n, 1, FUR[key])
                u += n


def studio(p, tick):
    r = p.rect
    p.ops.append("LAYER medianoche")
    r(0, 0, 80, 8, "37223c")
    # Moonlit window with a violet city skyline and rain behind the glass.
    r(19, 0, 42, 8, "150f29")
    for j, colour in enumerate(("25204e", "443679", "635192", "9567a4", "cd808f")):
        r(20, j, 40, 1, colour)
    r(51, 1, 4, 2, "ffdfaa")
    r(52, 0, 2, 4, "fff2ce")
    for i in range(14):
        x, y = 20 + 3 * i, 3 + (i * 7 % 5) % 3
        r(x, y, min(3, 60 - x), 7 - y, ("262041", "393161", "201832")[i % 3])
        r(x, y + 1, 1, 1, "ffbf88" if i % 3 else "918ddd")
    for i in range(8):
        x, y = 21 + i * 5, (tick + 3 * i) % 8
        if y < 5:
            r(x, y, 1, 1, "948edf")
    for x in (28, 41, 56):
        r(x, 0, 1, 7, "221831")
    r(19, 7, 42, 1, "75405d")
    r(0, 8, 80, 2, "492339")
    r(14, 8, 52, 2, "833b51")
    r(17, 8, 46, 1, "b35459")
    r(22, 9, 36, 1, "e48c66")

    # Reading lamp, books and low walnut desk.
    p.ops.append("LAYER estudio")
    for x, y, w, colour in ((4, 0, 15, "52293e"), (6, 1, 12, "7b3940"), (8, 2, 9, "b05a3b")):
        r(x, y, w, 7 - y, colour)
    r(12, 3, 1, 4, "562244")
    r(10, 1, 5, 1, "ff8e45")
    r(9, 2, 7, 1, "ffc358")
    r(8, 3, 9, 1, "ffe68b")
    r(11, 4, 3, 1, "fff4cc")
    r(4, 6, 6, 1, "ff9763")
    r(5, 5, 6, 1, "64bbb3")
    r(14, 5, 3, 2, "ffcaa1")
    r(15 + tick // 4 % 2, 4, 1, 1, "ffe2b3")
    r(2, 7, 17, 1, "d4774c")
    r(6, 8, 2, 2, "20132b")
    r(16, 8, 2, 2, "20132b")

    # Potted plant, record sleeve and turntable.
    for x, y, colour in ((62, 2, "439289"), (65, 1, "84c398"), (68, 3, "3d8185")):
        r(x, y, 2, 2, colour)
    r(65, 3, 1, 3, "4a997a")
    r(63, 5, 5, 2, "c37264")
    r(70, 1, 9, 6, "894962")
    r(71, 2, 7, 4, "140e23")
    r(73, 3, 3, 2, "ff8054")
    r(71 + (tick // 3 % 4), 2, 1, 1, "9175b6")
    r(61, 7, 18, 1, "965064")
    for i in range(6):
        r(63 + i * 2, 8, 1, 1, "6adace" if (tick // 2 + i) % 6 < 3 else "804968")


def kitten(p, clip, tick):
    p.ops.append("LAYER gato")
    phase = math.tau * tick / CLIPS[clip]
    if clip == "sleep":
        p.stamp(
            47,
            4,
            (
                "..aarooroa..",
                ".aorooorooo.",
                "ooroaaroaoro",
                "saaaaaaaosoo",
                "srrrooroorro",
                "wwwwwoooooo.",
            ),
        )
        p.stamp(39, 3, ASLEEP)
        p.stamp(33, 2, ("wwww", "..w.", ".w..", "wwww"))
        return

    walk = clip == "walk"
    flip = walk and tick >= 24
    # Ease through the turn. Four footfalls per traverse, tail in opposition.
    cx = 40 - round(7 * math.cos(phase)) if walk else 36

    def put(dx, y, sprite):
        left = cx + dx if not flip else cx - dx - len(sprite[0])
        p.stamp(left, y, sprite, flip)

    step = (tick // 2) % 4
    sway = round(2 * math.sin(phase * (4 if walk else 2)))
    put(-11 + sway, 2, ("rrs", "aa.", "rr.", "oo."))
    put(-11, 5, ("..aroaroaroo", "oorrorrorraa", ".osrooaroaaa", "...sswwwwwss"))
    if sway < 0:
        p.rect(cx - 11 + sway if not flip else cx + 11, 5, -sway, 1, FUR["o"])
    face = HEAD
    if (walk and tick % 24 == 23) or (not walk and tick == 18):
        face = (*HEAD[:4], "raaaaooaaaar", "oakkkwwkkkao", *HEAD[6:])
    elif clip == "watch":
        face = (*HEAD[:4], "raekkwwekkar", *HEAD[5:])
    put(-3, 1 if walk and step % 2 else 0, face)
    for x in (-6, 3):
        stride = (0, 1, 0, -1)[step] * (1 if x < 0 else -1) if walk else 0
        put(x + stride, 8, ("ooo", "www"))
    if clip == "yarn":
        # A paw launches the ball, which slows, rolls back and meets it again.
        dx = round(5 * math.sin(phase / 2))
        p.rect(43, 9, 8 + dx, 1, "ff6892")
        put(10 + dx, 5, ("..hhh..", ".hhllhm", "hhlhhmm", "mhhlhmm", ".mmmmm."))
        p.rect(48 + dx + tick // 3 % 3, 7, 1, 1, "ffd2d8")
        put(5, 7 if dx < 3 else 8, ("ooooww",))
    elif clip == "watch":
        x = 50 + round(4 * math.cos(phase))
        y = 2 + round(2 * math.sin(phase * 2))
        p.stamp(x, y, (".c.", "cwc", ".c."))
        put(6, 6 + round(math.sin(phase)), ("ooww",))
    elif clip == "type":
        p.rect(45, 4, 10, 5, "182639")
        p.rect(46, 5, 8, 3, "3b878f")
        p.rect(47, 6, 1 + tick // 2 % 6, 1, "91ffe0")
        put(4, 7 + tick // 2 % 2, ("oowww",))
        p.rect(41, 9, 14, 1, "8adbd4")


def program(clip, tick):
    pen = Pen()
    studio(pen, tick)
    kitten(pen, clip, tick)
    return "\n".join(pen.ops) + "\n"


def compile_room(destination):
    import gi
    import isyvg

    gi.require_version("Rsvg", "2.0")
    from gi.repository import Rsvg

    atlas = bytearray()
    for clip, count in CLIPS.items():
        for tick in range(count):
            frame = Rsvg.Handle.new_from_data(isyvg.run_to_svg(program(clip, tick))).get_pixbuf()
            assert frame.get_rowstride() == WIDTH * 4
            rgb = bytearray(frame.get_pixels())
            del rgb[3::4]
            atlas.extend(rgb)
    destination.write_bytes(encode_raster(WIDTH, HEIGHT * sum(CLIPS.values()), bytes(atlas)))


def preview():
    """Play a single cycle using the same quadrant cells as the composer."""
    from time import sleep

    from rich.console import Console
    from rich.live import Live

    from isycode.lofi_cat import room

    console = Console()
    width = min(40, console.width)
    if width < 20:
        raise SystemExit("Use a terminal at least 20 columns wide.")
    with Live(console=console, auto_refresh=False) as live:
        for clip in (*CLIPS, "sleep"):
            for tick in range(12 if clip == "sleep" else CLIPS[clip]):
                scene = room(width, clip, tick)
                if scene is None:
                    raise SystemExit("Cannot load the kitten atlas.")
                live.update(scene, refresh=True)
                sleep(0.12)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, nargs="?")
    parser.add_argument("--preview", action="store_true", help="play a cycle in this terminal")
    parser.add_argument("--clip", choices=CLIPS, default="walk")
    parser.add_argument("--tick", type=int, default=0)
    args = parser.parse_args()
    if args.preview and args.output is None:
        preview()
    elif args.output is None or args.preview:
        parser.error("choose an output file or --preview")
    elif args.output.suffix == ".isyvg":
        args.output.write_text(program(args.clip, args.tick), encoding="utf-8")
    elif args.output.suffix == ".rgbz":
        compile_room(args.output)
    else:
        parser.error("expected .isyvg or .rgbz")
