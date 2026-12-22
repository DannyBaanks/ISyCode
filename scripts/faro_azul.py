"""Faro Azul. Emit one complete ISyVG program at any phase of a sixteen-second loop.

Only the vector pen draws. There are no source images, fonts or external textures.
Run with the ISyVG repository on PYTHONPATH to compile the terminal animation.
"""

from __future__ import annotations

import math
import random
from itertools import pairwise

W, H = 1200, 480
MOON = (1024, 54)
LAMP = (563, 75)
SEA = 187
TURN = 12
HOLD = 4
FPS = 5
# ISyVG accepts 20000 operations per program. A denser scene continues on
# another transparent sheet laid over the previous one.
SHEET_OPS = 19900
TAU = math.tau
sin, cos = math.sin, math.cos


def tint(a, b, t):
    return "".join(
        f"{round(int(a[i : i + 2], 16) * (1 - t) + int(b[i : i + 2], 16) * t):02x}" for i in (0, 2, 4)
    )


def alpha(rgb, a):
    return rgb + f"{max(0, min(255, round(a))):02x}"


class Pen:
    """Shortcuts for the text language. All paths stay on the canvas."""

    def __init__(self, decor=None):
        # A seasonal decorator repaints the ground and dresses pines and houses.
        self.decor = decor
        self.bounds = 0, W
        self.ops = [f"CANVAS {W} {H} #071127", "JOIN round", "CAP round"]
        self.style = {}
        self.sheets = [self.ops]
        self.zoom = 1.0

    def set(self, key, value):
        if self.style.get(key) != value:
            self.ops.append(f"{key} {value}")
            self.style[key] = value

    def layer(self, name):
        self.ops.append(f"LAYER {name}")
        self.current = name

    def path(self, color, points, width=0):
        if len(self.ops) + len(points) + 4 > SHEET_OPS:
            self.ops = [f"CANVAS {W} {H}", "JOIN round", "CAP round", f"LAYER {self.current}"]
            self.sheets.append(self.ops)
            self.style = {}
        if self.decor:
            color = self.decor.palette.get(color[:6], color[:6]) + color[6:]
        self.set("FILL", "none" if width else "#" + color)
        self.set("COLOR", "#" + color if width else "#00000000")
        self.set("WIDTH", round(width * self.zoom, 3) if width else 1)
        for i, p in enumerate(points):
            op = "MOVE" if i == 0 else {2: "LINE", 4: "QUAD", 6: "CURVE"}[len(p)]
            # A camera move towards the lamp. Each depth plane scales about
            # the same vanishing point, so the lamp never slips off the beam.
            if self.zoom != 1:
                p = tuple(LAMP[j % 2] + (v - LAMP[j % 2]) * self.zoom for j, v in enumerate(p))
            coords = (
                round(max(0, min(H, v)) if j % 2 else max(self.bounds[0], min(self.bounds[1], v)), 3)
                for j, v in enumerate(p)
            )
            self.ops.append(op + " " + " ".join(map(str, coords)))
        self.ops.append("PEN up" if width else "CLOSE")

    def rect(self, color, x, y, w, h):
        self.path(color, [(x, y), (x + w, y), (x + w, y + h), (x, y + h)])

    def line(self, color, x, y, u, v, width=1):
        self.path(color, [(x, y), (u, v)], width)

    def oval(self, color, x, y, rx, ry=None):
        ry = ry if ry is not None else rx
        a, b = 0.552285 * rx, 0.552285 * ry
        self.path(
            color,
            [
                (x + rx, y),
                (x + rx, y + b, x + a, y + ry, x, y + ry),
                (x - a, y + ry, x - rx, y + b, x - rx, y),
                (x - rx, y - b, x - a, y - ry, x, y - ry),
                (x + a, y - ry, x + rx, y - b, x + rx, y),
            ],
        )

    def glow(self, rgb, x, y, r, intensity=28, steps=8):
        for i in range(steps, 0, -1):
            self.oval(alpha(rgb, intensity * (1 - i / (steps + 1))), x, y, r * i / steps)

    def gradient(self, start, end, stops, step=2):
        for (y0, a), (y1, b) in pairwise(stops):
            for y in range(y0, y1, step):
                self.rect(tint(a, b, (y - y0) / (y1 - y0)), start, y, end - start, step + 1)


def sky(p, t):
    p.layer("firmamento")
    p.gradient(0, W, [(0, "070e24"), (62, "142951"), (130, "42558b"), (SEA + 1, "fa9984")])
    rng = random.Random(366)
    for i in range(112):
        x, y = rng.uniform(6, W - 6), rng.uniform(4, 125)
        if math.hypot(x - MOON[0], y - MOON[1]) < 46 or abs(x - LAMP[0]) < 35:
            continue
        sparkle = (0.5 + 0.5 * cos(t * (i % 3 + 1) + i * 5.71)) ** 3
        r = rng.uniform(0.5, 1.35) + sparkle * 0.65
        if i % 13 == 0:
            p.oval("90deff1b", x, y, 6)
            p.line("ccefff91", x - 3, y, x + 3, y, 0.9)
            p.line("ccefff91", x, y - 4, x, y + 4, 0.9)
        p.oval(alpha("e1f8ff", 120 + 130 * sparkle), x, y, r)
    x, y = MOON
    p.glow("80cfff", x, y, 100, 14, 18)
    p.glow("bff9ff", x, y, 57, 44, 8)
    p.oval("ecffff", x, y, 28)
    p.oval("c2e6f6", x + 3, y - 2, 25)
    for dx, dy, r in [(7, 8, 9), (14, -7, 6), (-13, -7, 4), (-6, -14, 7), (-9, 10, 3)]:
        p.oval("90c5e269", x + dx, y + dy, r)
    for i, (x, y, w) in enumerate(
        [(80, 59, 150), (302, 91, 186), (810, 96, 143), (1095, 67, 134), (471, 113, 115), (21, 88, 160)]
    ):
        x += 9 * sin(t + i)
        p.path(
            "80a9d629",
            [
                (x - w, y),
                (x - w * 0.4, y - 5, x - w * 0.5, y - 17, x - w * 0.2, y - 10),
                (x, y - 25, x + w * 0.09, y - 5, x + w * 0.3, y - 5),
                (x + w * 0.6, y - 9, x + w * 0.5, y - 2, x + w, y),
                (x, y + 4),
            ],
        )
        p.line("8fb2d935", x - w * 0.65, y + 6, x + w * 0.4, y + 6, 1.4)


