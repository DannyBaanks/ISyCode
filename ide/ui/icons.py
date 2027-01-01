"""Official Tabler outline assets, vendored with MIT license and provenance."""
import json
import re
from pathlib import Path
from functools import lru_cache
from urllib.parse import urlsplit
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

NAMES = {"chat": "message-circle", "code": "code", "folder": "folder",
         "changes": "git-branch", "tools": "tool", "tests": "flask",
         "evidence": "file-text", "system": "database", "github": "brand-github",
         "settings": "settings", "terminal": "terminal-2", "provider": "cpu",
         "menu": "menu-2", "search": "search", "plus": "plus",
         "mcp": "plug-connected", "send": "arrow-up", "attach": "paperclip",
         "stop": "player-stop", "close": "x", "chevron": "chevron-down",
         "advanced": "adjustments-horizontal", "more": "dots",
         "pull": "git-pull-request", "pull-closed": "git-pull-request-closed", "pull-draft": "git-pull-request-draft",
         "merge": "git-merge", "branch": "git-branch", "commit": "git-commit", "compare": "git-compare",
         "ok": "circle-check", "err": "circle-x", "run": "loader-2", "none": "circle-minus", "dot": "circle-dot",
         "star": "star", "fork": "git-fork", "laptop": "device-laptop", "clone": "cloud-download",
         "push": "upload", "pull-down": "download", "refresh": "refresh", "external": "external-link",
         "bell": "bell", "home": "home", "tag": "tag", "book": "book", "eye": "eye", "alert": "alert-triangle",
         "play": "player-play", "back": "chevron-left", "check": "check", "lock": "lock", "copy": "copy",
         "sparkles": "sparkles", "find-folder": "folder-search", "comment": "message", "user": "user"}

@lru_cache(maxsize=512)
def icon(name, color="#a9abb2", size=24):  # theme.TEXT_DIM
    path = Path(__file__).parent / "assets" / "own" / (name + ".svg")     # drawn for this IDE: globe, phone
    if name in NAMES or not path.is_file():
        path = Path(__file__).parent / "assets" / "tabler" / (NAMES.get(name, "folder") + ".svg")
    source = path.read_bytes().replace(b"currentColor", color.encode("ascii"))
    pixmap = QPixmap(size * 2, size * 2)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    QSvgRenderer(source).render(painter)
    painter.end()
    pixmap.setDevicePixelRatio(2)
    return QIcon(pixmap)


@lru_cache(maxsize=128)
def _file_icon(key, size):
    path = Path(__file__).parent / "assets" / "vscode-icons" / (key + ".svg")
    pixmap = QPixmap(size * 2, size * 2)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    QSvgRenderer(path.read_bytes()).render(painter)
    painter.end()
    pixmap.setDevicePixelRatio(2)
    return QIcon(pixmap)


def file_icon(path, is_dir=False, size=22):
    from core.file_icons import file_identity
    return _file_icon(file_identity(str(path), is_dir)[0], size)


# Lobe Icons SVG subset: exact upstream bytes and MIT license in assets/providers.
# Nothing here lists brands: a mark exists when its file does, and brands.json says
# which families and hosts belong to it. Adding a company means adding data.
_MARKS = Path(__file__).parent / "assets" / "providers"
PROVIDER_ASSETS = {path.stem.removesuffix("-color"): path.stem for path in sorted(_MARKS.glob("*.svg"))}
_BRANDS = json.loads((_MARKS / "brands.json").read_text(encoding="utf-8"))
PROVIDER_ALIASES = _BRANDS["families"]
PROVIDER_HOSTS = _BRANDS["hosts"]
SUBSCRIPTION_BRANDS = {"codex-subscription": "openai",
                       "claude-subscription": "claude", "grok-subscription": "grok"}


def _host_brand(host):
    """The mark of a host or of the domain it belongs to."""
    parts = host.split(".")
    for start in range(len(parts) - 1):
        brand = PROVIDER_HOSTS.get(".".join(parts[start:]))
        if brand:
            return brand
    return ""


