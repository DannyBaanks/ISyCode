"""RTK (``rtk <subcommand>``) → typed presentation. Display only.

``rtk proxy <tool>`` is not RTK output: phase A already presents ``<tool>``
itself, so it is never counted here (no double count). Every other
subcommand is RTK filtering what it ran; the card says so, and:

* ``rtk gain``: the savings RTK itself reports (``Tokens saved``, totals and
  the per-command table) — never a number computed here;
* any output: RTK's own ``[+N hidden: rtk recall <id>]`` hints become a
  discreet note with the recall id, so the hidden lines stay one command away.
"""
from __future__ import annotations

import re

from isycode.localization import tr
from isycode.tool_presentation._common import (
    exit_summary, group, line, plain_presentation, row)
from isycode.tool_presentation.sanitize import bounded_lines
from isycode.tui_theme import YELLOW

# RTK's own subcommands (``rtk --help``, 2026-12-03). Anything else is not
# certainly RTK output (``rtk ziggrep`` is an RTK usage error, not ZiGrep).
SUBCOMMANDS = frozenset(['ast-grep', 'aws', 'bun', 'bunx', 'cargo', 'cc-economics', 'config', 'ctest', 'curl', 'deno', 'deps', 'diff', 'discover', 'docker', 'dotnet', 'ecs', 'env', 'err', 'find', 'format', 'gain', 'gh', 'git', 'glab', 'go', 'golangci-lint', 'gradlew', 'grep', 'gt', 'help', 'hook', 'hook-audit', 'init', 'jest', 'json', 'kubectl', 'learn', 'lint', 'log', 'ls', 'mvn', 'mvnd', 'mypy', 'next', 'npm', 'npx', 'oc', 'paratest', 'pest', 'php', 'phpstan', 'phpt', 'phpunit', 'pint', 'pip', 'pipe', 'playwright', 'pnpm', 'prettier', 'prisma', 'psql', 'pytest', 'rake', 'read', 'recall', 'rewrite', 'rg', 'rspec', 'rubocop', 'ruff', 'run', 'sbt', 'session', 'smart', 'sqlfluff', 'summary', 'telemetry', 'test', 'tree', 'trust', 'tsc', 'untrust', 'uv', 'verify', 'vitest', 'wc', 'wget'])

_RECALL = re.compile(r"\[\+(\d+) hidden: rtk recall ([0-9a-f]{6,40})\]")
_SAVED = re.compile(r"Tokens saved:\s+([\d.,]+[KMGT]?)\s+\(([\d.]+)%\)")
_TOTAL = re.compile(r"Total commands:\s+([\d,]+)")
_ROW = re.compile(r"\s*(\d+)\.\s+(.+?)\s{2,}(\d+)\s+([\d.,]+[KMGT]?)\s+([\d.]+)%\s+(\S+)")


def _gain(identification, lines, exit_code, truncated):
    from isycode.tool_presentation import Presentation
    saved = total = None
    rows = []
    for item in lines:
        found = _SAVED.search(item)
        if found:
            saved = found.groups()
            continue
        found = _TOTAL.search(item)
        if found:
            total = found.group(1)
            continue
        found = _ROW.match(item)
        if found:
            _rank, command, count, tokens, share, took = found.groups()
            rows.append(row(f"{command}  ×{count} · {tokens} saved ({share}%) · {took}", "⇣"))
    if saved is None:
        return None
    summary = tr("{tokens} tokens saved ({percent}%)", tokens=saved[0], percent=saved[1])
    if total:
        summary += " · " + tr("{count} commands", count=total)
    groups = (group(tr("By command"), rows),) if rows else ()
    return Presentation(identification, "ok", summary, groups,
                        output_truncated=truncated, exit_code=exit_code)


def parse(identification, output: str, exit_code: int | None, truncated: bool):
    argv = identification.argv
    if len(argv) < 2:
        return None
    sub = line(" ".join(argv[1:3]), 60)
    lines, cut = bounded_lines(output or "")
    truncated = truncated or cut
    if argv[1] == "gain" and exit_code in (0, None):
        shaped = _gain(identification, lines, exit_code, truncated)
        if shaped is not None:
            return shaped
    hints = [match for item in lines for match in _RECALL.finditer(item)]
    hidden = sum(int(match.group(1)) for match in hints)
    summary = "rtk " + sub + " · " + exit_summary(exit_code) + " · " + tr("filtered by RTK")
    if hidden:
        summary += " · " + tr("{count} hidden lines", count=hidden)
    shown = "\n".join(item for item in lines if not _RECALL.fullmatch(item.strip()))
    presentation = plain_presentation(identification, shown, exit_code, truncated, summary)
    if hints:
        from dataclasses import replace
        notes = tuple(tr("Hidden lines: rtk recall {id}", id=line(match.group(2), 40))
                      for match in hints[:5])
        presentation = replace(presentation, notes=notes)
    return presentation


def _spec():
    from isycode.tool_presentation import ToolIdentity, ToolSpec
    return ToolSpec(ToolIdentity("rtk", "⇣", "[rtk]", "RTK", YELLOW), frozenset({"rtk"}), parse,
                    accepts_argv=lambda argv: len(argv) >= 2 and argv[1] in SUBCOMMANDS)


SPEC = _spec()