def mountains(p):
    p.layer("cumbres")
    rng = random.Random(680)
    skyline = [(x, 119 + 18 * sin(x * 0.032) + rng.uniform(-14, 13)) for x in range(0, W + 1, 12)]
    p.path("505c89", [*skyline, (W, SEA), (0, SEA)])
    for x, y, w in [
        (75, 64, 174),
        (397, 107, 150),
        (701, 121, 125),
        (819, 89, 162),
        (1165, 48, 150),
        (914, 72, 143),
        (248, 42, 220),
    ]:
        h = SEA - y

        def pt(u, v, x=x, y=y, w=w, h=h):
            return (x + u * w, y + v * h)

        def face(color, *points):
            p.path(color, [pt(u, v) for u, v in points])

        face(
            "293f67",
            (-1, 1),
            (-0.53, 0.45),
            (-0.38, 0.4),
            (-0.29, 0.24),
            (-0.15, 0.18),
            (0, 0),
            (0.13, 0.16),
            (0.23, 0.19),
            (0.49, 0.52),
            (0.6, 0.55),
            (1, 1),
        )
        face(
            "172c50",
            (-1, 1),
            (-0.53, 0.45),
            (-0.38, 0.4),
            (-0.29, 0.24),
            (-0.15, 0.18),
            (0, 0),
            (-0.04, 0.27),
            (0.13, 0.47),
            (-0.13, 0.45),
            (-0.26, 0.74),
            (-0.19, 0.73),
            (-0.37, 1),
        )
        face(
            "516e97",
            (0, 0),
            (0.13, 0.16),
            (0.23, 0.19),
            (0.49, 0.52),
            (0.33, 0.42),
            (0.3, 0.5),
            (0.09, 0.22),
            (0.19, 0.52),
            (-0.035, 0.26),
        )
        face(
            "b0d3eb",
            (-0.35, 0.36),
            (-0.29, 0.24),
            (-0.15, 0.18),
            (0, 0),
            (0.13, 0.16),
            (0.23, 0.19),
            (0.33, 0.32),
            (0.135, 0.22),
            (0.17, 0.28),
            (0.025, 0.105),
            (-0.02, 0.22),
            (-0.05, 0.15),
            (-0.21, 0.34),
            (-0.17, 0.25),
        )
        face(
            "6688ae",
            (0, 0),
            (-0.05, 0.15),
            (-0.21, 0.34),
            (-0.17, 0.25),
            (-0.35, 0.36),
            (-0.29, 0.24),
            (-0.15, 0.18),
        )
        for _ in range(8):
            a = rng.uniform(0.32, 0.68)
            face("86b4d535", (a, a + 0.04), (a - 0.06, a + 0.02), (a + 0.18, a + 0.32))
    for i in range(3):
        points = [
            (x, 146 + 12 * i + 12 * sin(x * 0.023 + i) + 7 * cos(x * 0.041) + rng.uniform(-4, 4))
            for x in range(0, W + 1, 8)
        ]
        p.path(["354c70", "253f5d", "192f4a"][i], [*points, (W, SEA + 1), (0, SEA + 1)])


def water(p, t):
    p.layer("estuario")
    p.gradient(0, W, [(SEA, "6494b7"), (217, "255178"), (299, "123051"), (H, "08152a")], 3)
    rng = random.Random(471)
    for i in range(148):
        d = rng.random() ** 2
        x = rng.uniform(0, W)
        y = SEA + 2 + 272 * d
        dx = 3 * sin(t * 2 + i)
        p.line(
            ("87e5ff42" if i % 2 else "05112c73"),
            x + dx,
            y,
            x + dx + rng.uniform(3, 23) * (1 + d),
            y,
            1 + d * 2,
        )
    for x, color, size, reach in [
        (MOON[0], "bdf8ff", 53, 210),
        (911, "ffa853", 13, 54),
        (865, "ffd682", 9, 28),
        (605, "ffbe57", 29, 230),
    ]:
        for i in range(46 if size > 20 else 14):
            d = i / (46 if size > 20 else 14)
            y = SEA + 2 + reach * d**1.5
            u = x + size * (0.38 + d) * sin(4 * t + i * 4.09) * 0.46
            k = 0.5 + 0.5 * cos(3 * t + i * 3.17)
            half = size * (0.16 + 0.59 * k) * (1 - 0.4 * d)
            p.line(alpha(color, (70 + 143 * k) * (1 - 0.77 * d)), u - half, y, u + half, y, 1.6 + d * 1.7)
    for x in (849, 865, 876, 902, 911, 918, 924, 943, 951, 1090):
        p.rect("13263e", x - 4, SEA - 7, 9, 7)
        p.path("0b1931", [(x - 6, SEA - 6), (x, SEA - 12), (x + 7, SEA - 6)])
        p.rect("ffc774", x, SEA - 5, 2.8, 3)


