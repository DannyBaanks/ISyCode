"""ISyCo runners by argv: ``evo``, ``swarm-ext``, ``claude-dash`` → presentation.

Same ``◇`` glyph family, told apart by name and ASCII tag. Display only.

* evo (``evidence/assets/root-intake/evo.exe`` is an ELF that kept ``.exe``;
  the name check already drops it). evo writes its child's stdout to its own
  stderr (AGENTS T18); the command owner merges both streams, so the
  ``─── EVO · <runtime> ───`` blocks, their ``└─ EXIT n · t`` lines and the
  final ``status=`` / ``law_result=`` keys are all in the one output. Success
  is the engine contract's: ``law_result=PASS`` or ``status`` OK/RUN.
* swarm-ext: its own ``[swarm-ext]`` status lines (worker, spec, session, log).
* claude-dash: ``sbx list`` rows (job id, state, age) and other subcommands as
  bounded lines.
"""
from __future__ import annotations

import re

from isycode.localization import tr
from isycode.tool_presentation._common import (
    exit_summary, group, line, plain_presentation, row)
from isycode.tool_presentation.sanitize import bounded_lines
from isycode.tui_theme import ACCENT

_EVO_BLOCK = re.compile(r"─── EVO · (.+?) ───\s*\Z")
_EVO_EXIT = re.compile(r"└─ EXIT (-?\d+) · (\S+)")
_KEY = re.compile(r"(status|law_result|action)=(\S*)\s*\Z")
_SWARM = re.compile(r"\[swarm-ext(?: review)?\]\s+(.*)\Z")
_SBX_ROW = re.compile(r"(\d{4}-\d{6}-\d{4})\s+(\S+)\s+(\S+)\s+(\S+)\s+(.*)\Z")


def parse_evo(identification, output: str, exit_code: int | None, truncated: bool):
    from isycode.tool_presentation import Presentation
    lines, cut = bounded_lines(output or "")
    runtimes, current, keys = [], None, {}
    for item in lines:
        block = _EVO_BLOCK.search(item)
        if block:
            current = block.group(1)
            continue
        done = _EVO_EXIT.search(item)
        if done and current is not None:
            code, took = done.groups()
            runtimes.append(row(f"EXIT {code} · {took}", current))
            current = None
            continue
        key = _KEY.match(item.strip())
        if key:
            keys[key.group(1)] = key.group(2)
    if not runtimes and not keys:
        return plain_presentation(identification, output, exit_code, truncated or cut,
                                  "evo · " + exit_summary(exit_code), last=True)
    passed = keys.get("law_result") == "PASS" or keys.get("status") in ("OK", "RUN")
    parts = []
    if "status" in keys:
        parts.append("status " + line(keys["status"], 20))
    if "law_result" in keys:
        parts.append("law " + line(keys["law_result"], 20))
    parts.append(tr("{count} runtimes", count=len(runtimes)))
    parts.append(exit_summary(exit_code))
    failed = exit_code not in (0, None) or not passed
    return Presentation(identification, "error" if failed else "ok", " · ".join(parts),
                        (group(tr("Runtimes"), runtimes),) if runtimes else (),
                        output_truncated=truncated or cut, exit_code=exit_code)


def parse_swarm(identification, output: str, exit_code: int | None, truncated: bool):
    argv = identification.argv
    sub = line(argv[1], 30) if len(argv) > 1 else ""
    lines, _cut = bounded_lines(output or "")
    status = [_SWARM.match(item.strip()).group(1) for item in lines if _SWARM.match(item.strip())]
    summary = ("swarm-ext " + sub).strip() + " · " + exit_summary(exit_code)
    if status:
        summary += " · " + line(status[0], 80)
    return plain_presentation(identification, output, exit_code, truncated, summary, last=True)


def parse_dash(identification, output: str, exit_code: int | None, truncated: bool):
    from isycode.tool_presentation import Presentation
    argv = identification.argv
    words = [item for item in argv[1:] if not item.startswith("-")]
    sub = line(" ".join(words[:2]), 40)
    lines, cut = bounded_lines(output or "")
    if words[:2] == ["sbx", "list"] and exit_code in (0, None):
        rows = []
        for item in lines:
            found = _SBX_ROW.match(item.strip())
            if found:
                job, state, age, _sid, command = found.groups()
                rows.append(row(f"{state} · {age} · {command}", job))
        if rows or not any(item.strip() for item in lines):
            running = sum(1 for item in rows if item.text.startswith("running"))
            summary = tr("{count} sandbox jobs", count=len(rows)) + " · " + tr("{count} running", count=running)
            return Presentation(identification, "ok", summary, (group("", rows),) if rows else (),
                                output_truncated=truncated or cut, exit_code=exit_code)
    summary = ("claude-dash " + sub).strip() + " · " + exit_summary(exit_code)
    return plain_presentation(identification, output, exit_code, truncated or cut, summary, last=True)


def _specs():
    from isycode.tool_presentation import ToolIdentity, ToolSpec
    return (
        ToolSpec(ToolIdentity("evo", "◇", "[evo]", "evo", ACCENT), frozenset({"evo"}), parse_evo),
        ToolSpec(ToolIdentity("swarm-ext", "◇", "[swm]", "swarm-ext", ACCENT),
                 frozenset({"swarm-ext"}), parse_swarm),
        ToolSpec(ToolIdentity("claude-dash", "◇", "[dash]", "claude-dash", ACCENT),
                 frozenset({"claude-dash"}), parse_dash),
    )


SPECS = _specs()
