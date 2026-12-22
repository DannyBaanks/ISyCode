"""Faro Azul in December: the same ISyVG village under snow and Christmas lights.

The base scene lives in ``faro_azul.py``. This decorator repaints the ground,
loads the roofs and pines with snow and hangs the lights. Everything is still
drawn by the vector pen, and phase 1 returns to phase 0.
"""

from __future__ import annotations

import random

from faro_azul import H, LAMP, MOON, TAU, W, alpha, compile_scene, cos, sheets, sin

BULBS = ("ff4d5a", "ffd23f", "3fa9ff", "3ddc84", "ff7ac2")
SNOW, SHADE = "eaf4ff", "a9c5e6"

# Ground, rock and far slopes under moonlit snow. Keys are Faro Azul's colours.
PALETTE = {
    # near shore, its ledges, the lane and the drifting specks
    "091929": "6d8db8", "142a40": "b5cde8", "285379": "e3f0fc", "283049": "8aa5ca", "ffd56a": "eef7ff",
    # headlands and the lighthouse island
    "0b192c": "4a658f", "263549": "93afd2", "111c31": "4a658f", "264060": "9ab6d8", "243753": "86a3c9",
    "112339": "56729c", "111932": "4f6a94", "1b3350": "86a2c8", "113345": "b4cce7", "202c45": "9bb5d6",
    "091b2d": "6482ae", "425270": "c4d8ee", "30435b": "7c97bd",
    # peaks and hills
    "505c89": "7385b0", "293f67": "7f9ac4", "172c50": "4c6796", "516e97": "b4cce8", "b0d3eb": "f1f8ff",
    "354c70": "7690b9", "253f5d": "5f7ba7", "192f4a": "4b6792",
    # snow on the viaduct parapet
    "73869b": "eaf4ff",
}