def pine(p, x, y, h, color, rim=None):
    left, right = [], []
    for i in range(4):
        r = h * (0.067 + i * 0.035)
        v = y - h + h * (0.27 + i * 0.20)
        left.extend([(x - r, v), (x - r * 0.37, v - 0.023 * h)])
        right.extend([(x + r, v), (x + r * 0.37, v - 0.023 * h)])
    p.path(
        color,
        [
            (x, y - h),
            *left,
            (x - h * 0.025, y - h * 0.13),
            (x - h * 0.02, y),
            (x + h * 0.02, y),
            (x + h * 0.03, y - h * 0.13),
            *reversed(right),
        ],
    )
    if rim:
        p.path(rim, [(x, y - h), *right[:6], (x, y - 0.35 * h)])
    if p.decor:
        p.decor.pine(p, x, y, h)


def cottage(p, x, y, s, phase, smoke=False, style="cabin"):
    house(p, x, y, s, phase, smoke, style)
    if p.decor:
        p.decor.house(p, x, y, s, phase, style)


def house(p, x, y, s, phase, smoke, style):
    # A low contact shadow locks each foundation to its own terrace.
    span = {"tavern": 36, "clock": 16}.get(style, 24) * s
    p.oval("030e20ab", x, y + s, span * 1.18, 3 * s)
    p.oval("ff95312e", x - 3 * s, y + 2 * s, span * .78, 2 * s)

    def poly(color, *points):
        p.path(color, [(x + s * u, y + s * v) for u, v in points])

    def box(color, u, v, w, h):
        p.rect(color, x + s * u, y + s * v, w * s, h * s)

    def window(u, v, w, h):
        box("ffad3f", u, v, w, h)
        box("fff4a7", u, v, w * 0.72, h * 0.8)
        p.glow(
            "ff912b", x + (u + w / 2) * s, y + (v + h / 2) * s, w * 2, 48 + 13 * sin(phase + u), 3
        )

    if style == "clock":
        # Copper spire and luminous clock face above the waterfall village.
        box("80585a", -13, -45, 28, 45)
        box("be9676", -13, -44, 19, 44)
        box("403045", 7, -44, 8, 44)
        box("2c2336", -16, -24, 33, 3)
        box("17324a", -16, -48, 33, 5)
        poly("166175", (-20, -46), (-8, -56), (0, -77), (8, -56), (21, -46))
        poly("62bcb3", (-20, -46), (-8, -56), (0, -77), (-2, -53))
        poly("102b43", (0, -77), (8, -56), (21, -46), (8, -46))
        p.oval("ffcd61", x, y - 77 * s, 2.2 * s)
        p.oval("15223b", x - 3 * s, y - 34 * s, 9.6 * s)
        p.oval("ffdf83", x - 3 * s, y - 34 * s, 7.8 * s)
        p.path(
            "1d263f",
            [(x - 3 * s, y - 40 * s), (x - 3 * s, y - 34 * s), (x + s, y - 31 * s)],
            1.8 * s,
        )
        window(-9, -17, 4, 10)
        window(-1, -17, 4, 10)
        return

    if style == "chalet":
        # Steep A-frame with a triangular attic and a broad timber balcony.
        poly("975039", (-20, 0), (0, -40), (20, 0))
        poly("24394e", (0, -43), (12, -39), (29, -2), (19, -2))
        poly("206063", (-26, -1), (0, -46), (24, -1), (17, -1), (0, -34), (-19, -1))
        poly("7cbabb", (-26, -1), (0, -46), (-3, -34), (-21, -1))
        poly("ffce6b", (-5, -20), (0, -31), (5, -20))
        window(-8, -15, 6, 12)
        window(2, -15, 6, 12)
        box("412336", -16, -9, 32, 2)
        box("302134", -16, -3, 32, 4)
        return

    if style == "shop":
        box("3d8495", -23, -23, 46, 23)
        box("1e4158", 15, -23, 8, 23)
        poly("182e47", (-28, -22), (-17, -34), (15, -34), (28, -22))
        poly("628198", (-28, -22), (-17, -34), (-10, -34), (-20, -22))
        box("93bacc", -17, -35, 32, 2)
        box("16293f", 5, -14, 8, 14)
        window(-19, -13, 9, 9)
        window(-8, -13, 9, 9)
        for i in range(7):
            u = -21 + 5 * i
            poly(
                "e05b47" if i % 2 else "ffe4a6", (u, -21), (u + 5, -21), (u + 3, -14), (u - 2, -14)
            )
        return

    if smoke:
        chimney = 53 if style == "tavern" else 36
        for i in range(2):
            a = phase + i * 2.094
            p.path(
                "c9dfff25",
                [
                    (x + 12 * s, y - chimney * s),
                    (
                        x + (12 + 6 * sin(a)) * s,
                        y - (chimney + 25) * s,
                        x + (43 + 4 * sin(a)) * s,
                        y - (chimney + 15) * s,
                        x + (41 + 9 * cos(a)) * s,
                        y - (chimney + 40) * s,
                    ),
                ],
                (3 + i) * s,
            )
    if style == "tavern":
        # Half-timbered inn, a lantern-lit bar and a hanging tankard sign.
        box("342338", -32, -32, 64, 33)
        box("b86340", -29, -31, 46, 30)
        box("773644", 18, -30, 12, 29)
        box("4b3141", 9, -52, 7, 19)
        box("291f33", 8, -54, 9, 3)
        poly("8a2633", (-37, -29), (-28, -45), (22, -45), (37, -29))
        poly("ca4835", (-37, -29), (-28, -45), (6, -45), (19, -29))
        box("ef9356", -28, -46, 51, 2)
        box("3b2134", -36, -31, 72, 3)
        poly("e29755", (-24, -27), (-10, -45), (4, -27))
        poly("351d30", (-29, -27), (-10, -50), (9, -27), (3, -27), (-10, -43), (-23, -27))
        window(-13, -37, 6, 8)
        for u in (-26, -15, -4, 7, 21):
            window(u, -25, 5, 6)
        box("392137", -33, -18, 66, 3)
        box("2b1a2c", -10, -15, 10, 16)
        window(-8, -13, 6, 7)
        for u in (-28, 2, 20):
            window(u, -13, 12 if u < 20 else 8, 10)
            box("783429", u + 5, -13, 1.5, 10)
        box("241a2e", 30, -29, 19, 2)
        swing = 1.2 * sin(phase)
        for u in (37, 45):
            p.line("b88243", x + u * s, y - 27 * s, x + (u + swing) * s, y - 22 * s, s)
        box("e19641", 33 + swing, -23, 16, 16)
        box("492737", 34 + swing, -22, 14, 14)
        box("ffb325", 36 + swing, -18, 7, 8)
        box("fff6c5", 35 + swing, -20, 9, 3)
        box("ffce60", 43 + swing, -17, 4, 5)
        box("492737", 43 + swing, -16, 2.5, 2.5)
        p.glow("ffa33c", x + (41 + swing) * s, y - 15 * s, 15 * s, 41 + 20 * cos(phase), 5)
        return
    box("182035", 9, -37, 6, 18)
    box("0a1427", 8, -38, 8, 3)
    box("432f3d", -21, -18, 42, 19)
    poly("ad6352", (-22, 0), (-22, -18), (-10, -32), (2, -18), (2, 0))
    poly("111c35", (-27, -16), (-10, -35), (13, -35), (27, -16), (0, -16), (-10, -29), (-20, -16))
    poly("365173", (-10, -35), (13, -35), (27, -16), (5, -16))
    p.line("7197b5", x - 10 * s, y - 35 * s, x + 13 * s, y - 35 * s, 1.6 * s)
    box("191d30", -13, -13, 7, 13)
    for u, v in [(-12, -22), (-19, -12), (6, -12), (15, -12)]:
        box("ffc261", u, v, 4, 6)
        box("fff3ab", u, v, 2, 4)
        p.glow("ff912b", x + (u + 2) * s, y + (v + 3) * s, 10 * s, 42 + 15 * sin(phase + u), 3)


