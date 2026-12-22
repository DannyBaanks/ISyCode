"""Faro Azul in December: a blue night, a lit village and lettering set in the bay.

``faro_azul.py`` supplies the geography. This scene has its own sky, colours
and light, and a title written with a broad nib. The letters stand on the
island behind the near shore, so trees and roofs overlap them and the water
returns their light. Everything is drawn by the vector pen, and phase 1
returns to phase 0.
"""

from __future__ import annotations

import math
import random
from itertools import pairwise

from faro_azul import (
    FPS, H, HOLD, LAMP, MOON, SEA, TAU, TURN, W, Pen, alpha, cliffs, compile_scene, cos,
    lighthouse, mountains, near_shore, sail, sin, tint, viaduct, water,
)

BULBS = ("ff4d5a", "ffd23f", "3fa9ff", "3ddc84", "ff7ac2")
SNOW, SHADE = "eaf4ff", "a9c5e6"
FRAMES = FPS * (TURN + HOLD)
# The sleigh crosses during these frames of the loop. The atlas keeps them
# apart and the player shows them once every few loops.
FLYBY = range(48, 73)
# Seconds of the loop when the pen starts and when the last trace is gone.
TITLE_IN, TITLE_OUT = 2.2, 8.7

# Ground, rock and far slopes under moonlit snow. Keys are Faro Azul's colours.
PALETTE = {
    # near shore, its ledges, the lane and the drifting specks
    "091929": "3a5280", "142a40": "6686b8", "285379": "b4cdec", "283049": "516c9b", "ffd56a": "dfeaff",
    # headlands and the lighthouse island
    "0b192c": "2c4370", "263549": "6482b2", "111c31": "2f4673", "264060": "6a88b6", "243753": "5876a6",
    "112339": "38517f", "111932": "344c7a", "1b3350": "5977a7", "113345": "7f9cc8", "202c45": "6a88b8",
    "091b2d": "3d5887", "425270": "8eabd2", "30435b": "536f9f",
    # peaks and hills
    "505c89": "33477a", "293f67": "4c68a0", "172c50": "2b4274", "516e97": "86a3d2", "b0d3eb": "d4e5fb",
    "354c70": "4a659b", "253f5d": "3b5488", "192f4a": "2e4577",
    # snow on the viaduct parapet
    "73869b": "c9dcf5",
}


class Canvas(Pen):
    """The pen, plus translation and sheets that fade as a whole."""

    def __init__(self, decor):
        self.shift = 0, 0
        self.fades = {}
        super().__init__(decor)

    def path(self, color, points, width=0):
        if self.shift != (0, 0):
            points = [tuple(v + self.shift[j % 2] for j, v in enumerate(q)) for q in points]
        super().path(color, points, width)

    def sheet(self, name, opacity=1):
        self.ops = [f"CANVAS {W} {H}", "JOIN round", "CAP round"]
        self.fades[len(self.sheets)] = opacity
        self.sheets.append(self.ops)
        self.style = {}
        self.layer(name)

    def pages(self):
        fade = 1
        for number, ops in enumerate(self.sheets):
            fade = self.fades.get(number, fade)
            yield "\n".join(ops) + "\n", fade

    def pool(self, rgb, x, y, rx, ry, strength, steps=7):
        """A flat pool of light on snow or mist."""
        for i in range(steps, 0, -1):
            self.oval(alpha(rgb, strength * (1 - i / (steps + 1))), x, y, rx * i / steps, ry * i / steps)


def curve(*points, steps=18):
    """A chain of cubic segments as a polyline."""
    out = [points[0]]
    for i in range(1, len(points), 3):
        a, b, c, d = points[i - 1 : i + 3]
        for k in range(1, steps + 1):
            t = k / steps
            u = 1 - t
            out.append(tuple(
                u**3 * a[j] + 3 * u * u * t * b[j] + 3 * u * t * t * c[j] + t**3 * d[j] for j in (0, 1)))
    return out