def provider_brand(name="", config=None):
    """Presentation identity, never a statement of authentication or availability.

    Known endpoint hosts take precedence over editable profile names. An unknown
    compatible endpoint stays generic even if it serves GPT/Claude models.
    """
    if config is None:
        return PROVIDER_ALIASES.get(name, name) if isinstance(name, str) else ""
    kind = config.get("provider", "")
    if kind in SUBSCRIPTION_BRANDS:
        return SUBSCRIPTION_BRANDS[kind]
    endpoint = config.get("endpoint", "")
    try:
        host = (urlsplit(endpoint).hostname or "").lower()
    except (ValueError, TypeError):
        return ""
    if _host_brand(host):
        return _host_brand(host)
    if kind == "ollama":
        return "ollama"
    # LM Studio is a local OpenAI-compatible transport with no unique host.
    if host in {"localhost", "127.0.0.1", "::1"} and isinstance(name, str):
        alias = name.lower().replace("-", "").replace("_", "")
        if alias == "lmstudio":
            return "lmstudio"
    if not endpoint:
        return PROVIDER_ALIASES.get(kind, kind) if kind != "openai-compatible" else ""
    return ""


@lru_cache(maxsize=96)
def _provider_icon(brand, size):
    path = Path(__file__).parent / "assets" / "providers" / (PROVIDER_ASSETS[brand] + ".svg")
    # Keep colored variants unchanged; currentColor variants need a dark-theme tint.
    source = path.read_bytes().replace(b"currentColor", b"#eef5fc")
    renderer = QSvgRenderer(source)
    if not renderer.isValid():
        return icon("provider", size=size)
    pixmap = QPixmap(size * 2, size * 2)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    renderer.render(painter)
    painter.end()
    pixmap.setDevicePixelRatio(2)
    return QIcon(pixmap)


@lru_cache(maxsize=256)
def _monogram(name, size):
    """A tile with the first letter: a maker without a mark still gets its own look."""
    letter = next((char for char in name if char.isalnum()), "?").upper()
    hue = sum(ord(char) * (index + 1) for index, char in enumerate(name)) * 47 % 360
    pixmap = QPixmap(size * 2, size * 2)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor.fromHsv(hue, 110, 105))
    painter.drawRoundedRect(pixmap.rect(), size * 0.5, size * 0.5)
    font = QFont()
    font.setPixelSize(int(size * 1.2))
    font.setWeight(QFont.Weight.DemiBold)
    painter.setFont(font)
    painter.setPen(QColor.fromHsv(hue, 45, 245))
    painter.drawText(pixmap.rect(), Qt.AlignmentFlag.AlignCenter, letter)
    painter.end()
    pixmap.setDevicePixelRatio(2)
    return QIcon(pixmap)


def _mark(brand, name, size):
    if brand in PROVIDER_ASSETS:
        return _provider_icon(brand, size)
    return _monogram(name.casefold(), size) if name else icon("provider", size=size)


def provider_icon(name="", config=None, size=22):
    return _mark(provider_brand(name, config), name if isinstance(name, str) else "", size)


def _family(words):
    """The first word that names a mark: ``qwen4`` and ``gpt`` do, ``instruct`` does not."""
    for word in words:
        for key in (word, word.rstrip("0123456789")):
            brand = PROVIDER_ALIASES.get(key) or (key if key in PROVIDER_ASSETS else "")
            # One letter means something only with its version (o3), never alone.
            if brand and (len(key) > 1 or key != word):
                return brand
    return ""


def model_brand(model=""):
    """The maker of a model, read from its id. Presentation only: a routed model keeps its maker."""
    if not isinstance(model, str):
        return ""
    vendor, _, name = model.casefold().rpartition("/")
    vendor = vendor.rsplit("/", 1)[-1]
    # A vendor prefix (openai/gpt-..., z-ai/glm-...) names the maker directly.
    return (_family([vendor.replace("-", "").replace(".", ""), *re.split(r"[^a-z0-9]+", vendor)])
            or _family(re.split(r"[^a-z0-9]+", name)))


def model_icon(model="", size=16):
    name = model.casefold().rsplit("/", 1)[-1] if isinstance(model, str) else ""
    return _mark(model_brand(model), name, size)
