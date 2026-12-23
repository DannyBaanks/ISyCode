"""Render the pictures of ui/assets/escena from ISyCode's vector village.

    QT_QPA_PLATFORM=offscreen python packaging/render_scenery.py OUTPUT

The scenes are the pen programs of scripts/faro_azul.py and scripts/faro_navidad.py,
drawn here with QPainter and lit by scripts/faro_luz.py. Needs NumPy and SciPy, which the
IDE itself does not use. What moves (beam, stars, snow) is left out: the IDE draws it.
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

import faro_azul as azul  # noqa: E402
import faro_luz as luz  # noqa: E402
import faro_navidad as navidad  # noqa: E402
import numpy as np  # noqa: E402
from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter, QPainterPath, QPen  # noqa: E402

W, H = azul.W, azul.H
MOVING = {"luz", "contraluz", "nevada", "velero", "titulo", "firma"}
FRONT = {"faro", "navidad", "orilla", "bosque"}
FRONT_ROWS = 250        # the beam never goes below this row
SIZES = {"tavern": 1.05, "clock": 1.0, "chalet": 1.25, "cabin": 1.3, "shop": 1.25}
# Window glass and its glow with the lamps out. None leaves the stroke out.
DARK = {"ffad3f": "1a2338", "fff4a7": "243049", "ff912b": None, "ffc261": "1a2338", "fff3ab": "243049",
        "ffce6b": "1c2740", "ffce60": "8a6a3c", "ffdf83": "5a5f6e", "ff9531": None}


def color(text: str) -> QColor:
    text = text.lstrip("#")
    result = QColor(int(text[:2], 16), int(text[2:4], 16), int(text[4:6], 16))
    if len(text) == 8:
        result.setAlpha(int(text[6:], 16))
    return result


def draw(program: str, scale: int = 1, layers: set | None = None, smooth: bool = True) -> QImage:
    """Run an ISyVG pen program over a transparent canvas."""
    image = QImage(W * scale, H * scale, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(0)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, smooth)
    painter.scale(scale, scale)
    fill = stroke = None
    width, path, layer = 1.0, QPainterPath(), ""
    for line in program.splitlines():
        op, _, rest = line.partition(" ")
        if op == "LAYER":
            layer = rest
        elif op == "FILL":
            fill = None if rest == "none" else color(rest)
        elif op == "COLOR":
            stroke = color(rest)
        elif op == "WIDTH":
            width = float(rest)
        elif op in {"MOVE", "LINE", "QUAD", "CURVE"}:
            add = {"MOVE": path.moveTo, "LINE": path.lineTo, "QUAD": path.quadTo, "CURVE": path.cubicTo}[op]
            add(*map(float, rest.split()))
        elif op == "CLOSE" or line == "PEN up":
            if op == "CLOSE":
                path.closeSubpath()
            if layers is None or layer in layers:
                painter.setBrush(fill or Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(stroke, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                                    Qt.PenJoinStyle.RoundJoin)
                               if stroke is not None and stroke.alpha() else Qt.PenStyle.NoPen)
                painter.drawPath(path)
            path = QPainterPath()
    painter.end()
    return image


def pixels(image: QImage) -> np.ndarray:
    image = image.convertToFormat(QImage.Format.Format_RGBA8888)
    return np.frombuffer(image.constBits(), np.uint8).reshape(image.height(), image.width(), 4).copy()


def still(program: str) -> str:
    """The program without the layers that move."""
    kept, inside = [], True
    for line in program.splitlines():
        if line.startswith("LAYER "):
            inside = line[6:] not in MOVING
        if inside or line.startswith(("CANVAS", "JOIN", "CAP", "FILL", "COLOR", "WIDTH")):
            kept.append(line)
    return "\n".join(kept) + "\n"


def save(output: Path, name: str, rgb: np.ndarray, alpha: np.ndarray | None = None) -> None:
    height, width = rgb.shape[:2]
    if alpha is None:
        alpha = np.full((height, width), 255, np.uint8)
    data = np.dstack([rgb, alpha]).astype(np.uint8).copy()
    image = QImage(data.data, width, height, width * 4, QImage.Format.Format_RGBA8888)
    if not image.save(str(output / f"{name}.webp"), None, 90):
        raise RuntimeError(f"could not write {name}.webp")


def scenes(output: Path) -> None:
    luz.raster = lambda program, crisp=False: pixels(draw(program, smooth=not crisp))
    for name, sheets in (("azul", [(azul.program(0.0), 1)]), ("navidad", navidad.sheets(0.0))):
        sheets = [(still(program), opacity) for program, opacity in sheets if "LAYER titulo" not in program]
        lit = (luz.relight(sheets) * 255 + 0.5).astype(np.uint8)
        save(output, f"bahia-{name}", lit)
        front = np.zeros((H, W), np.float32)
        for program, opacity in sheets:
            front = np.maximum(front, pixels(draw(program, layers=FRONT))[..., 3] / 255 * opacity)
        save(output, f"bahia-{name}-frente", lit[:FRONT_ROWS], (front[:FRONT_ROWS] * 255).astype(np.uint8))


def sprite(output: Path, name: str, paint, box: tuple, decor=None, dark: bool = False) -> None:
    pen = navidad.Canvas(decor) if decor else azul.Pen()
    if dark:
        real = pen.path

        def path(tone, points, width=0):
            changed = DARK.get(tone[:6], tone[:6])
            if changed is not None:
                real(changed + tone[6:], points, width)
        pen.path = path
    paint(pen)
    programs = [program for program, _ in pen.pages()] if decor else ["\n".join(pen.ops)]
    image = QImage(W * 2, H * 2, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(0)
    painter = QPainter(image)
    for program in programs:
        painter.drawImage(0, 0, draw(program, 2))
    painter.end()
    x, y, width, height = box
    if not image.copy(x * 2, y * 2, width * 2, height * 2).save(str(output / f"{name}.webp"), None, 92):
        raise RuntimeError(f"could not write {name}.webp")


def tower(pen, decor=None) -> None:
    """The lighthouse alone, with its hat and lights in season."""
    layer, path, state = pen.layer, pen.path, {"on": False}

    def only(name):
        state["on"] = name != "luz"
        layer(name)

    pen.layer = only
    pen.path = lambda *a, **k: path(*a, **k) if state["on"] else None
    azul.lighthouse(pen, 3 * math.pi / 2)
    pen.layer, pen.path = layer, path
    if decor:
        string = decor.string
        decor.tree = lambda *_: None
        # Only the lights wound round the tower: the others hang from the village.
        decor.string = lambda p, points, *a, **k: string(p, points, *a, **k) if len(points) == 2 else None
        decor.island(pen, 0.6)


def main() -> int:
    output = Path(sys.argv[1])
    output.mkdir(parents=True, exist_ok=True)
    app = QGuiApplication([])
    scenes(output)
    for season in ("azul", "navidad"):
        for style, size in SIZES.items():
            for dark in (False, True):
                decor = navidad.Christmas(0.6) if season == "navidad" else None
                if decor:
                    decor.smoke = lambda *_, **__: None

                def house(pen, style=style, size=size):
                    pen.layer("bosque")
                    azul.cottage(pen, 200, 300, size, 0.0, False, style)
                sprite(output, f"casa-{style}-{season}" + ("-apagada" if dark else ""), house,
                       (150, 204, 108, 102), decor, dark)
        decor = navidad.Christmas(0.6) if season == "navidad" else None
        sprite(output, f"faro-{season}", lambda pen, decor=decor: tower(pen, decor), (503, 0, 120, 196), decor)
    del app
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