# Uncial capitals: the path of the nib in a 100-unit cap height, and the part
# of each stroke, from 0 to 1, where snow can settle.
_BOWL = curve((60, 22), (50, -4), (4, -6), (4, 50), (4, 106), (48, 106), (64, 80))
GLYPHS = (
    (30, ((curve((2, 10), (10, 5), (20, 5), (28, 7)), (0, 1)),
          (curve((15, 6), (12, 35), (18, 65), (15, 94)), None),
          (curve((1, 97), (10, 94), (20, 95), (29, 98)), None))),
    (58, ((curve((54, 19), (46, 1), (8, -4), (8, 24), (8, 52), (54, 44), (54, 75), (54, 104), (12, 106), (2, 82)),
           (0.05, 0.25)),)),
    (88, ()),  # The Y is a fir. See Title.fir.
    (62, ((_BOWL, (0.06, 0.34)),)),
    (76, ((curve((40, 0), (-9, 4), (-9, 96), (36, 100), (85, 96), (85, 4), (36, 0)), (0.86, 1)),)),
    (76, ((curve((14, 4), (12, 35), (17, 65), (14, 96)), None),
          (curve((-4, 12), (8, 0), (26, 2), (34, 2), (88, 4), (86, 98), (32, 98), (20, 98), (8, 98), (0, 92)),
           (0.08, 0.46)))),
    (62, ((_BOWL, (0.06, 0.34)), (curve((8, 52), (22, 44), (38, 54), (52, 45)), None))),
)
FIR = 2


