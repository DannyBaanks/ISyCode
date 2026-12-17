"""Five-row lo-fi room. The animation uses the composer's existing motion clock."""

from functools import lru_cache
from pathlib import Path

from rich.cells import cell_len
from rich.text import Text

from isycode.terminal_art import load_raster, quadrant_lines

ASSET = Path(__file__).with_name("assets") / "lofi_cat.rgbz"
WIDTH, HEIGHT = 80, 10
CLIPS = {"sleep": 1, "walk": 48, "yarn": 24, "watch": 24, "type": 24}


def tool_clip(name: str) -> str:
    if name in {
        "workspace_list",
        "workspace_pack",
        "workspace_read",
        "workspace_read_image",
        "workspace_search",
        "workspace_grep",
        "git_status",
        "git_diff",
        "webfetch",
    }:
        return "watch"
    if name in {
        "workspace_write",
        "workspace_edit",
        "workspace_edit_pack",
        "apply_patch",
    }:
        return "type"
    return "yarn"


def active_clip(lane, now: float) -> str:
    """A quick tool gets a short reaction, scoped to its own turn and lane."""
    cue = lane.cat_cue
    if cue and lane.turn_started_at is not None:
        clip, started = cue
        if started >= lane.turn_started_at and (
            lane.operation_kind == "tool" or now - started < 0.96
        ):
            return clip
    if lane.operation_kind == "streaming" and lane.partial:
        return "type"
    return "walk"


@lru_cache(maxsize=192)
def _picture(width: int, frame: int) -> Text:
    w, h, data = load_raster(ASSET)
    if (w, h) != (WIDTH, HEIGHT * sum(CLIPS.values())):
        raise ValueError("Unexpected cat atlas")
    # Crop the furnishings on either side, keeping the cat at native resolution.
    start = frame * w * HEIGHT * 3 + (w // 2 - width) * 3
    pixels = b"".join(data[i : i + width * 6] for i in range(start, start + HEIGHT * w * 3, w * 3))
    return Text("\n").join(quadrant_lines(width, HEIGHT // 2, pixels))


def room(
    width: int, clip: str, tick: int = 0, caption: str = "", colour: str = "#9aa3ad"
) -> Text | None:
    """Preserve long notices verbatim by yielding to the regular caption widget."""
    width = min(width, WIDTH // 2)
    if width < 20 or "\n" in caption or cell_len(caption) > width // 2 - 1:
        return None
    offset = 0
    for name, length in CLIPS.items():
        if name == clip:
            break
        offset += length
    try:
        picture = _picture(width, offset + tick % CLIPS[clip])
    except (OSError, ValueError):
        return None
    if not caption:
        return picture.copy()
    # On the floor under the lamp, outside the sleeping kitten's silhouette.
    last = (width + 1) * (HEIGHT // 2 - 1)
    label = Text(caption, style=colour + " on #141123")
    return picture[:last] + label + picture[last + cell_len(caption) :]
