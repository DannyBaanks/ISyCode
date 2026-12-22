"""Light the vector village as if its shapes had volume.

ISyVG paints flat polygons, which look like cut paper at full size. This pass
draws every program twice: once in colour and once with a number in place of each
path's colour. The numbers say which shape owns a pixel, what lies in
front of it and how far its edge is. From that come rounded relief, contact
shadows, haze, reflections in the water, and lamps that light what is near them.

Everything that is not in the programs is fixed noise, so still parts of the scene
stay identical from one frame to the next. Needs NumPy and SciPy.
"""

from __future__ import annotations

from functools import lru_cache

import numpy as np
from faro_azul import MOON, SEA, SHEET_OPS, H, W
from scipy import ndimage as nd

# Per layer: haze from 0 (near) to 1, relief of its objects, and surface grain.
LAYERS = {
    "firmamento": (0, 0, 0), "cumbres": (0.42, 1.0, 1.0), "estuario": (0, 0, 0), "viaducto": (0.2, 0.7, 0.5),
    "rocas": (0.1, 1.0, 0.9), "luz": (0, 0, 0), "faro": (0.04, 0.9, 0.35), "navidad": (0.04, 0.9, 0.6),
    "bosque": (0, 1.0, 0.8), "orilla": (0, 1.0, 0.8), "velero": (0, 0.8, 0.2), "titulo": (0, 1.3, 0.25),
    "trineo": (0.05, 0.7, 0.1), "bruma": (0, 0, 0), "contraluz": (0, 0, 0), "nevada": (0, 0, 0),
}
NAMES = list(LAYERS)
SOLID = 0xB0
Y, X = np.mgrid[0:H, 0:W].astype(np.float32)


def blur(image, sigma):
    if image.ndim == 2:
        return nd.gaussian_filter(image, sigma, mode="nearest", truncate=3)
    return np.dstack([blur(image[..., i], sigma) for i in range(image.shape[2])])


def smooth(low, high, value):
    t = np.clip((value - low) / (high - low), 0, 1)
    return t * t * (3 - 2 * t)


def linear(c):
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def gamma(c):
    c = np.clip(c, 0, 1)
    return np.where(c <= 0.0031308, c * 12.92, 1.055 * c ** (1 / 2.4) - 0.055)


@lru_cache(maxsize=32)
def noise(scale, seed, octaves=4, stretch=1.0):
    """Cloud-like noise in -1..1."""
    rng = np.random.default_rng(seed)
    total = np.zeros((H, W), np.float32)
    for octave in range(octaves):
        size = max(1.0, scale / 2**octave)
        layer = nd.gaussian_filter(rng.standard_normal((H, W)).astype(np.float32), (size / 2, size / 2 * stretch),
                                   mode="wrap")
        total += layer / layer.std() / 2**octave
    return np.clip(total / total.std() / 2.5, -1, 1)


def number(program, first):
    """The program with one flat colour per solid path, and what each number stands for.

    Naming every path takes extra lines, so it can come back as several programs.
    """
    head = [f"CANVAS {W} {H}", "JOIN round", "CAP round"]
    lines, table, path, programs = [*head], [], [], []
    fill = colour = ""
    name, width = "firmamento", "WIDTH 1"
    for line in program.splitlines():
        op, _, rest = line.partition(" ")
        if op == "FILL":
            fill = rest
        elif op == "COLOR":
            colour = rest
        elif op in {"CANVAS", "JOIN", "CAP"}:
            continue
        elif op == "WIDTH":
            width = line
        elif op == "LAYER":
            name = rest
            lines.append(line)
        elif op in {"MOVE", "LINE", "QUAD", "CURVE"}:
            path.append(line)
        elif op == "CLOSE" or line == "PEN up":
            paint = (colour if fill == "none" else fill).lstrip("#")
            if int(paint[6:8] or "ff", 16) >= SOLID:
                table.append((NAMES.index(name), *(int(paint[i : i + 2], 16) for i in (0, 2, 4))))
                if len(lines) + len(path) + 4 > SHEET_OPS:
                    programs.append("\n".join(lines) + "\n")
                    lines = [*head, f"LAYER {name}"]
                tag = f"#{first + len(table):06x}"
                lines += [f"FILL {'none' if fill == 'none' else tag}", f"COLOR {tag if fill == 'none' else '#00000000'}"]
                lines += [width, *path, line]
            path = []
        else:
            lines.append(line)
    return [*programs, "\n".join(lines) + "\n"], table


def raster(program, crisp=False):
    import gi
    import isyvg

    gi.require_version("Rsvg", "2.0")
    from gi.repository import Rsvg

    svg = isyvg.run_to_svg(program)
    if crisp:  # numbers must not blend at the edges
        svg = svg.replace(b"<svg", b'<svg shape-rendering="crispEdges"', 1)
    image = Rsvg.Handle.new_from_data(svg).get_pixbuf()
    return np.frombuffer(image.get_pixels(), np.uint8).reshape(H, W, 4)