class Title:
    """Lettering that belongs to the bay. ``clock`` counts seconds since the pen started."""

    scale, left, gap = 1.12, 283, 20
    nib, angle, hair = 21, math.radians(36), 3.2
    ramp = "fff8e6", "ffdf9f", "e8964a"
    edge = "0a1330"

    def __init__(self, decor, clock):
        self.decor = decor
        self.written = max(0, clock / 0.34)
        self.lit = (clock - 2.2) / 1.1
        self.fade = max(0, min(1, (TITLE_OUT - TITLE_IN - clock) / 1.1))
        self.xs, x = [], self.left
        for width, _ in GLYPHS:
            self.xs.append(x)
            x += width * self.scale + self.gap

    def at(self, i, u, v):
        # The baseline follows the curve of the shore.
        middle = self.xs[i] + self.scale * GLYPHS[i][0] / 2
        foot = 322 - 30 * ((middle - 600) / 300) ** 2
        return self.xs[i] + self.scale * u, foot - self.scale * (100 - v)

    def tone(self, v):
        v = max(0, min(0.999, v)) * (len(self.ramp) - 1)
        return tint(self.ramp[int(v)], self.ramp[int(v) + 1], v % 1)

    def sweep(self, p, points, hair, color):
        """The area a broad nib covers when it travels along ``points``."""
        dx, dy = cos(self.angle) * self.nib * self.scale / 2, -sin(self.angle) * self.nib * self.scale / 2
        hair *= self.scale
        for a, b in pairwise(points):
            # Each piece runs under the next one, so no seam shows.
            ox, oy = (b[0] - a[0]) * 0.35, (b[1] - a[1]) * 0.35
            p.path(color(a, b), [(a[0] - dx, a[1] - dy), (b[0] - dx + ox, b[1] - dy + oy),
                                 (b[0] + dx + ox, b[1] + dy + oy), (a[0] + dx, a[1] + dy)])
            for side in (-1, 1):
                p.line(color(a, b), a[0] + side * dx, a[1] + side * dy, b[0] + side * dx, b[1] + side * dy, hair)
        for x, y in (points[0], points[-1]):
            p.line(color((x, y), (x, y)), x - dx, y - dy, x + dx, y + dy, hair)

    def draw(self, p, t):
        if self.written <= 0 or self.fade <= 0:
            return
        k = self.scale
        arrival = min(1, self.written / len(GLYPHS))
        p.sheet("bruma", self.fade * arrival)
        p.pool("081434", 600, 268, 400, 96, 120, 10)
        p.pool("ffac4a", 600, 318, 350, 36, 46)
        self.reflect(p, t)
        p.sheet("titulo", self.fade)
        strokes = []
        for i, (_, paths) in enumerate(GLYPHS):
            grow = min(1, self.written - i)
            if grow <= 0:
                break
            top = self.at(i, 0, 0)[1]
            for path, snow in paths:
                path = path[: max(2, round(grow * len(path)))]
                strokes.append(([self.at(i, *q) for q in path], snow if grow == 1 else None, top))
        for q, _, _ in strokes:
            for d in (6, 3):
                self.sweep(p, [(x + d * k / 2, y + d * k) for x, y in q], self.hair + 4, lambda a, b: self.edge)
            self.sweep(p, q, self.hair + 7, lambda a, b: self.edge)
        for q, _, top in strokes:
            self.sweep(p, q, self.hair, lambda a, b, top=top: self.tone(((a[1] + b[1]) / 2 - top) / (100 * k)))
        dx, dy = cos(self.angle) * self.nib * k / 2, -sin(self.angle) * self.nib * k / 2
        for q, snow, _ in strokes:
            p.path("fffbf0a0", [(x - dx * 0.8, y - dy * 0.8) for x, y in q], 1.6 * k)
            if snow:
                last = len(q) - 1
                cap = [(x + dx * 0.5, y + dy * 0.95 - 1.5 * k)
                       for x, y in q[int(snow[0] * last) : int(snow[1] * last) + 1]]
                p.path("8fb3e0", [(x, y + 2.2 * k) for x, y in cap], 6.4 * k)
                p.path("f4f9ff", cap, 5.4 * k)
        if self.written > FIR:
            self.fir(p, min(1, self.written - FIR), t)
        if self.lit > 0:
            self.garland(p)

    def fir(self, p, grow, t):
        """A fir with a forked crown. Its boughs and trunk are the letter."""
        k = self.scale

        def put(points):
            # Slightly taller than its neighbours, as a tree should be.
            return [self.at(FIR, 44 + (u - 44) * 1.08, 100 + (v - 100) * 1.14) for u, v in points]

        def bough(axis, teeth=5):
            """Needles on both sides of a curved branch, swept towards the trunk."""
            left, right, last = [], [], len(axis) - 1
            for j in range(teeth * 2 + 1):
                f = j / (teeth * 2) * last
                a = min(last - 1, int(f))
                (x0, y0), (x1, y1) = axis[a : a + 2]
                x, y = x0 + (x1 - x0) * (f - a), y0 + (y1 - y0) * (f - a)
                size = math.dist((x0, y0), (x1, y1))
                tx, ty = (x1 - x0) / size, (y1 - y0) / size
                w = 13 if j % 2 else 8
                back = 5 if j % 2 else 0
                left.append((x + ty * w - tx * back, y - tx * w - ty * back))
                right.append((x - ty * w - tx * back, y + tx * w - ty * back))
            return [*left, (x + tx * 8, y + ty * 8), *reversed(right)]

        arms = [curve((44 - s, 58), (44 + s * 12, 48), (44 + s * 27, 28), (44 + s * 38, 5)) for s in (-1, 1)]
        arms = [arm[: max(2, int(grow * len(arm)))] for arm in arms]
        tiers = ((100, 33, 34), (81, 26, 32), (63, 19, 28))
        skirts = [[(44 - r, y), (44 - r * 0.36, y - h * 0.55), (44, y - h), (44 + r * 0.36, y - h * 0.55),
                   (44 + r, y), (44 + r * 0.5, y + 1), (44 + r * 0.25, y + 5), (44, y + 1),
                   (44 - r * 0.25, y + 5), (44 - r * 0.5, y + 1)] for y, r, h in tiers]
        shapes = [put(q) for q in (*skirts, *map(bough, arms))]
        for q in shapes:
            p.path(self.edge, [*q, q[0]], 8 * k)
            p.path(self.edge, [(x + 3 * k, y + 6 * k) for x, y in q])
        x, y = self.at(FIR, 39, 101)
        p.rect("5a3426", x, y, 10 * k, 8 * k)
        for q in shapes:
            p.path("1b7d58", q)
        for y, r, h in tiers:
            p.path("3cc084", put([(44 - r * 0.92, y - 1), (44 - r * 0.3, y - h * 0.55), (44, y - h + 2),
                                  (44 + r * 0.1, y - 5), (44 - r * 0.4, y - 2)]))
            for s in (-1, 1):
                p.path(SNOW, put([(44 + s * r, y - 1), (44 + s * r * 0.46, y - h * 0.45),
                                  (44 + s * r * 0.42, y - 5)]))
        for s, arm in zip((-1, 1), arms):
            p.path("4fd694", put(arm), 8 * k)
            last = len(arm) - 1
            for a, b in ((0.42, 0.62), (0.76, 1)):
                # Only the upper face of a bough holds snow.
                cap = put([(u + s * 6, v + 1) for u, v in arm[int(a * last) : int(b * last) + 1]])
                if len(cap) > 1:
                    p.path("f4f9ff", cap, 4.6 * k)
        if grow < 1:
            return
        ((x, y),) = put([(44, 27)])
        p.glow("ffd77a", x, y, 46, 80, 8)
        self.decor.star(p, x, y, 21 * k, "7a3f12")
        self.decor.star(p, x, y, (16 + cos(t * 3)) * k)
        for i, (u, v) in enumerate(((36, 57), (53, 60), (30, 76), (47, 77), (61, 76), (22, 95), (38, 96), (54, 97), (68, 95))):
            self.decor.bulb(p, *put([(u, v)])[0], i, 3.4 * k)

    def garland(self, p):
        """One cable runs from the left wood to the right one, resting on each letter."""
        rests = [self.at(i, u, v) for i, u, v in (
            (0, 2, 9), (0, 26, 7), (1, 16, 5), (1, 50, 10), (2, 0, -4), (2, 88, -4), (3, 40, 1), (4, 40, -3),
            (5, 36, -1), (6, 40, 1))]
        ends = (rests[0][0] - 95, rests[0][1] - 4), (rests[-1][0] + 110, rests[-1][1] + 6)
        count = 0
        for (x0, y0), (x1, y1) in pairwise((ends[0], *rests, ends[1])):
            if x0 == rests[4][0]:
                continue  # The fir keeps its crown clear for the star.
            span = x1 - x0
            sag = min(24, 0.3 * span)
            cable = [(x0 + span * q / 14, y0 + (y1 - y0) * q / 14 + 4 * sag * (q / 14) * (1 - q / 14)) for q in range(15)]
            p.path("0a1330", cable, 2.4)
            number = max(1, round(span / 34))
            for q in range(number):
                f = (q + 0.5) / number
                x, y = x0 + span * f, y0 + (y1 - y0) * f + 4 * sag * f * (1 - f)
                p.line("0a1330", x, y, x, y + 6, 2.4)
                count += 1
                # The current reaches each bulb in turn, from left to right.
                power = max(0, min(1, (self.lit * 860 + 180 - x) / 60))
                p.oval("0a1330", x, y + 10, 7.6)
                p.oval("44506e", x, y + 10, 5.6)
                if power:
                    self.decor.bulb(p, x, y + 10, count, 5.8, power)

    def reflect(self, p, t):
        """Broken bands of the letters' colour on the water below them."""
        for i, (width, _) in enumerate(GLYPHS):
            x, y = self.at(i, width / 2, 104)
            for j in range(14):
                d = j / 14
                half = width * (0.2 + 0.3 * (0.5 + 0.5 * cos(3 * t + j * 2.3 + i))) * (1 - 0.35 * d)
                u = x + 4 * sin(2 * t + j * 1.7 + i)
                p.line(alpha("4fd39a" if i == FIR else self.ramp[1], 165 * (1 - d)), u - half, y + 68 * d,
                       u + half, y + 68 * d, 2.3)


