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

import json
import shlex
from dataclasses import dataclass, field
from pathlib import PurePath
from typing import Callable, Literal, Sequence

Outcome = Literal["running", "matches", "no_matches", "files", "counts", "ok",
                  "denied", "error", "timed_out", "cancelled", "unknown"]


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
    argv: tuple[str, ...]          # the tool's own argv (wrapper removed); () for a tool call
    wrapper: str | None = None     # e.g. "rtk proxy"
    tool_name: str | None = None   # the provider function name, for a tool call
    subject: str = ""              # what the title names, e.g. "isymcp-hub › rea"


@dataclass(frozen=True)
class ResultLine:
    number: int | None
    text: str                               # sanitized, bounded
    spans: tuple[tuple[int, int], ...] = ()  # match ranges in ``text``
    context: bool = False
    bullet: str | None = None                # a list row (no line number), e.g. "@fail#31cb"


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
    parse: Callable[[Identification, str, int | None, bool], Presentation | None] | None = None
    # Native tool calls (phase B0): exact provider function names, or name
    # prefixes owned by one integration (``mcp__``). ``match_call`` validates the
    # arguments and names the subject; ``parse_call`` reads the JSON result.
    tool_names: frozenset[str] = frozenset()
    tool_prefixes: tuple[str, ...] = ()
    match_call: Callable[[str, dict], str | None] | None = None
    parse_call: Callable[[Identification, str], Presentation | None] | None = None
    # Optional argv check after the name matched (e.g. RTK's own subcommands).
    accepts_argv: Callable[[tuple[str, ...]], bool] | None = None


_REGISTRY: dict[str, ToolSpec] = {}
_BY_EXECUTABLE: dict[str, ToolSpec] = {}
_BY_TOOL_NAME: dict[str, ToolSpec] = {}
_BY_TOOL_PREFIX: dict[str, ToolSpec] = {}


def register(spec: ToolSpec) -> None:
    """Add one tool. Executable and tool names must be unambiguous (never ``zgrep``)."""
    for name in spec.executables:
        if name in _BY_EXECUTABLE and _BY_EXECUTABLE[name] is not spec:
            raise ValueError(f"executable {name!r} already registered")
    for name in spec.tool_names:
        if name in _BY_TOOL_NAME and _BY_TOOL_NAME[name] is not spec:
            raise ValueError(f"tool name {name!r} already registered")
    for prefix in spec.tool_prefixes:
        if not prefix or any(prefix.startswith(other) or other.startswith(prefix)
                             for other, owner in _BY_TOOL_PREFIX.items() if owner is not spec):
            raise ValueError(f"tool prefix {prefix!r} overlaps another registration")
    _REGISTRY[spec.identity.key] = spec
    for name in spec.executables:
        _BY_EXECUTABLE[name] = spec
    for name in spec.tool_names:
        _BY_TOOL_NAME[name] = spec
    for prefix in spec.tool_prefixes:
        _BY_TOOL_PREFIX[prefix] = spec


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
    if head == "rtk" and len(argv) >= 2 and argv[1] == "proxy":
        if len(argv) < 3:
            return None
        argv, wrapper = argv[2:], "rtk proxy"
        head = _exe_name(argv[0])
    spec = _BY_EXECUTABLE.get(head)
    if spec is None or (spec.accepts_argv is not None and not spec.accepts_argv(argv)):
        return None
    return Identification(spec.identity, argv, wrapper)


def present(identification: Identification, output: str, exit_code: int | None, *,
            truncated: bool = False) -> Presentation | None:
    """Parse with the tool's parser; None means: use the generic renderer."""
    spec = _REGISTRY.get(identification.identity.key)
    if spec is None or spec.parse is None or identification.tool_name is not None:
        return None
    try:
        return spec.parse(identification, output, exit_code, truncated)
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, RecursionError):
        return None


MAX_CALL_NAME = 200