def separate(sheets):
    """Flat colour, owner of every pixel, and the table of owners."""
    flat = np.zeros((H, W, 3), np.float32)
    owner = np.zeros((H, W), np.int32)
    table = [(0, 0, 0, 0)]
    for program, opacity in sheets:
        picture = raster(program).astype(np.float32) / 255
        cover = picture[..., 3:] * opacity
        flat = flat * (1 - cover) + picture[..., :3] * cover
        numbered, rows = number(program, len(table) - 1)
        for part in numbered:
            tags = raster(part, crisp=True).astype(np.int32)
            owner = np.where(tags[..., 3] > 250, tags[..., 0] << 16 | tags[..., 1] << 8 | tags[..., 2], owner)
        table += rows
    return flat, owner, np.array(table)


def edge_distance(owner, jump):
    """Pixels to the nearest shape whose number differs by more than ``jump``."""
    edge = np.zeros((H, W), bool)
    for axis in (0, 1):
        step = np.abs(np.diff(owner, axis=axis)) > jump
        pad = [(0, 0), (0, 0)]
        pad[axis] = (0, 1)
        edge |= np.pad(step, pad)
        pad[axis] = (1, 0)
        edge |= np.pad(step, pad)
    return nd.distance_transform_edt(~edge).astype(np.float32)


def dome(distance, radius):
    """Height of a rounded edge of this radius."""
    t = np.clip(distance / radius, 0, 1)
    return radius * np.sqrt(1 - (1 - t) ** 2)