class Christmas:
    palette = PALETTE

    def __init__(self, t=0.0):
        self.t = t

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
        # A drift at the foot, then snow on the side that faces the moon.
        p.oval("7f9dcc66", x + h * 0.02, y, h * 0.2, h * 0.03)
        for i in range(4) if h > 48 else (0, 2):
            r = h * (0.067 + i * 0.035)
            v = y - h + h * (0.27 + i * 0.20)
            top = y - h if i == 0 else v - 0.17 * h
            neck = 0 if i == 0 else r * 0.3
            p.path("6f8fbf" if h < 60 else "9db8de", [
                (x - r * 0.98, v - 0.005 * h), (x - neck, top), (x + neck, top),
                (x + r * 0.7, v - 0.05 * h), (x + r * 0.2, v - 0.075 * h),
                (x - r * 0.25, v - 0.035 * h), (x - r * 0.5, v - 0.055 * h)])

    def house(self, p, x, y, s, phase, style):
        # Window light spills over the snow at the door.
        p.pool("ff9a3c", x - 2 * s, y + 4 * s, 46 * s, 10 * s, 58)

        def poly(color, *points):
            p.path(color, [(x + s * u, y + s * v) for u, v in points])

        def lights(*points):
            seed = int(x) % 5
            self.string(p, [(x + s * u, y + s * v) for u, v in points],
                        max(7.5, 7 * s), max(1.7, 1.7 * s), seed)

        self.smoke(p, x, y, s, style)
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

    def smoke(self, p, x, y, s, style):
        """Slow puffs from the larger chimneys."""
        flue = {"tavern": (12.5, -57), "cabin": (12, -41)}.get(style)
        if not flue or s < 0.9:
            return
        for j in range(6):
            f = (j / 6 + self.t * 3 / TAU + x * 0.013) % 1
            p.oval(alpha("c3d3ea", 78 * (1 - f) * min(1, f * 6)), x + s * (flue[0] + 16 * f * f + 3 * sin(f * 7 + x)),
                   y + s * (flue[1] - 38 * f), s * (2 + 6 * f))

    def sleigh(self, p, run):
        """An occasional visitor. ``run`` goes from 0 to 1 across the sky."""
        p.layer("trineo")
        x = -110 + 1420 * run
        y = MOON[1] + 4 - 14 * sin((x - 300) / 230)
        run *= TAU
        # Moonlight catches the upper edge of every silhouette.
        for ink, p.shift in (("a9c6ee", (-0.8, -1.8)), ("a9794c", (0, 0))):
            self.team(p, x, y, run, ink)

    def team(self, p, x, y, run, ink):
        body = "c22f42" if ink == "a9794c" else ink
        p.path(body, [(x - 78, y - 12), (x - 74, y + 5), (x - 42, y + 5), (x - 34, y - 6),
                     (x - 48, y - 4), (x - 56, y - 6), (x - 68, y - 6)])
        p.line(ink, x - 80, y + 10, x - 36, y + 10, 2)
        p.oval("8c1c2c", x - 54, y - 11, 7, 8)
        p.oval("f0c9a8", x - 53, y - 20, 3.6)
        p.path("c2293a", [(x - 58, y - 21), (x - 50, y - 23), (x - 62, y - 30)])
        p.oval("5a3b24", x - 68, y - 11, 8, 8)
        p.line("d9b36a", x - 36, y - 3, x + 64, y - 5, 0.9)
        for i in range(3):
            u, v = x - 8 + 30 * i, y - 1 + 2 * sin(run * 12 + i * 2)
            kick = 5 * sin(run * 24 + i * 2)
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
        self.tree(p, 690, 288, 84)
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

    def star(self, p, x, y, r, color="fff3b0"):
        p.path(color, [(x + r * a, y + r * b) for a, b in (
            (0, -1), (0.24, -0.3), (1, -0.25), (0.4, 0.2), (0.6, 1), (0, 0.5),
            (-0.6, 1), (-0.4, 0.2), (-1, -0.25), (-0.24, -0.3))])

    def night(self, p):
        """Deep blue overhead, a cold violet line where the bay meets the peaks."""
        p.layer("firmamento")
        p.gradient(0, W, [(0, "050a1e"), (58, "0b1a40"), (120, "1c3a70"), (160, "3f5f97"), (SEA + 1, "8c86b4")])
        rng = random.Random(366)
        for i in range(130):
            x, y = rng.uniform(6, W - 6), rng.uniform(4, 130)
            r = rng.uniform(0.6, 1.5)
            if math.hypot(x - MOON[0], y - MOON[1]) < 46:
                continue
            # One star in five twinkles. The rest hold still.
            twinkle = (0.5 + 0.5 * cos(self.t * (i % 3 + 1) + i * 5.71)) ** 3 if i % 5 == 0 else 0.3
            p.oval(alpha("e1f0ff", 90 + 150 * twinkle), x, y, r + twinkle * 0.7)
        x, y = MOON
        p.glow("6fa8ff", x, y, 120, 13, 16)
        p.glow("bfe0ff", x, y, 52, 40, 8)
        p.oval("eef6ff", x, y, 28)
        p.oval("cfe0f4", x + 3, y - 2, 25)
        for dx, dy, r in ((7, 8, 9), (14, -7, 6), (-13, -7, 4), (-6, -14, 7), (-9, 10, 3)):
            p.oval("9db7d869", x + dx, y + dy, r)

    def bloom(self, p, angle):
        """The lens turns to face us: a small warm halo, never a wash."""
        focus = max(0, sin(angle)) ** 14
        if focus < 0.002:
            return
        p.layer("contraluz")
        x, y = LAMP
        p.glow("ffc861", x, y, 150, 13 * focus, 18)
        p.glow("fff0c0", x, y, 52, 60 * focus, 9)
        for i in range(5):
            p.oval(alpha("ffe9ae", 30 * focus), x, y, (250 - i * 42) * focus, 1 + i * 0.8)
        p.oval(alpha("fffdf2", 255 * focus), x, y, 11 * focus)

    def air(self, p):
        """Three depths of snow. Each flake falls a whole number of canvases per loop."""
        p.layer("nevada")
        rng = random.Random(2412)
        for depth, (count, laps, r, a) in enumerate(((70, 1, 1.1, 120), (34, 2, 1.8, 165), (12, 3, 3.2, 110))):
            for i in range(count):
                x = rng.uniform(0, W) + (6 + 9 * depth) * sin(self.t * (1 + depth) + i)
                y = (rng.uniform(0, H) + laps * H * self.t / TAU) % H
                p.oval(alpha("f2f7ff", a), x, y, r * rng.uniform(0.75, 1.2))


