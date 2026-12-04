"""ISyMem (``isymem``) → typed presentation. Display only.

Two channels, one parser:

* argv: ``isymem <project> [--open|--fails|--todo|…]``, ``isymem projects``,
  ``isymem recall "<q>"``, ``isymem show <slug>``, ``isymem add/close …``;
* the ``isymem`` tool call (headless/GUS), whose JSON result carries the same
  CLI text in ``output``.

Recognised shapes (from real output, see ``tests/fixtures/sello/isymem/``):
the project card (``PROYECTO``), the project list (``PROYECTOS``), recall
(``RECALL '…'``) and anchor lines (``[project]`` + ``@kind#id date: text``).
Anything else is shown as bounded plain lines under the ISyMem identity; the
card never shows more than the output already holds.
"""
from __future__ import annotations

import re

from isycode.localization import tr
from isycode.tool_presentation._common import (
    exit_summary, group, json_object, line, plain_presentation, row)
from isycode.tool_presentation.sanitize import bounded_lines
from isycode.tui_theme import GREEN

_ANCHOR = re.compile(r"\s*@(fail|todo|rule|state|idea|done|fixed)#([0-9a-f]{3,12})\s+(.*)\Z")
_HUB = re.compile(r"\[([A-Za-z0-9_.-]{1,64})\]\Z")
_MEMORY = re.compile(r"\s{2,}([a-z0-9][a-z0-9_.-]{0,120})\s+\[([^\]]{1,60})\]\s*(.*)\Z")
_RECALL = re.compile(r"\s*(\d+(?:\.\d+)?)\s+([a-z0-9][a-z0-9_.-]{0,120})\s+\[([^\]]{1,80})\]\s*(.*)\Z")
_PROJECT_ROW = re.compile(r"\s{2}([A-Za-z0-9_.-]{1,64})\s+(\d+) mem\s+todo (\d+)\s+fail (\d+)\s*(.*)\Z")
_OPEN = re.compile(r"\s*abiertos:\s*(\d+) todo\s*·\s*(\d+) fail")
_KINDS = ("fail", "todo", "rule", "state", "idea", "done", "fixed")


def _card(identification, lines, exit_code, truncated):
    from isycode.tool_presentation import Presentation
    head = lines[0][len("PROYECTO "):]
    name, _, description = head.partition(" — ")
    todo = fail = None
    memories = []
    for item in lines[1:]:
        found = _OPEN.match(item)
        if found:
            todo, fail = int(found.group(1)), int(found.group(2))
            continue
        found = _MEMORY.match(item)
        if found:
            slug, meta, desc = found.groups()
            memories.append(row(slug + "  " + desc, "[" + meta + "]"))
    parts = [line(name, 64)]
    if todo is not None:
        parts.append(tr("{count} open todo", count=todo))
        parts.append(tr("{count} open fail", count=fail))
    parts.append(tr("{count} memories", count=len(memories)))
    groups = (group(description or name, memories),) if memories else ()
    return Presentation(identification, "ok", " · ".join(parts), groups,
                        output_truncated=truncated, exit_code=exit_code)


def _anchors(identification, lines, exit_code, truncated):
    from isycode.tool_presentation import Presentation
    groups, current, rows, counts = [], None, [], {}
    for item in lines:
        if not item.strip():
            continue
        hub = _HUB.match(item.strip())
        if hub:
            if current is not None:
                groups.append(group("[" + current + "]", rows))
            current, rows = hub.group(1), []
            continue
        found = _ANCHOR.match(item)
        if not found or current is None:
            return None            # one line that does not fit: generic card
        kind, ident, text = found.groups()
        counts[kind] = counts.get(kind, 0) + 1
        rows.append(row(text, "@" + kind + "#" + ident))
    if current is not None:
        groups.append(group("[" + current + "]", rows))
    if not counts:
        return None
    summary = " · ".join(f"{counts[kind]} {kind}" for kind in _KINDS if kind in counts)
    return Presentation(identification, "ok", summary, tuple(groups),
                        output_truncated=truncated, exit_code=exit_code)