def identify_call(name, arguments) -> Identification | None:
    """The ISyCo integration a provider tool call targets, or None when not certain.

    Only exact registered names (or a registered prefix that the spec's own
    ``match_call`` accepts) count; arguments that do not validate fall back to
    the generic tool card. Display only: the call itself is dispatched,
    authorized and answered exactly as before.
    """
    if not isinstance(name, str) or not name or len(name) > MAX_CALL_NAME:
        return None
    if not isinstance(arguments, dict):
        return None
    spec = _BY_TOOL_NAME.get(name)
    if spec is None:
        spec = next((owner for prefix, owner in _BY_TOOL_PREFIX.items()
                     if name.startswith(prefix) and len(name) > len(prefix)), None)
    if spec is None or spec.parse_call is None:
        return None
    subject = name
    if spec.match_call is not None:
        try:
            subject = spec.match_call(name, arguments)
        except (ValueError, TypeError, KeyError, AttributeError):
            return None
        if not subject:
            return None
    return Identification(spec.identity, (), None, name, subject)


def present_call(identification: Identification, result: str) -> Presentation | None:
    """Parse the JSON a tool call returned; None means: keep the generic card."""
    spec = _REGISTRY.get(identification.identity.key)
    if (spec is None or spec.parse_call is None or identification.tool_name is None
            or not isinstance(result, str)):
        return None
    try:
        return spec.parse_call(identification, result)
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, RecursionError):
        return None


@dataclass(frozen=True)
class RestoredCall:
    """A saved tool note that can be repainted with its Sello card (display only)."""

    identification: Identification
    title: str                       # what the card's title names
    raw: str                         # the text the raw view shows
    presentation: Presentation | None


MAX_RESTORED_RESULT = 262144


def restore_note(note, *, command_tool: str = "workspace_run") -> RestoredCall | None:
    """Rebuild the Sello identity of a saved ``tool_history`` note, or None.

    The identity comes only from what the note recorded about the call that
    really ran: the provider function name and its arguments (for the command
    tool, the approved argv). Nothing is inferred from the output, and an
    unknown, malformed or ambiguous note keeps the generic history. The
    resolved program is not stored, so a command is identified by its argv
    alone; ``identify`` still refuses shells, interpreters and wrappers.
    Nothing here runs again or grants anything: the card is a picture of the
    stored result.
    """
    if not isinstance(note, dict):
        return None
    name, arguments, result = note.get("name"), note.get("arguments"), note.get("result")
    if not isinstance(name, str) or not isinstance(arguments, str) or not isinstance(result, str):
        return None
    if len(result) > MAX_RESTORED_RESULT:
        return None
    try:
        args = json.loads(arguments or "{}")
    except (ValueError, RecursionError):
        return None
    if not isinstance(args, dict):
        return None
    if name == command_tool:
        argv = args.get("argv")
        if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
            return None
        identification = identify(tuple(argv), None)
        if identification is None:
            return None
        try:
            material = json.loads(result)
        except (ValueError, RecursionError):
            return None
        if not isinstance(material, dict) or not isinstance(material.get("output"), str):
            return None
        code = material.get("exit_code")
        output = material["output"]
        presentation = None
        if not material.get("timed_out"):
            presentation = present(identification, output, code if type(code) is int else None,
                                   truncated=bool(material.get("output_truncated")))
        return RestoredCall(identification, shlex.join(argv), output, presentation)
    identification = identify_call(name, args)
    if identification is None:
        return None
    return RestoredCall(identification, identification.subject or name, result,
                        present_call(identification, result))


# Registration of the built-in tools: phase A ZiGrep; B ISyMem + RTK; C MCP;
# D ISHYP + Bridge; E evo, swarm-ext, claude-dash.
from isycode.tool_presentation import ziggrep as _ziggrep  # noqa: E402
from isycode.tool_presentation import isymem as _isymem  # noqa: E402
from isycode.tool_presentation import rtk as _rtk  # noqa: E402
from isycode.tool_presentation import mcp as _mcp  # noqa: E402
from isycode.tool_presentation import ishyp as _ishyp  # noqa: E402
from isycode.tool_presentation import bridge as _bridge  # noqa: E402
from isycode.tool_presentation import runners as _runners  # noqa: E402

for _spec in (_ziggrep.SPEC, _isymem.SPEC, _rtk.SPEC, _mcp.SPEC, _ishyp.SPEC,
              _bridge.SPEC, *_runners.SPECS):
    register(_spec)

__all__ = [
    "Identification", "Outcome", "Presentation", "ResultGroup", "ResultLine",
    "ToolIdentity", "ToolSpec", "identify", "identify_call", "present", "present_call",
    "register", "registered",
]