def sheets(phase=0.0, visitor=False):
    """The scene as ISyVG programs with their opacity, back to front."""
    elapsed = (TURN + HOLD) * (phase % 1)
    held = min(HOLD, max(0, elapsed - TURN / 4))
    angle = TAU * (elapsed - held) / TURN
    t = TAU * (phase % 1)
    decor = Christmas(t)
    p = Canvas(decor)
    decor.night(p)
    mountains(p)
    run = (phase % 1 * FRAMES - FLYBY.start) / len(FLYBY)
    if visitor and 0 <= run < 1:
        decor.sleigh(p, run)
    water(p, t)
    viaduct(p, t)
    cliffs(p, t)
    lighthouse(p, angle)
    decor.island(p, t)
    Title(decor, elapsed - TITLE_IN).draw(p, t)
    p.sheet("orilla")
    # The boat waits in the channel, clear of the lettering.
    p.shift = -172, 134
    sail(p, t)
    p.shift = 0, 0
    p.path(PALETTE["091929"], [(622, 480), (660, 462), (W, 462), (W, 480)])
    near_shore(p, t)
    decor.air(p)
    decor.bloom(p, angle)
    return list(p.pages())


def frame(index, full=False):
    from faro_luz import lit_frame

    if index < FRAMES:
        return lit_frame(sheets(index / FRAMES), full)
    return lit_frame(sheets((FLYBY.start + index - FRAMES) / FRAMES, visitor=True), full)


if __name__ == "__main__":
    import argparse
    from pathlib import Path

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="Output .isyvg program or compiled .rgbz animation")
    parser.add_argument("--phase", type=float, default=0.0)
    args = parser.parse_args()
    if args.output.suffix == ".isyvg":
        # Sheets after the first are transparent and go on top, in order.
        for number, (sheet, _) in enumerate(sheets(args.phase), 1):
            name = args.output.stem + (f"-{number}" if number > 1 else "")
            args.output.with_stem(name).write_text(sheet, encoding="utf-8")
    elif args.output.suffix == ".rgbz":
        from faro_luz import calm

        compile_scene(args.output, frame, len(FLYBY), calm)
    else:
        parser.error("expected .isyvg or .rgbz")