class Christmas:
    palette = PALETTE

    def __init__(self):
        self.t = 0.0

    def bulb(self, p, x, y, i, r=2.3, fade=1):
        """One bulb. Neighbours fade in turn, a whole number of times per loop."""
        color = BULBS[i % len(BULBS)]
        lit = 0.5 + 0.5 * sin(self.t * 6 + i * 2.4)
        p.glow(color, x, y, r * 3.6, (45 + 55 * lit) * fade, 3)
        p.oval(alpha(color, (170 + 85 * lit) * fade), x, y, r)

    def string(self, p, points, step, r=2.3, start=0, cable=None):
        """Evenly spaced bulbs along a polyline."""
        i, carry = start, step / 2
        for (x0, y0), (x1, y1) in zip(points, points[1:]):
            if cable:
                p.line(cable, x0, y0, x1, y1, 1)
            length = ((x1 - x0) ** 2 + (y1 - y0) ** 2) ** 0.5
            while carry <= length:
                k = carry / length
                self.bulb(p, x0 + k * (x1 - x0), y0 + k * (y1 - y0), i, r)
                carry += step
                i += 1
            carry -= length

    def pine(self, p, x, y, h):
        tiers = range(4) if h > 48 else (0, 2)
        for i in tiers:
            r = h * (0.067 + i * 0.035)
            v = y - h + h * (0.27 + i * 0.20)
            top = y - h if i == 0 else v - 0.17 * h
            neck = 0 if i == 0 else r * 0.3
            p.path(SHADE if h < 60 else SNOW, [
                (x - r * 0.98, v - 0.005 * h), (x - neck, top), (x + neck, top),
                (x + r * 0.7, v - 0.05 * h), (x + r * 0.2, v - 0.075 * h),
                (x - r * 0.25, v - 0.035 * h), (x - r * 0.5, v - 0.055 * h)])

    def house(self, p, x, y, s, phase, style):
        def poly(color, *points):
            p.path(color, [(x + s * u, y + s * v) for u, v in points])

        def lights(*points):
            seed = int(x) % 5
            self.string(p, [(x + s * u, y + s * v) for u, v in points],
                        max(7.5, 7 * s), max(1.7, 1.7 * s), seed)

        if style == "clock":
            poly(SNOW, (-21, -45), (-9, -57), (0, -79), (3, -68), (-1, -60), (2, -54), (-5, -51), (-9, -46))
            poly(SHADE, (3, -68), (9, -57), (22, -45), (12, -47), (7, -53))
            poly(SNOW, (-17, -24), (-16, -27), (17, -27), (18, -24))
            lights((-17, -21), (17, -21))
        elif style == "chalet":
            poly(SNOW, (-28, -1), (-26, -6), (0, -50), (3, -45), (-3, -36), (-7, -31), (-12, -21), (-21, -3))
            poly(SHADE, (0, -50), (12, -42), (30, -3), (25, -2), (15, -21), (11, -24), (6, -33), (0, -37))
            poly(SNOW, (-17, -9), (-16, -12), (16, -12), (17, -9))
            lights((-20, 0), (0, -35), (20, 0))
        elif style == "shop":
            poly(SNOW, (-30, -22), (-18, -37), (16, -37), (30, -22), (23, -25), (16, -22), (8, -27),
                 (0, -23), (-8, -27), (-16, -22), (-23, -25))
            lights((-25, -20), (25, -20))
        elif style == "tavern":
            poly(SNOW, (-39, -29), (-29, -48), (23, -48), (39, -29), (32, -32), (26, -37), (18, -34),
                 (12, -40), (6, -36), (-10, -45), (-24, -30), (-31, -33))
            poly(SNOW, (-30, -27), (-10, -52), (10, -27), (5, -27), (-10, -45), (-25, -27))
            poly(SNOW, (7, -53), (8, -57), (17, -57), (18, -53))
            lights((-36, -28), (36, -28))
            lights((-32, -16), (32, -16))
        else:
            poly(SNOW, (-10, -38), (13, -38), (29, -16), (23, -19), (17, -16), (11, -21), (4, -17), (-6, -31))
            poly(SHADE, (-29, -15), (-11, -38), (-6, -32), (-10, -29), (-21, -15))
            poly(SNOW, (7, -38), (8, -41), (16, -41), (17, -38))
            lights((-21, -15), (-10, -28), (1, -15), (27, -15))

    def sky(self, p, t):
        """The sleigh crosses the moon once per loop, outside the still frame."""
        self.t = t
        x = -130 + 1480 * (t / TAU - 0.46) / 0.52
        if not -110 < x < W + 110:
            return
        p.layer("trineo")
        y = MOON[1] + 6 - 16 * sin((x - 300) / 230)
        ink = "050a18"
        p.path(ink, [(x - 78, y - 12), (x - 74, y + 5), (x - 42, y + 5), (x - 34, y - 6),
                     (x - 48, y - 4), (x - 56, y - 6), (x - 68, y - 6)])
        p.line(ink, x - 80, y + 10, x - 36, y + 10, 2)
        p.oval("8c1c2c", x - 54, y - 11, 7, 8)
        p.oval("f0c9a8", x - 53, y - 20, 3.6)
        p.path("c2293a", [(x - 58, y - 21), (x - 50, y - 23), (x - 62, y - 30)])
        p.oval("5a3b24", x - 68, y - 11, 8, 8)
        p.line("d9b36a", x - 36, y - 3, x + 64, y - 5, 0.9)
        for i in range(3):
            u, v = x - 8 + 30 * i, y - 1 + 2 * sin(t * 12 + i * 2)
            kick = 5 * sin(t * 24 + i * 2)
            p.oval(ink, u, v, 10, 4.4)
            p.line(ink, u + 7, v - 2, u + 13, v - 10, 3.4)
            p.oval(ink, u + 15, v - 11, 4.4, 2.6)
            p.line(ink, u + 12, v - 12, u + 8, v - 20, 1.3)
            p.line(ink, u + 13, v - 12, u + 15, v - 20, 1.3)
            for leg in (-7, 6):
                p.line(ink, u + leg, v + 2, u + leg + kick, v + 11, 1.7)
        p.glow("ff3b3b", u + 20, v - 10, 11, 80, 4)
        p.oval("ff5b4d", u + 20, v - 10, 2.6)
        for i in range(16):
            k = i / 16
            p.oval(alpha("ffe9a8", 190 * (1 - k)), x - 84 - 95 * k, y + 5 * sin(i * 2.1) + 6 * k, 1.8 - k)

    def island(self, p, t):
        p.layer("navidad")
        # Lights wind down the tower and swing from the gallery to the village.
        for k, h in enumerate((106, 128, 150, 172)):
            w = 17 + (h - 98) * 0.125
            self.string(p, [(LAMP[0] - w, h), (LAMP[0] + w, h + 9)], 9, 2.2, k)
        for a, b, sag in (((533, 95), (452, 166), 20), ((593, 95), (668, 176), 22)):
            curve = [(a[0] + (b[0] - a[0]) * k / 8, a[1] + (b[1] - a[1]) * k / 8 + 4 * sag * (k / 8) * (1 - k / 8))
                     for k in range(9)]
            self.string(p, curve, 14, 2.3, 1, "0b1630")
        # A knitted hat sits on the lantern room, clear of the lens.
        p.path("9f1826", [(538, 57), (541, 38, 552, 20, 570, 12), (590, 8, 603, 20, 606, 34),
                          (598, 27, 590, 27, 584, 32), (587, 40, 588, 48, 588, 57)])
        p.path("d92f3f", [(544, 55), (547, 38, 557, 22, 572, 16), (590, 11, 600, 21, 604, 31),
                          (592, 21, 582, 24, 574, 31), (570, 38, 568, 46, 569, 55)])
        p.oval("ffffff", 606, 36, 6)
        p.path(SNOW, [(533, 61), (532, 52, 540, 53, 563, 53), (586, 53, 594, 52, 593, 61), (563, 64, 533, 61)])
        self.tree(p, 676, 262, 94)
        # Snow settles on the gallery and along the quay.
        p.path(SNOW, [(529, 90), (536, 87), (590, 87), (597, 90)])

    def tree(self, p, x, y, h):
        """The village tree, tall enough to read across the bay."""
        p.glow("ffcf70", x, y - h * 0.5, h * 0.75, 34, 8)
        p.oval("30486e", x, y + 1, h * 0.36, 4)
        p.rect("4a2c22", x - 4, y - 9, 8, 10)
        for i in range(4):
            r, v = h * (0.15 + 0.065 * i), y - h * (0.72 - 0.21 * i)
            top = v - h * 0.26
            p.path("0f5136", [(x - r, v), (x, top), (x + r, v), (x, v + 4, x - r, v)])
            p.path("1c7a4d", [(x - r, v), (x, top), (x + r * 0.15, v), (x - r * 0.4, v + 3, x - r, v)])
            p.path(SNOW, [(x - r, v), (x - r * 0.45, v - h * 0.13), (x - r * 0.4, v - h * 0.05)])
        for i in range(4):
            r, v = h * (0.13 + 0.065 * i), y - h * (0.74 - 0.21 * i)
            self.string(p, [(x - r, v - 5), (x, v), (x + r, v - 5)], 10, 2.6, i * 2)
        pulse = 0.5 + 0.5 * cos(self.t * 4)
        p.glow("ffe477", x, y - h, 20 + 5 * pulse, 85, 6)
        self.star(p, x, y - h, 8 + 1.5 * pulse)

    def spark(self, p, x, y, radius, fade=1):
        """A snowflake where the everyday signature has a glint."""
        if radius < 0.01:
            return
        r = radius * 1.15
        for color, width in (("1d5f9e", 0.30), ("ffffff", 0.15)):
            for arm in range(6):
                a = TAU * arm / 6 + TAU / 4 + 0.12 * sin(self.t * 5)
                u, v = cos(a), sin(a)
                p.line(alpha(color, 255 * fade), x, y, x + r * u, y + r * v, r * width)
                for side in (-1, 1):
                    b = a + side * TAU / 7
                    p.line(alpha(color, 255 * fade), x + 0.52 * r * u, y + 0.52 * r * v,
                           x + 0.52 * r * u + 0.36 * r * cos(b), y + 0.52 * r * v + 0.36 * r * sin(b),
                           r * width)

    def letter(self, p, paths, grow, fade):
        """The Y stands on a snowy fir that rises while the letter is written."""
        x, foot, h = 483, 244, 144 * grow
        a = 255 * fade
        p.rect(alpha("5a3422", a), x - 8, foot - 0.14 * h, 16, 0.14 * h)
        for i in (2, 1, 0):
            r, v = h * (0.23 + 0.09 * i), foot - h * (0.60 - 0.24 * i)
            top = v - h * 0.38
            p.path(alpha("ffec87", 230 * fade), [(x - r - 6, v + 6), (x, top - 6), (x + r + 6, v + 6)])
            p.path(alpha("0d4a33", a), [(x - r, v), (x, top), (x + r, v), (x, v + 9, x - r, v)])
            p.path(alpha("1c7a4d", a), [(x - r, v), (x, top), (x + r * 0.1, v + 3), (x - r * 0.4, v + 4, x - r, v)])
            for side in (-1, 1):
                p.path(alpha(SNOW, a), [(x + side * r, v), (x + side * r * 0.62, v - h * 0.15),
                                        (x + side * r * 0.5, v - h * 0.02)])
        for path in paths:
            p.path(alpha("07291f", 235 * fade), [(u, v + 3) for u, v in path], 22)
        for path in paths:
            p.path(alpha("fff6d8", a), path, 14)
        if grow == 1:
            for i, (u, v) in enumerate(((-13, 118), (13, 118), (-30, 49), (30, 49), (-37, 22), (37, 22), (-19, 20), (19, 20))):
                self.bulb(p, x + u, foot - v, i, 4.5, fade)
            r = 17 + 2 * cos(self.t * 4)
            self.star(p, x, foot - h + 6, r + 6, fade, "fff6d8")
            self.star(p, x, foot - h + 6, r, fade, "e0263c")

    def star(self, p, x, y, r, fade=1, color="fff3b0"):
        p.path(alpha(color, 255 * fade), [(x + r * a, y + r * b) for a, b in (
            (0, -1), (0.24, -0.3), (1, -0.25), (0.4, 0.2), (0.6, 1), (0, 0.5),
            (-0.6, 1), (-0.4, 0.2), (-1, -0.25), (-0.24, -0.3))])

    def garland(self, p, reach, fade):
        """Bulbs hang from the letter tops and light up as the flake passes."""
        hooks = (240, 340, 432, 534, 640, 752, 862, 960)
        i = 0
        for a, b in zip(hooks, hooks[1:]):
            if a == 432:
                continue  # the fir has its own lights
            def cord(k, a=a, b=b):
                return a + (b - a) * k, 128 + 4 * 30 * k * (1 - k)
            points = [cord(k / 10) for k in range(11)]
            p.path(alpha("14532d", 255 * fade), points, 3)
            for k in (0.1, 0.3, 0.5, 0.7, 0.9):
                x, y = cord(k)
                i += 1
                p.line(alpha("14532d", 255 * fade), x, y, x, y + 6, 4)
                if x <= reach:
                    self.bulb(p, x, y + 12, i, 6, fade)
                else:
                    p.oval(alpha("51607a", 255 * fade), x, y + 12, 6)

    def air(self, p, t):
        """Slow flakes. Each one falls a whole number of canvases per loop."""
        p.layer("nevada")
        rng = random.Random(2412)
        for i in range(130):
            laps = 1 + i % 3
            x = rng.uniform(0, W) + (7 + 5 * laps) * sin(t * laps + i)
            y = (rng.uniform(0, H) + laps * H * t / TAU) % H
            p.oval(alpha("ffffff", 105 + 40 * laps), x, y, 0.9 + 0.55 * laps)


if __name__ == "__main__":
    import argparse
    from pathlib import Path

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="Output .isyvg program or compiled .rgbz animation")
    parser.add_argument("--phase", type=float, default=0.0)
    args = parser.parse_args()
    if args.output.suffix == ".isyvg":
        # Sheets after the first are transparent and go on top, in order.
        for number, sheet in enumerate(sheets(args.phase, Christmas()), 1):
            name = args.output.stem + (f"-{number}" if number > 1 else "")
            args.output.with_stem(name).write_text(sheet, encoding="utf-8")
    elif args.output.suffix == ".rgbz":
        compile_scene(args.output, Christmas())
    else:
        parser.error("expected .isyvg or .rgbz")
