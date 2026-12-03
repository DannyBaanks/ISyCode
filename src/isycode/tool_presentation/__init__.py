"""ISyCo tool presentation: identity, typed result model and a common renderer.

Display only. Nothing here runs, rewrites or authorizes a command: the
execution owner has already decided and run the exact argv the person
approved. This package reads that argv (trusted metadata) and the output the
owner returned, and turns them into a compact, recognisable card body.

Layers stay separate:

* ``identify``  — which ISyCo tool ran, from the resolved program and argv.
* ``parse``     — tool-specific, bounded parsing into the typed model.
* ``render``    — one renderer for every tool (``render.py``), Rich ``Text``
                  built with ``append`` only, so output is never read as markup.

When identification is uncertain, the parser does not recognise the schema,
or any line does not fit, the result is ``None`` and the caller keeps its
existing generic rendering of the untouched output.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import PurePath
from typing import Callable, Literal, Sequence

Outcome = Literal["running", "matches", "no_matches", "files", "counts",
                  "error", "timed_out", "cancelled", "unknown"]


@dataclass(frozen=True)
class ToolIdentity:
    """Stable, display-only identity of one ISyCo tool."""
    key: str            # registry key, e.g. "ziggrep"
    glyph: str          # one cell Unicode glyph
    ascii_tag: str      # ASCII fallback, e.g. "[zg]"
    name: str           # human name shown next to the glyph
    accent: str         # an existing theme token (hex), never a new palette

    def mark(self, *, ascii_only: bool) -> str:
        return self.ascii_tag if ascii_only else self.glyph


@dataclass(frozen=True)
class Identification:
    identity: ToolIdentity
    argv: tuple[str, ...]          # the tool's own argv (wrapper removed)
    wrapper: str | None = None     # e.g. "rtk proxy"


@dataclass(frozen=True)
class ResultLine:
    number: int | None
    text: str                               # sanitized, bounded
    spans: tuple[tuple[int, int], ...] = ()  # match ranges in ``text``
    context: bool = False


@dataclass(frozen=True)
class ResultGroup:
    path: str                                # sanitized, bounded
    lines: tuple[ResultLine, ...] = ()
    count: int = 0                           # matches (or -c count) in this file
    hidden_lines: int = 0                    # lines parsed but not kept (bounds)


@dataclass(frozen=True)
class Presentation:
    """Everything the renderer needs; no raw output, no authority."""
    identification: Identification
    outcome: Outcome
    summary: str                             # e.g. "12 matches · 3 files"
    groups: tuple[ResultGroup, ...] = ()
    hidden_groups: int = 0
    diagnostics: tuple[str, ...] = ()        # tool warnings / error text
    output_truncated: bool = False           # the execution owner's own limit
    exit_code: int | None = None
    notes: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class ToolSpec:
    identity: ToolIdentity
    executables: frozenset[str]
    parse: Callable[[Identification, str, int | None, bool], Presentation | None]


_REGISTRY: dict[str, ToolSpec] = {}
_BY_EXECUTABLE: dict[str, ToolSpec] = {}


def register(spec: ToolSpec) -> None:
    """Add one tool. Executable names must be unambiguous (never ``zgrep``)."""
    for name in spec.executables:
        if name in _BY_EXECUTABLE and _BY_EXECUTABLE[name] is not spec:
            raise ValueError(f"executable {name!r} already registered")
    _REGISTRY[spec.identity.key] = spec
    for name in spec.executables:
        _BY_EXECUTABLE[name] = spec


def registered() -> tuple[ToolIdentity, ...]:
    return tuple(spec.identity for spec in _REGISTRY.values())


def _exe_name(value: str) -> str:
    name = PurePath(value.replace("\\", "/")).name
    lowered = name.lower()
    return name[:-4] if lowered.endswith(".exe") else name


def identify(argv: Sequence[str], program: str | None) -> Identification | None:
    """The ISyCo tool that ran, or None when that is not certain.

    ``program`` is the execution owner's resolved executable. Its name must
    agree with ``argv[0]``; a shell (``bash -c ...``), an interpreter, or a
    program merely *named* in arguments is never identified. The only wrapper
    recognised is ``rtk proxy <tool> ...``, which runs ``<tool>`` unchanged.
    """
    argv = tuple(argv)
    if not argv or not all(isinstance(item, str) for item in argv):
        return None
    head = _exe_name(argv[0])
    if program is not None and _exe_name(program) != head:
        return None
    wrapper = None
    if head == "rtk":
        if len(argv) < 3 or argv[1] != "proxy":
            return None
        argv, wrapper = argv[2:], "rtk proxy"
        head = _exe_name(argv[0])
    spec = _BY_EXECUTABLE.get(head)
    if spec is None:
        return None
    return Identification(spec.identity, argv, wrapper)


def present(identification: Identification, output: str, exit_code: int | None, *,
            truncated: bool = False) -> Presentation | None:
    """Parse with the tool's parser; None means: use the generic renderer."""
    spec = _REGISTRY.get(identification.identity.key)
    if spec is None:
        return None
    try:
        return spec.parse(identification, output, exit_code, truncated)
    except (ValueError, TypeError, KeyError, IndexError, RecursionError):
        return None


# Registration of the built-in tools (phase A: ZiGrep).
from isycode.tool_presentation import ziggrep as _ziggrep  # noqa: E402

register(_ziggrep.SPEC)

__all__ = [
    "Identification", "Outcome", "Presentation", "ResultGroup", "ResultLine",
    "ToolIdentity", "ToolSpec", "identify", "present", "register", "registered",
]