def viaduct(p, t):
    p.layer("viaducto")
    for i in range(7):
        x = 58 + i * 61
        p.path(
            "101b31",
            [
                (x, 297),
                (x, 153),
                (x + 61, 153),
                (x + 61, 297),
                (x + 52, 297),
                (x + 52, 202),
                (x + 52, 161, x + 9, 161, x + 9, 202),
                (x + 9, 297),
            ],
        )
        p.path("485571", [(x + 9, 265), (x + 9, 202), (x + 9, 161, x + 52, 161, x + 52, 202)], 4)
        p.rect("263650", x, 161, 7, 135)
        p.rect("536484", x - 8, 198, 18, 4)
        p.rect("1e304c", x - 9, 204, 19, 4)
        if i:
            p.line("0e1627", x, 156, x, 139, 2)
            p.oval("ffcd63", x, 139, 2.4)
            p.glow("ff9b44", x, 139, 13, 50, 5)
    p.rect("0d1627", 50, 150, 446, 7)
    p.rect("73869b", 50, 151, 446, 2)
    # A local train enters and leaves behind the two wooded headlands.
    x = 49 + 580 * t / TAU
    p.bounds = (106, 439)
    for i in range(3):
        u = x - 43 * i
        p.rect("1b263b", u - 40, 135, 41, 14)
        p.rect("ac4c42", u - 40, 143, 41, 4)
        p.rect("87b9d3", u - 40, 134, 40, 2)
        for j in range(5):
            p.rect("ffdd92", u - 37 + 7 * j, 138, 4, 4)
    p.glow("ffbd5a", x, 143, 10, 72, 4)
    p.oval("fff2ad", x, 143, 2.5)
    p.bounds = (0, W)


