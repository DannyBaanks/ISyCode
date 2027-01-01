"""POSIX clipboard tools selected from protected system locations only."""
import os
from pathlib import Path
import stat
import subprocess
import sys

TOOL_TIMEOUT_S = 3

_COPY_HELPERS = frozenset({"pbcopy", "wl-copy", "xclip", "xsel"})
_READ_HELPERS = frozenset({"wl-paste", "xclip"})
_TRUSTED_TOOL_DIRS = (
    Path("/usr/bin"),
    Path("/bin"),
    Path("/usr/local/bin"),
    Path("/run/current-system/sw/bin"),
)
_CLIPBOARD_ENV_KEYS = (
    "DISPLAY",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "WAYLAND_DISPLAY",
    "XAUTHORITY",
    "XDG_RUNTIME_DIR",
)


def _path_chain(path: Path):
    current = Path(path.anchor)
    yield current
    for part in path.parts[1:]:
        current /= part
        yield current


def _protected_chain(path: Path) -> bool:
    """Require root ownership and deny group/other writes on every real entry."""
    try:
        for entry in _path_chain(path):
            info = entry.lstat()
            if info.st_uid != 0:
                return False
            if stat.S_ISLNK(info.st_mode):
                continue
            if info.st_mode & 0o022:
                return False
            if entry != path and not stat.S_ISDIR(info.st_mode):
                return False
        return True
    except OSError:
        return False


def _protected_executable(candidate: Path) -> str | None:
    """Return one stable executable path that this host user cannot replace."""
    if not candidate.is_absolute():
        return None
    try:
        resolved = candidate.resolve(strict=True)
        info = resolved.stat()
    except (OSError, RuntimeError):
        return None
    if (not _protected_chain(candidate) or not _protected_chain(resolved)
            or info.st_uid != 0 or info.st_mode & 0o022
            or not stat.S_ISREG(info.st_mode) or not info.st_mode & 0o111):
        return None
    return str(resolved)


def _trusted_executable(name: str) -> str | None:
    if name not in _COPY_HELPERS | _READ_HELPERS:
        return None
    for directory in _TRUSTED_TOOL_DIRS:
        if executable := _protected_executable(directory / name):
            return executable
    return None


def clipboard_helper_is_trusted(helper: object, *, write: bool) -> bool:
    """Revalidate the helper identity carried by the authorized request."""
    if helper == ("terminal" if write else "unavailable"):
        return True
    if write and helper == "unavailable":
        return True
    if not isinstance(helper, str) or len(helper) > 4096:
        return False
    path = Path(helper)
    allowed = _COPY_HELPERS if write else _READ_HELPERS
    protected = _protected_executable(path) if path.name in allowed else None
    return protected == helper


def clipboard_subprocess_options() -> dict[str, object]:
    """Drop ambient credentials and process state before invoking a helper."""
    environment = {
        key: value
        for key in _CLIPBOARD_ENV_KEYS
        if (value := os.environ.get(key)) and "\0" not in value
    }
    return {
        "close_fds": True,
        "cwd": "/",
        "env": environment,
        "start_new_session": True,
    }


def system_clipboard_command() -> list[str] | None:
    """The first protected system clipboard writer for this session, or None."""
    candidates: list[list[str]] = []
    if sys.platform == "darwin":
        candidates.append(["pbcopy"])
    else:
        if os.environ.get("WAYLAND_DISPLAY"):
            candidates.append(["wl-copy"])
        if os.environ.get("DISPLAY"):
            candidates += [["xclip", "-selection", "clipboard"],
                           ["xsel", "--clipboard", "--input"]]
    for command in candidates:
        if found := _trusted_executable(command[0]):
            return [found, *command[1:]]
    return None


def system_clipboard_reader() -> str | None:
    """Return the protected helper used for a bounded clipboard read."""
    if os.environ.get("WAYLAND_DISPLAY") and (tool := _trusted_executable("wl-paste")):
        return tool
    if os.environ.get("DISPLAY") and (tool := _trusted_executable("xclip")):
        return tool
    return None


def _bounded_clipboard_read(command: list[str], limit: int) -> bytes:
    import threading
    if not command or not clipboard_helper_is_trusted(command[0], write=False):
        raise OSError("clipboard helper identity is not trusted")
    with subprocess.Popen(
            command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, **clipboard_subprocess_options()) as process:
        timer = threading.Timer(TOOL_TIMEOUT_S, process.kill)
        timer.start()
        try:
            data = process.stdout.read(limit + 1)
            if len(data) > limit:
                process.kill()
                raise ValueError("clipboard exceeds limit")
            if process.wait(timeout=TOOL_TIMEOUT_S) != 0:
                raise ValueError("clipboard read failed")
            return data
        finally:
            timer.cancel()
            if process.poll() is None:
                process.kill()


def read_system_clipboard(helper: str | None = None) -> tuple[str, bytes]:
    tool = helper or system_clipboard_reader()
    if not clipboard_helper_is_trusted(tool, write=False) or tool == "unavailable":
        raise ValueError("no trusted Linux clipboard reader")
    if os.environ.get("WAYLAND_DISPLAY") and Path(tool).name == "wl-paste":
        types = _bounded_clipboard_read([tool, "--list-types"], 4096).decode("utf-8").splitlines()
        command = lambda mime: [tool, "--no-newline", "--type", mime]
    elif os.environ.get("DISPLAY") and Path(tool).name == "xclip":
        types = _bounded_clipboard_read(
            [tool, "-selection", "clipboard", "-o", "-t", "TARGETS"],
            4096,
        ).decode("utf-8").splitlines()
        command = lambda mime: [tool, "-selection", "clipboard", "-o", "-t", mime]
    else:
        raise ValueError("no trusted Linux clipboard reader")
    supported = (
        "image/png", "image/jpeg", "image/webp", "image/gif",
        "text/plain;charset=utf-8", "UTF8_STRING", "text/plain",
    )
    mime = next((item for item in supported if item in types), None)
    if mime is None:
        raise ValueError("unsupported clipboard type")
    data = _bounded_clipboard_read(command(mime), 8 * 1024 * 1024)
    if not data:
        raise ValueError("empty clipboard")
    return (mime if mime.startswith("image/") else "text/plain"), data


def encode_text(text):
    return text.encode("utf-8")
