"""The one way the IDE runs a shell command: through bash2, never plain bash.

The wrapper is ours and the command inside is the agent's, so whoever approves
must read the inside. ``unwrap`` only opens a wrapper built here, letter by
letter: a command that merely imitates it is shown whole.
"""
from __future__ import annotations

import os
import shlex
import shutil
import sys
from pathlib import Path

_PREFIX = (
    'bash2_bin="${ISYCODE_BASH2:-}"; '
    '[ -x "$bash2_bin" ] || bash2_bin="$HOME/Development/ISyCo/tools/isywatch/bash2"; '
    '[ -x "$bash2_bin" ] || bash2_bin="$(command -v bash2 || true)"; '
    '[ -x "$bash2_bin" ] || { echo "BASH2_UNAVAILABLE: no se encontró bash2; no uses bash directo" >&2; exit 127; }; '
    'exec "$bash2_bin" --stream '
)

MISSING = ("BASH2_UNAVAILABLE: esta computadora no tiene bash2 y la IDE no usa bash directo. "
           "Instálalo o indica dónde está con la variable ISYCODE_BASH2.")


def wrap(command: str) -> str:
    return _PREFIX + shlex.quote(command)


def unwrap(command: str) -> str | None:
    """The command inside our wrapper, or None when the text is not exactly one."""
    if not isinstance(command, str) or not command.startswith(_PREFIX):
        return None
    try:
        parts = shlex.split(command[len(_PREFIX):])
    except ValueError:
        return None
    return parts[0] if len(parts) == 1 and wrap(parts[0]) == command else None


def find() -> str:
    """The bash2 the wrapper will use, in its order. A copy inside the open project is never
    used: the agent can write there."""
    for path in (os.environ.get("ISYCODE_BASH2", ""),
                 str(Path.home() / "Development/ISyCo/tools/isywatch/bash2"), shutil.which("bash2") or ""):
        if path and os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return ""


def agent_env(base=None):
    """Environment for agent/composer/terminal shells.

    The launcher execs the IDE venv python directly, so PATH and VIRTUAL_ENV
    never mention it and a bare ``python3`` in the agent shell fell back to
    the system python (no PySide6, Qt tests skipped). Point shells at the
    interpreter that is actually running the IDE; nothing is installed and
    no permission changes: same user, same approval cards.
    """
    env = dict(os.environ if base is None else base)
    bindir = str(Path(sys.executable).parent)
    parts = [part for part in env.get("PATH", "").split(os.pathsep) if part and part != bindir]
    env["PATH"] = os.pathsep.join([bindir, *parts])
    env["ISYCODE_IDE_PYTHON"] = sys.executable
    if sys.prefix != sys.base_prefix:
        env["VIRTUAL_ENV"] = sys.prefix
    env.pop("PYTHONHOME", None)
    return env