def cliffs(p, t):
    p.layer("rocas")
    rng = random.Random(981)
    for x in range(0, 170, 9):
        pine(p, x, 178, rng.uniform(55, 122) - x / 4, "0a172e", "163750")
    p.path("0b192c", [(0, 105), (66, 109), (122, 143), (145, 192), (201, 212), (255, 340), (0, 371)])
    p.path("263549", [(45, 125), (113, 145), (152, 218), (104, 173), (84, 216)])
    p.path("111c31", [(1030, 226), (1074, 154), (1140, 135), (1200, 74), (1200, 325), (1135, 300)])
    for i in range(17):
        x = 1068 + 7 * i
        pine(p, x, 181 - (x - 1068) * 0.53, rng.uniform(29, 91), "0b182d", "17334a")
    p.path("264060", [(1030, 226), (1074, 154), (1144, 136), (1120, 181), (1088, 168), (1063, 221)])
    p.path("243753", [(1141, 146), (1200, 100), (1200, 210), (1179, 182), (1142, 205)])
    p.path(
        "559ebd",
        [
            (1091, 156),
            (1108, 156),
            (1108, 183, 1090, 198, 1099, 241),
            (1068, 241),
            (1088, 194, 1086, 186, 1091, 156),
        ],
    )
    for i in range(13):
        u = 1091 + 15 * (i / 13)
        v = 160 + 70 * ((t * 2 / TAU + i * 0.61) % 1)
        a = (v - 160) / 70
        p.line("bbf4ffad", u - a * 10, v, u - 2 - a * 10, v + 10, 1.9)
    for i in range(10):
        p.oval("aeeaff44", 1085 + 23 * sin(i * 7), 239 + 3 * cos(i * 7 + t * 3), 14, 5)
    p.path("112339", [(389, 211), (407, 146), (425, 125), (460, 119), (509, 164), (529, 201)])
    for i in range(11):
        x = 400 + i * 13
        pine(p, x, 171, rng.uniform(43, 86), "102537", "1a424d")
    p.path(
        "111932",
        [
            (296, 328),
            (359, 245),
            (390, 205),
            (480, 157),
            (511, 163),
            (534, 178),
            (601, 185),
            (614, 203),
            (638, 211),
            (654, 242),
            (694, 254),
            (718, 306),
            (539, 329),
        ],
    )
    p.path(
        "1b3350",
        [
            (356, 265),
            (431, 211),
            (509, 189),
            (566, 196),
            (652, 259),
            (709, 300),
            (624, 296),
            (585, 313),
            (477, 290),
            (399, 307),
        ],
    )
    for i in range(44):
        x = rng.uniform(350, 659)
        y = 193 + max(0, abs(x - 524) - 67) * 0.49 + rng.uniform(4, 87)
        p.path(
            rng.choice(["30435b", "425270", "172c46", "213349"]),
            [
                (x, y + 26),
                (x + 12, y),
                (x + 32, y - 8),
                (x + 45, y + 20),
                (x + 21, y + 14),
                (x + 4, y + 51),
            ],
        )
    p.path(
        "113345",
        [(391, 203), (491, 164), (515, 175), (585, 180), (623, 209), (564, 197), (517, 202), (486, 190)],
    )
    p.path(
        "76615b",
        [
            (581, 191),
            (602, 205, 486, 205, 513, 230),
            (544, 259, 632, 248, 628, 289),
            (624, 307, 441, 286, 453, 335),
        ],
        4,
    )
    for x, y in [
        (568, 200),
        (534, 206),
        (511, 219),
        (544, 244),
        (595, 254),
        (625, 279),
        (604, 295),
        (544, 298),
        (490, 303),
    ]:
        p.line("0f1726", x, y, x, y - 10, 1.8)
        p.oval("ffca4b", x, y - 10, 2.5)
        p.glow("ff9927", x, y - 10, 11, 51, 4)
    cottage(p, 474, 181, 0.59, t * 2, smoke=True)
    cottage(p, 509, 191, 0.5, t * 2 + 1, style="chalet")
    cottage(p, 614, 197, 0.69, t * 2 + 2)
    cottage(p, 434, 214, 0.67, t * 2 + 3)
    p.path("202c45", [(362, 264), (414, 254), (438, 238), (462, 274), (350, 300)])
    p.line("977051", 365, 265, 410, 261, 3)
    cottage(p, 386, 262, .84, t * 2 + 4, style="shop")
    for i in range(17):
        x = 397 + 17 * i
        pine(p, x, 321 - 22 * cos(i * 0.32), rng.uniform(30, 75), "092136", "114250")
    p.path(
        "091b2d",
        [
            (352, 307),
            (434, 279),
            (480, 296),
            (507, 289),
            (545, 312),
            (584, 304),
            (622, 316),
            (674, 296),
            (741, 311),
            (683, 325),
            (561, 330),
            (446, 342),
        ],
    )
    for i in range(22):
        x = 450 + 12 * i
        y = 341 - i * 0.9 + sin(2 * t + i) * 2
        p.line("407ba6a4", x, y, x + 12 + sin(i) * 7, y, 1.4)


def lighthouse(p, t):
    p.layer("luz")
    x, y = LAMP
    # A rotating lens seen in projection. The beam folds into a flare face on.
    c, s = cos(t), sin(t)
    slices = 52 if abs(c) > 0.001 else 0
    for i in range(1, slices + 1):
        f = i / slices
        reach = 481 * c * f
        end = y + f * (33 + 33 * s)
        width = 6 + f * (17 + (i % 7) * 5) * abs(c)
        p.path(
            alpha("ffbb50", 4 + 5 * abs(c)),
            [(x, y - 7), (x + reach, end - width), (x + reach, end + width), (x, y + 7)],
        )
    for k in (-0.65, -0.38, 0.34, 0.46, 0.62):
        p.line("ffdb9122", x, y + 6 * k, x + 399 * c, y + 27 + 27 * s + k * 31 * abs(c), 1)
    p.layer("faro")
    p.path("07162b", [(531, 191), (544, 93), (582, 93), (595, 191)])
    p.path("d2bba7", [(535, 188), (546, 98), (580, 98), (591, 188)])
    p.path("ffe0af", [(574, 101), (580, 101), (591, 188), (581, 188)])
    for h in [112, 150]:
        w = 17 + (h - 98) * 0.125
        p.path("b44539", [(x - w, h), (x + w, h), (x + w + 2, h + 16), (x - w - 2, h + 16)])
    p.path("142443a3", [(535, 188), (546, 98), (562, 98), (557, 188)])
    p.path("18253e", [(539, 91), (587, 91), (583, 102), (543, 102)])
    for h in [110, 141, 170]:
        p.rect("12253b", 564, h - 3, 6, 10)
        p.rect("ffb441", 565, h - 2, 3.5, 7)
    p.rect("142235", 554, 174, 12, 16)
    p.rect("ffc373", 557, 177, 7, 12)
    p.rect("101729", 530, 189, 66, 5)
    p.rect("0a1426", 530, 88, 66, 6)
    p.rect("b77148", 532, 88, 62, 2)
    p.rect("522f29", 542, 61, 42, 26)
    p.rect("ffa71e", 545, 62, 36, 24)
    p.oval("fff9bd", x, y, 13, 11)
    for u in (542, 550, 576, 583):
        p.line("512c21", u, 62, u, 88, 2)
    p.path(
        "080e20",
        [
            (536, 62),
            (541, 56),
            (545, 56),
            (547, 45, 558, 43, 563, 38),
            (579, 46, 580, 52, 581, 56),
            (586, 56),
            (590, 62),
        ],
    )
    p.line("050f1d", x, 22, x, 43, 2.6)
    p.oval("ff9955", x, 23, 2.4)
    p.line("af5840", 542, 60, 584, 60, 2)
    p.line("10182a", 532, 80, 594, 80, 1.6)
    for u in range(532, 595, 6):
        p.line("10182a", u, 80, u, 89, 1.4)
    p.glow("ff9e26", x, y, 76 + max(0, s) ** 12 * 30, 22 + 18 * max(0, s) ** 12, 15)
    p.glow("ffdf56", x, y, 26, 48)
    p.oval("fffddd", x, y, 7 + max(0, s) ** 16 * 5)
    p.line("fff1b1", x - 15, y, x + 15, y, 1.5)