def relight(sheets):
    flat, owner, table = separate(sheets)
    layer, paint = table[:, 0][owner], table[:, 1:][owner] / 255
    haze, relief, grain = (np.array([v[i] for v in LAYERS.values()], np.float32)[layer] for i in range(3))
    water = layer == NAMES.index("estuario")
    sky = layer == NAMES.index("firmamento")
    solid = relief > 0
    albedo = linear(flat)

    # What shines: warm windows and flames, and small saturated bulbs.
    top, low = paint.max(2), paint.min(2)
    vivid = (top - low) / np.maximum(top, 1e-3)
    area = np.bincount(owner.ravel(), minlength=len(table))[owner]
    warm = (top > 0.92) & (vivid > 0.4) & (paint[..., 1] > 0.55) & (area < 900)
    bulb = (area < 70) & (vivid > 0.5) & (top > 0.75)
    letters = layer == NAMES.index("titulo")
    shine = ((warm | bulb) & ~sky & ~water & ~(letters & (area > 260))).astype(np.float32)

    # Relief: a soft edge on each shape, a larger one on each object, and grain.
    # The strokes of a letter are one body, so only its outline is rounded.
    near = np.where(letters, 0, 0.7 * dome(edge_distance(owner, 0), 4))
    body = np.where(letters, dome(edge_distance(letters.astype(np.int32), 0), 9), dome(edge_distance(owner, 14), 13))
    height = near + 0.9 * body
    height = blur(height * relief, 0.9)
    height += grain * np.where(letters, 0.3, 1) * (0.9 * noise(9, 1) + 0.35 * noise(2.6, 2, 2))
    dy, dx = np.gradient(height)
    normal = np.dstack([-dx, -dy, np.full_like(dx, 1.15)])
    normal /= np.linalg.norm(normal, axis=2, keepdims=True)

    # Moonlight comes from the disc, a little towards us.
    ray = np.dstack([MOON[0] - X, MOON[1] - Y - 60, np.full_like(X, 330)])
    ray /= np.linalg.norm(ray, axis=2, keepdims=True)
    moon = np.clip((normal * ray).sum(2), 0, 1)
    facing = ray[..., 2]
    form = np.where(solid, 0.34 + 0.95 * moon / np.maximum(facing, 0.35) * 0.62, 1)

    # Every shape darkens towards its foot.
    boxes = nd.find_objects(owner)
    start, size = np.zeros(len(table), np.float32), np.ones(len(table), np.float32)
    for index, box in enumerate(boxes, 1):
        if box:
            start[index], size[index] = box[0].start, max(6, box[0].stop - box[0].start)
    fall = np.clip((Y - start[owner]) / size[owner], 0, 1)
    form *= np.where(solid & ~letters, 1.16 - 0.4 * fall * np.minimum(1, size[owner] / 14), 1)

    # Contact shadows: whatever was painted later stands in front.
    shade = np.zeros((H, W), np.float32)
    order = np.where(sky | water, 0, owner).astype(np.float32)
    for reach, strength in ((2, 0.34), (5, 0.34), (11, 0.3)):
        shifted = nd.shift(order, (reach * 0.55, -reach * 0.5), order=0, mode="nearest")
        shade += strength * blur(np.clip((shifted - order - 3) / 40, 0, 1), reach * 0.7)
    form = np.where(letters, 0.2 + 0.72 * form, form)
    form *= 1 - np.where(letters, 0.35, 1) * np.clip(shade, 0, 0.72) * np.where(solid, 1, 0.35)
    form = blur(form, 0.6)  # numbers have hard edges and the colours do not
    colour = albedo * form[..., None] * np.array([0.86, 0.95, 1.12])

    # Lamps. The gradient of their spread light says where it comes from.
    source = albedo * shine[..., None]
    for sigma, gain in ((5, 2.6), (14, 5.5), (34, 7)):
        spread = blur(source, sigma)
        gy, gx = np.gradient(blur(spread.sum(2), 1.5))
        length = np.sqrt(gx**2 + gy**2) + 1e-6
        toward = np.clip((normal[..., 0] * gx + normal[..., 1] * gy) / length + 0.62 * normal[..., 2], 0, None)
        colour += np.where(solid[..., None], (albedo * 0.85 + 0.05) * spread * gain * toward[..., None], spread * 0.25)
    colour = colour * (1 - shine[..., None]) + albedo * 1.15 * shine[..., None]

    # Air between us and the far planes, thicker low over the bay.
    drift = 0.75 + 0.45 * noise(70, 3, 3, 3.5)
    mist = np.clip(haze * (0.55 + 0.75 * smooth(40, SEA, Y)) * drift, 0, 0.8) * solid
    mist = blur(mist, 0.7)
    veil = linear(np.array([0.36, 0.47, 0.72]))
    colour = colour * (1 - mist[..., None]) + veil * mist[..., None] * 0.62
    far = blur(colour, 0.9)
    colour = np.where((haze > 0.3)[..., None], far, colour)

    # The bay mirrors what stands on it, stretched and broken by ripples.
    depth = np.clip(Y - SEA, 0, None)
    ripple = noise(5, 4, 3, 9) * (1 + depth * 0.045)
    still = np.minimum(colour, 0.5)  # lamps must not flood the water
    mirror = np.dstack([
        nd.map_coordinates(still[..., i], [np.clip(SEA - 2 - depth * 0.72 + ripple * 3, 0, SEA - 2), X + ripple * 2.2],
                           order=1, mode="nearest") for i in range(3)])
    mirror = np.dstack([nd.gaussian_filter(mirror[..., i], (2.2, 0.8)) for i in range(3)])
    fresnel = 0.6 * np.exp(-depth / 75) * (0.85 + 0.3 * noise(7, 5, 2, 8))
    glint = np.exp(-(((X - MOON[0]) / (26 + depth * 0.5)) ** 2)) * np.clip(noise(3.2, 6, 2, 7), 0, 1) ** 1.5
    surface = colour * 0.72 + mirror * fresnel[..., None] + glint[..., None] * np.array([0.35, 0.45, 0.6]) * 0.5
    wet = blur(water.astype(np.float32), 0.6)[..., None]
    colour = colour * (1 - wet) + surface * wet

    # Bloom, then the lens: a gentle vignette and a filmic shoulder.
    bright = colour * smooth(0.45, 1.1, colour.max(2))[..., None] + source * 0.5
    colour += 0.16 * blur(bright, 2.5) + 0.3 * blur(bright, 9) + 0.3 * blur(bright, 28)
    colour *= (1 - 0.26 * smooth(0.55, 1.15, np.hypot((X - W / 2) / W * 1.7, (Y - H * 0.45) / H * 1.25)))[..., None]
    colour *= 1.18
    colour = colour * (1 + colour * 0.12) / (1 + colour * 0.42)
    return gamma(colour)


def lit_frame(sheets, full=False):
    """RGB bytes, at half size unless ``full``. A title that fades takes its light and shadows with it."""
    fade = next((opacity for program, opacity in sheets if "LAYER titulo" in program), 1)
    if 0 < fade < 1:
        whole = [(program, min(1, opacity / fade)) for program, opacity in sheets]
        bare = [sheet for sheet in sheets if sheet[1] == 1]
        picture = relight(whole) * fade + relight(bare) * (1 - fade)
    else:
        picture = relight([sheet for sheet in sheets if sheet[1] > 0])
    if not full:
        light = linear(picture)
        picture = gamma((light[::2, ::2] + light[1::2, ::2] + light[::2, 1::2] + light[1::2, 1::2]) / 4)
    return (picture * 255 + 0.5).astype(np.uint8).tobytes()


# A pixel this close to its base frame in every channel keeps the base colour.
SAME = 8


def calm(rgb, base):
    """Drop changes nobody can see. They come from the faint far glow of each blinking lamp."""
    new, old = (np.frombuffer(data, np.uint8).reshape(-1, 3) for data in (rgb, base))
    still = np.abs(new.astype(np.int16) - old).max(1) <= SAME
    return np.where(still[:, None], old, new).tobytes()
