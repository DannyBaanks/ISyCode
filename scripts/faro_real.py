"""Compile the Christmas village at full size, for terminals that draw pictures.

A frame of 1200 x 480 pixels in true colour would make the atlas several times
larger. Here each pixel is one byte into a palette of 256 colours, and each
frame keeps only what changed since the start of its stretch of the loop. The
night and the lettering have a palette each. Small lamps weigh more in it than
their area, so the bulbs keep their colour next to so much blue.

Needs NumPy and SciPy besides what ``faro_azul.py`` uses.
"""

from __future__ import annotations

import struct
import zlib
from multiprocessing import Pool

import numpy as np
from faro_azul import FPS, H, HOLD, TURN, W
from faro_luz import calm
from faro_navidad import FLYBY, FRAMES, frame

START = FPS * TURN // 4
END = START + FPS * HOLD
COUNT = FRAMES + len(FLYBY)
# How much a colour's area counts. 1 is plain area and 0 treats every colour alike.
AREA_WEIGHT = 0.75
# Fixed grain added before the colours are rounded, so gradients do not show bands.
# It is the same in every frame: what stands still costs nothing.
DITHER = 6
_GRAIN = np.random.default_rng(5).uniform(-1, 1, (H, W)).astype(np.float32)
_GRAIN = ((_GRAIN - (np.roll(_GRAIN, 1, 0) + np.roll(_GRAIN, 1, 1)) / 2) * 0.6).reshape(-1, 1)
_BITS = np.arange(1 << 18)
_COLOURS = np.stack([_BITS >> 12, _BITS >> 6 & 63, _BITS & 63], 1) * 4 + 2


def titled(index):
    return START <= index <= END


def oklab(colours):
    """Distances here match how different two colours look."""
    c = colours / 255
    c = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
    lms = np.cbrt(c @ np.array([[0.4122, 0.2119, 0.0883], [0.5363, 0.6807, 0.2817], [0.0514, 0.1074, 0.63]]))
    return lms @ np.array([[0.2105, 1.978, 0.0259], [0.7936, -2.4286, 0.7828], [-0.0041, 0.4506, -0.8087]])


def nearest(points, centres):
    result = np.empty(len(points), int)
    for i in range(0, len(points), 4096):
        result[i : i + 4096] = ((points[i : i + 4096, None] - centres[None]) ** 2).sum(2).argmin(1)
    return result


def draw(index):
    return frame(index, full=True)


def coarse(job):
    """Each pixel's colour rounded to six bits per channel, after calming it against its base."""
    index, base = job
    pixels = draw(index)
    if index not in (0, START):
        pixels = calm(pixels, base)
    pixels = np.frombuffer(pixels, np.uint8).reshape(-1, 3)
    pixels = np.clip(pixels + _GRAIN * DITHER, 0, 255).astype(np.uint8)
    r, g, b = (pixels >> 2).astype(int).T
    return (r << 12 | g << 6 | b).astype(np.uint32)


def palette(counts):
    """Weighted k-means: 256 colours, and the entry each coarse colour maps to."""
    used = np.flatnonzero(counts > 2)
    weight = counts[used] ** AREA_WEIGHT
    order = np.argsort(-weight, kind="stable")[:14000]
    used, weight = used[order], weight[order]
    points = oklab(_COLOURS[used])
    rng = np.random.default_rng(1)
    centres = points[:1]
    distance = ((points - centres[0]) ** 2).sum(1)
    for _ in range(255):
        chance = weight * distance
        pick = points[rng.choice(len(points), p=chance / chance.sum())]
        centres = np.vstack([centres, pick])
        distance = np.minimum(distance, ((points - pick) ** 2).sum(1))

    def average(values, near, fallback):
        total = np.bincount(near, weight, 256)
        sums = np.stack([np.bincount(near, weight * column, 256) for column in values.T], 1)
        return np.where(total[:, None] > 0, sums / np.maximum(total, 1e-9)[:, None], fallback)

    for _ in range(12):
        centres = average(points, nearest(points, centres), centres)
    colours = average(_COLOURS[used], nearest(points, centres), 0).round().astype(np.uint8)
    return colours.tobytes(), nearest(oklab(_COLOURS), oklab(colours.astype(float))).astype(np.uint8)


def squeeze(pixels):
    return zlib.compress(pixels.tobytes(), 9)


def compile_picture(destination):
    with Pool(4) as pool:
        night, gold = pool.map(draw, (0, START))
        jobs = ((index, gold if titled(index) else night) for index in range(COUNT))
        frames = list(pool.imap(coarse, jobs, 3))
        counts = [np.zeros(1 << 18, int), np.zeros(1 << 18, int)]
        for index, pixels in enumerate(frames):
            counts[titled(index)] += np.bincount(pixels, minlength=1 << 18)
        palettes = pool.map(palette, counts)
        frames = [palettes[titled(index)][1][pixels] for index, pixels in enumerate(frames)]
        deltas = [pixels if index in (0, START) else pixels ^ frames[START if titled(index) else 0]
                  for index, pixels in enumerate(frames)]
        chunks = pool.map(squeeze, deltas, 3)
    header = struct.pack(">8sHHHHH", b"ISYREAL1", W, H, COUNT, START, END)
    sizes = struct.pack(f">{COUNT}I", *map(len, chunks))
    destination.write_bytes(header + sizes + palettes[0][0] + palettes[1][0] + b"".join(chunks))


if __name__ == "__main__":
    import argparse
    from pathlib import Path

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="Compiled .rgbz animation")
    compile_picture(parser.parse_args().output)