def near_shore(p, t):
    p.layer("bosque")
    rng = random.Random(781)
    for mirror in (False, True):

        def at(x, mirror=mirror):
            return W - x if mirror else x

        shore = [
            (0, 237),
            (90, 251),
            (131, 273),
            (243, 254),
            (356, 304),
            (380, 326),
            (441, 339),
            (480, 369),
            (469, 376),
            (520, 388),
            (556, 413),
            (535, 416),
            (550, 436),
            (527, 442),
            (566, 464),
            (575, 480),
            (0, 480),
        ]
        p.path(
            "091929", [(at(x), y + (12 * sin(i * 2) if mirror else 0)) for i, (x, y) in enumerate(shore)]
        )
        for i in range(11):
            x = 437 + 10 * i
            y = 353 + 9 * i + (12 if mirror else 0)
            p.path(
                "142a40",
                [(at(x - 28), y), (at(x - 12), y - 5), (at(x + 9), y + 6), (at(x - 4), y + 7)],
            )
            p.line("285379", at(x + 5), y + 8, at(x + 18), y + 8, 1.2)
        for i in range(22):
            x = i * 15
            y = 270 + 0.18 * x + 14 * sin(0.047 * x)
            h = rng.uniform(43, 139) * (1 - x / 650)
            if not (mirror and 76 < x < 158):
                pine(p, at(x), y, h, "0d2836", "145052")
        homes = (
            [
                (291, 313, 0.92, "shop"),
                (230, 292, 0.70, "cabin"),
                (91, 281, 1.12, "clock"),
                (166, 273, 0.74, "chalet"),
            ]
            if mirror
            else [
                (338, 325, 1.03, "chalet"),
                (211, 283, 0.95, "cabin"),
                (265, 299, 0.66, "cabin"),
                (113, 268, 1.34, "tavern"),
            ]
        )
        # A winding path recedes behind the pines and separates the two rows.
        lane = [
            (at(0), 304),
            (at(100), 283, at(131), 273, at(209), 296),
            (at(272), 321, at(315), 307, at(371), 350),
            (at(406), 377, at(359), 383, at(383), 410),
        ]
        p.path("283049", lane, 11)
        p.path("775444", lane, 4)
        for u, v in ((52, 291), (149, 283), (242, 307), (312, 323)):
            p.line("152439", at(u), v, at(u), v - 10, 2)
            p.oval("ffce66", at(u), v - 10, 2.4)
            p.glow("ff9b38", at(u), v - 10, 9, 62, 3)
        for x, y, s, style in homes:
            cottage(p, at(x), y, s, t * 3 + x, smoke=x in (211, 113), style=style)
        for i in range(18):
            x = i * 25
            y = 370 + 0.16 * x + 17 * cos(0.052 * x)
            # Keep the inn door and the clock clear without reseeding the forest.
            height = rng.uniform(72, 136)
            if 38 < x < 350:
                height = min(height, y - (295 + max(0, x - 153) * 0.23))
                height = max(26, height)
            pine(p, at(x), y, height, "061528", "0b3440")
        homes = (
            [
                (78, 385, 1.94, "cabin"),
                (193, 361, 1.19, "cabin"),
                (278, 388, 1.28, "chalet"),
                (383, 420, 1.35, "cabin"),
            ]
            if mirror
            else [
                (48, 402, 1.64, "cabin"),
                (145, 378, 1.46, "chalet"),
                (376, 419, 1.24, "shop"),
                (269, 412, 1.7, "cabin"),
            ]
        )
        for x, y, s, style in homes:
            cottage(p, at(x), y, s, t * 2 + x, smoke=x in (48, 269, 193), style=style)
        for i in range(12):
            x = i * 43
            pine(p, at(x), 515, rng.uniform(102, 189) * (1 - x / 720), "040c19", "0b202b")
        for i in range(11):
            x = i * 40
            pine(p, at(x + 18), 500, rng.uniform(61, 115), "030916")
        for i in range(17):
            x, y = at(rng.uniform(20, 443)), rng.uniform(324, 477)
            p.oval(
                alpha("ffd56a", 125 + 117 * sin(t * 3 + i)),
                x + 6 * sin(t + i),
                y + 7 * cos(t + i),
                1.8,
            )