def _recall(identification, lines, exit_code, truncated):
    from isycode.tool_presentation import Presentation
    query = line(lines[0][len("RECALL "):].split(" — ")[0], 80)
    rows = []
    for item in lines[1:]:
        found = _RECALL.match(item)
        if found:
            score, slug, meta, desc = found.groups()
            rows.append(row(slug + "  [" + meta + "]  " + desc, score))
    summary = tr("{count} memories for {query}", count=len(rows), query=query)
    return Presentation(identification, "ok" if rows else "no_matches", summary,
                        (group("", rows),) if rows else (),
                        output_truncated=truncated, exit_code=exit_code)


def _projects(identification, lines, exit_code, truncated):
    from isycode.tool_presentation import Presentation
    rows = []
    for item in lines[1:]:
        found = _PROJECT_ROW.match(item)
        if found:
            name, mem, todo, fail, desc = found.groups()
            rows.append(row(f"{mem} mem · todo {todo} · fail {fail}  {desc}", name))
    summary = tr("{count} projects", count=len(rows))
    return Presentation(identification, "ok", summary, (group("", rows),) if rows else (),
                        output_truncated=truncated, exit_code=exit_code)


def _subject(argv) -> str:
    words = [item for item in argv[1:] if not item.startswith("-")]
    return words[0] if words else ""


def parse(identification, output: str, exit_code: int | None, truncated: bool):
    lines, cut = bounded_lines(output or "")
    truncated = truncated or cut
    subject = _subject(identification.argv) if identification.argv else identification.subject
    if exit_code not in (0, None):
        presentation = plain_presentation(
            identification, output, exit_code, truncated,
            "isymem " + line(subject, 40) + " · " + exit_summary(exit_code), last=True)
        return presentation
    first = next((item for item in lines if item.strip()), "")
    shaped = None
    if first.startswith("PROYECTO "):
        shaped = _card(identification, lines[lines.index(first):], exit_code, truncated)
    elif first.startswith("PROYECTOS"):
        shaped = _projects(identification, lines[lines.index(first):], exit_code, truncated)
    elif first.startswith("RECALL "):
        shaped = _recall(identification, lines[lines.index(first):], exit_code, truncated)
    elif _HUB.match(first.strip()):
        shaped = _anchors(identification, lines, exit_code, truncated)
    if shaped is not None:
        return shaped
    summary = ("isymem " + line(subject, 40)).strip() + " · " + line(first, 120)
    return plain_presentation(identification, output, exit_code, truncated, summary)


_CALL_ACTIONS = frozenset({"projects", "list", "card", "recall", "search", "show",
                           "history", "doctor", "add", "close", "save"})


def match_call(name: str, arguments: dict) -> str | None:
    action = arguments.get("action")
    if not isinstance(action, str) or action not in _CALL_ACTIONS:
        return None
    target = arguments.get("target")
    return action + (" " + line(target, 60) if isinstance(target, str) and target else "")


def parse_call(identification, result: str):
    from isycode.tool_presentation import Presentation
    data = json_object(result)
    if data is None:
        return None
    if isinstance(data.get("error"), str):
        return Presentation(identification, "error", line(data["error"], 200),
                            diagnostics=(line(data["error"]),))
    output, code = data.get("output"), data.get("exit_code")
    if not isinstance(output, str) or not (code is None or isinstance(code, int)):
        return None
    return parse(identification, output, code, False)


def _spec():
    from isycode.tool_presentation import ToolIdentity, ToolSpec
    identity = ToolIdentity("isymem", "◈", "[mem]", "ISyMem", GREEN)
    return ToolSpec(identity, frozenset({"isymem"}), parse,
                    tool_names=frozenset({"isymem"}), match_call=match_call,
                    parse_call=parse_call)


SPEC = _spec()