def sail(p, t):
    p.layer("velero")
    x, y = 775 + 11 * sin(t), 265 + 1.8 * sin(3 * t)
    p.line("06162d", x, y, x, y - 44, 2)
    p.path(
        "bbe1f5",
        [(x - 3, y - 42), (x - 3, y - 5), (x - 25, y - 5), (x - 10, y - 17, x - 3, y - 42)],
    )
    p.path("63889f", [(x + 2, y - 31), (x + 16, y - 7), (x + 2, y - 6)])
    p.path("081227", [(x - 27, y - 2), (x + 23, y - 2), (x + 14, y + 5), (x - 16, y + 5)])
    p.glow("ff9f46", x + 9, y - 3, 9, 67, 5)
    p.oval("ffe4a1", x + 9, y - 3, 2.4)
    for i in range(9):
        u = x - 12 + sin(i + t * 3) * 4
        p.line(alpha("96cfea", 114 - 11 * i), u, y + 7 + i * 3, u + 18 - i, y + 7 + i * 3, 1.7)


def glare(p, t, drift):
    """Cast the lantern through the mist without bleaching the shoreline."""
    focus = max(0, sin(t)) ** 14
    if focus < 0.002:
        return
    p.layer("contraluz")
    x, y = LAMP
    offset = 185 * cos(t)
    # Amber falloff, broadest across the water. Keep the sky at the edges.
    p.rect(alpha("ff8b14", 36 * focus), 0, 0, W, H)
    for i in range(48):
        u = 1 - i / 48
        p.oval(
            alpha("ffb51b", 28 * focus * (1 - u)),
            600 + offset,
            y + 68,
            (100 + 500 * u) * (0.65 + 0.35 * focus),
            48 + 270 * u,
        )
    p.glow("ffe567", x + offset, y + 35, 110 + 330 * focus, 36 * focus, 24)

    # Shafts between the lantern panes and specks crossing the optical path.
    rng = random.Random(283)
    for i in range(22):
        a = TAU * i / 22 + 0.09 * sin(drift + i)
        length = rng.uniform(210, 670)
        width = rng.uniform(0.012, 0.095)
        p.path(
            alpha("fff39a", focus * rng.uniform(12, 47)),
            [
                (x, y),
                (x + length * cos(a - width), y + length * sin(a - width)),
                (x + length * cos(a + width), y + length * sin(a + width)),
            ],
        )
    for i in range(38):
        u = rng.uniform(100, 1100) + sin(drift * 2 + i) * 25
        v = rng.uniform(28, 420) + 26 * cos(drift * 2 + i * 3)
        p.oval(alpha("ffed96", focus * (120 + 110 * sin(drift * 3 + i))), u, v, 1 + i % 4)

    p.glow("fff8c2", x, y, 145, 72 * focus, 16)
    for i in range(10):
        p.oval(alpha("fff5ad", 62 * focus), x, y, (540 - i * 47) * focus, 1 + i)
    for i in range(9):
        p.oval(alpha("fffef2", 105 * focus), x, y, (37 - 3 * i) * focus)
    for angle in (0.76, -0.76, math.pi / 2):
        dx = cos(angle) * 49 * focus
        dy = sin(angle) * 49 * focus
        p.path(alpha("ffffff", 207 * focus), [
            (x - dx, y - dy), (x - dy * .09, y + dx * .09),
            (x + dx, y + dy), (x + dy * .09, y - dx * .09)])
    p.oval(alpha("ffffff", 255 * focus), x, y, 14 * focus)
    # Broken reflections run down the channel between the two shores.
    for i in range(16):
        u = x + 45 + 8 * sin(i * 2 + drift * 3)
        v = 333 + i * 7
        r = 5 + 21 * (.5 + .5 * sin(drift * 4 + i * 1.7))
        p.line(alpha("ffcc59", focus * (133 - i * 7)), u - r, v, u + r, v, 2.4)


# Separate pen strokes let the spark follow each letter's actual geometry.
# Coordinates are local to each glyph, with a common 100-unit cap height.
LETTERING = (
    (0, ((0, 0), (70, 0)), ((35, 0), (35, 100)), ((0, 100), (70, 100))),
    (
        118,
        (
            (78, 0),
            (14, 0),
            (0, 14),
            (0, 36),
            (14, 50),
            (64, 50),
            (78, 64),
            (78, 86),
            (64, 100),
            (0, 100),
        ),
    ),
    (242, ((0, 0), (41, 52), (82, 0)), ((41, 52), (41, 100))),
    (377, ((78, 0), (20, 0), (0, 20), (0, 80), (20, 100), (78, 100))),
    (502, ((22, 0), (0, 22), (0, 78), (22, 100), (62, 100), (84, 78), (84, 22), (62, 0), (22, 0))),
    (637, ((0, 100), (0, 0), (50, 0), (80, 30), (80, 70), (50, 100), (0, 100))),
    (768, ((72, 0), (0, 0), (0, 100), (72, 100)), ((0, 50), (58, 50))),
)


def spark(p, x, y, radius, fade=1):
    if radius < 0.01:
        return
    for size, color in ((1, "da6110"), (0.67, "fffceb")):
        r = radius * size
        p.path(
            alpha(color, 255 * fade),
            [
                (x + a * r, y + b * r)
                for a, b in (
                    (0, -1),
                    (0.22, -0.22),
                    (1, 0),
                    (0.22, 0.22),
                    (0, 1),
                    (-0.22, 0.22),
                    (-1, 0),
                    (-0.22, -0.22),
                )
            ],
        )


def wordmark(p, seconds):
    """Trace the lettering in front of the lantern, then let it dissolve."""
    if seconds <= 0 or seconds >= HOLD:
        return
    p.layer("firma")
    fade = min(1, (HOLD - seconds) / 0.6)
    cursor = None
    letter_time = 0.32
    writing = seconds / letter_time
    for i, (left, *strokes) in enumerate(LETTERING):
        if writing <= i:
            break
        travel = (writing - i) * sum(
            math.dist(a, b) for stroke in strokes for a, b in pairwise(stroke)
        )
        ink = "11172f" if i < 3 else "123453"
        paths = []
        for stroke in strokes:
            points = [stroke[0]]
            for a, b in pairwise(stroke):
                length = math.dist(a, b)
                k = min(1, travel / length)
                points.append(tuple(u + k * (v - u) for u, v in zip(a, b)))
                travel -= length
                if travel <= 0:
                    break
            path = [
                (600 + 0.86 * (left + x + 0.10 * (50 - y) - 420), 141 + 0.87 * y) for x, y in points
            ]
            paths.append(path)
            cursor = path[-1]
            if travel <= 0:
                break

        for path in paths:
            p.path(alpha("6c320b", 175 * fade), [(x, y + 8) for x, y in path], 29)
            p.path(alpha("ffec87", 250 * fade), [(x, y + 3) for x, y in path], 29)
        for path in paths:
            p.path(alpha(ink, 255 * fade), path, 24)

    if writing < len(LETTERING):
        x, y = cursor
        p.glow("fff9b0", x, y, 54, 88, 10)
        spark(p, x, y, 34)
    else:
        # A glint races under the signature and settles inside the O.
        k = min(1, (seconds - letter_time * len(LETTERING)) / 0.76)
        x = 256 + 688 * (1 - (1 - k) ** 2)
        p.path(alpha("672f08", 165 * fade), [(250, 265), (x, 261), (x, 268)])
        p.line(alpha("ffe888", 248 * fade), 250, 262, x, 262, 3)
        if x > 600:
            spark(p, 600, 263, 14 * min(1, (x - 600) / 66), fade)
        spark(p, x, 263, 24 * (1 - k))
        spark(p, 707, 185, 21 * k + 9 * sin(math.pi * k), fade)


def program(phase=0.0):
    elapsed = (TURN + HOLD) * (phase % 1)
    title = min(HOLD, max(0, elapsed - TURN / 4))
    angle = TAU * (elapsed - title) / TURN
    ambient = TAU * (phase % 1)
    push = max(0, sin(angle)) ** 8
    pen = Pen()
    sky(pen, ambient)
    mountains(pen)
    water(pen, ambient)
    pen.zoom = 1 + 0.025 * push
    viaduct(pen, ambient)
    pen.zoom = 1 + 0.055 * push
    cliffs(pen, ambient)
    lighthouse(pen, angle)
    pen.zoom = 1 + .09 * push
    sail(pen, ambient)
    pen.zoom = 1 + .103 * push
    near_shore(pen, ambient)
    pen.zoom = 1
    glare(pen, angle, ambient)
    wordmark(pen, title)
    return "\n".join(pen.ops) + "\n"


def scene_rgb(sheets):
    """Rasterise one frame. A sheet is a program, or a program and its opacity."""
    import gi
    import isyvg

    gi.require_version("Rsvg", "2.0")
    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf, Rsvg

    image = None
    for sheet in sheets:
        text, opacity = sheet if isinstance(sheet, tuple) else (sheet, 1)
        layer = Rsvg.Handle.new_from_data(isyvg.run_to_svg(text)).get_pixbuf()
        if image is None:
            image = layer
        else:
            layer.composite(image, 0, 0, W, H, 0, 0, 1, 1, GdkPixbuf.InterpType.NEAREST, round(255 * opacity))
    width, height = W // 2, H // 2
    small = image.scale_simple(width, height, GdkPixbuf.InterpType.BILINEAR)
    assert small.get_n_channels() == 4 and small.get_rowstride() == width * 4
    rgb = bytearray(small.get_pixels())
    del rgb[3::4]
    return bytes(rgb)


def frame_rgb(index):
    return scene_rgb([program(index / (FPS * (TURN + HOLD)))])


def compile_scene(destination, frame=frame_rgb, extra=0, calm=None):
    """Rasterise the ISyVG frames once, so opening chat needs no SVG toolkit.

    ``extra`` frames follow the loop. The player swaps them in now and then.
    ``calm`` can bring a frame closer to its base, so that less of it changes.
    """
    import struct
    import zlib
    from multiprocessing import Pool

    frames = FPS * (TURN + HOLD) + extra
    start = FPS * TURN // 4
    end = start + FPS * HOLD
    chunks = []
    with Pool(4) as pool:
        for index, rgb in enumerate(pool.imap(frame, range(frames))):
            # Two keyframes keep both the night and the gold scene random-access.
            if index == 0:
                night = rgb
            elif index == start:
                gold = rgb
            else:
                base = gold if start < index <= end else night
                if calm:
                    rgb = calm(rgb, base)
                delta = int.from_bytes(rgb, "little") ^ int.from_bytes(base, "little")
                rgb = delta.to_bytes(len(rgb), "little")
            chunks.append(zlib.compress(rgb, 6))
    header = struct.pack(">8sHHHHH", b"ISYFARO3", W // 2, H // 2, frames, start, end)
    sizes = struct.pack(f">{frames}I", *(len(chunk) for chunk in chunks))
    destination.write_bytes(header + sizes + b"".join(chunks))


if __name__ == "__main__":
    import argparse
    from pathlib import Path

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="Output .isyvg program or compiled .rgbz animation")
    parser.add_argument("--phase", type=float, default=0.0)
    args = parser.parse_args()
    if args.output.suffix == ".isyvg":
        args.output.write_text(program(args.phase), encoding="utf-8")
    elif args.output.suffix == ".rgbz":
        compile_scene(args.output)
    else:
        parser.error("expected .isyvg or .rgbz")
