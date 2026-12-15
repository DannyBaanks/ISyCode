"""ISHYP → typed presentation. Display only.

* argv ``ishyp status``: monitor state, open PRs and recent verdicts. Every
  state is spelled out in words (``BLOCKED``, ``SELF_REVIEWED``…); a green CI
  is shown as ``CI=SUCCESS`` and is never presented as an audit verdict.
* the ``ishyp_request_access`` tool call: the sub-agent's request, the
  orchestrator's decision (allow/deny) and, when it ran, the exact command and
  its output. The output is untrusted data and stays inert.
"""
from __future__ import annotations

import json
import re

from isycode.localization import tr
from isycode.tool_presentation._common import (
    exit_summary, group, json_object, line, plain_presentation, row, text_rows)
from isycode.tool_presentation.sanitize import bounded_lines
from isycode.tui_theme import CYAN

ACCESS_TOOL = "ishyp_request_access"
_SECTIONS = {"WORKERS": "workers", "PRs ABIERTOS": "prs", "TRABAJOS ACTIVOS": "jobs",
             "ÚLTIMOS CERRADOS": "closed"}
_PR = re.compile(r"\s{2}(\S+)\s+(\S+#\d+)\s+(CI=\S+)\s+(\S+)\s+(\S+)\s+(.*)\Z")
_CLOSED = re.compile(r"\s{2}#(\d+)\s+(\S+)\s+(\S+#\d+)\s+(.*)\Z")
# Verdicts in words; colour never carries the meaning alone.
VERDICTS = {
    "approved": "APPROVED", "fixed": "FIXED", "blocked": "BLOCKED", "skipped": "SKIPPED",
    "changes": "CHANGES", "self_reviewed": "SELF_REVIEWED",
    "independently_approved": "INDEPENDENTLY_APPROVED",
}


def _word(state: str) -> str:
    return VERDICTS.get(state.lower(), line(state.upper(), 30))


def _status(identification, lines, exit_code, truncated):
    from isycode.tool_presentation import Presentation
    monitor = next((item.split(":", 1)[1].strip() for item in lines
                    if item.startswith("monitor:")), None)
    if monitor is None:
        return None
    section, buckets = None, {key: [] for key in _SECTIONS.values()}
    for item in lines:
        if item.strip() in _SECTIONS:
            section = _SECTIONS[item.strip()]
            continue
        if section is None or not item.strip():
            continue
        if section == "prs":
            found = _PR.match(item)
            if found:
                state, pr, ci, merge, role, title = found.groups()
                buckets["prs"].append(row(f"{pr}  {ci}  {merge}  {role}  {title}", _word(state)))
                continue
        if section == "closed":
            found = _CLOSED.match(item)
            if found:
                job, verdict, pr, text = found.groups()
                buckets["closed"].append(row(f"#{job} {pr}  {text}", _word(verdict)))
                continue
        buckets[section].append(row(item.strip()))
    running = monitor.startswith("corriendo") or monitor.startswith("running")
    parts = [tr("monitor running") if running else tr("monitor stopped"),
             tr("{count} open PRs", count=len(buckets["prs"])),
             tr("{count} active jobs", count=len(buckets["jobs"]))]
    names = {"workers": tr("Workers"), "prs": tr("Open PRs"), "jobs": tr("Active jobs"),
             "closed": tr("Recently closed")}
    groups = tuple(group(names[key], rows) for key, rows in buckets.items() if rows)
    return Presentation(identification, "ok", " · ".join(parts), groups,
                        output_truncated=truncated, exit_code=exit_code,
                        notes=(line(monitor, 160),))


def parse(identification, output: str, exit_code: int | None, truncated: bool):
    argv = identification.argv
    sub = argv[1] if len(argv) > 1 else ""
    lines, cut = bounded_lines(output or "")
    if sub == "status" and exit_code in (0, None):
        shaped = _status(identification, lines, exit_code, truncated or cut)
        if shaped is not None:
            return shaped
    summary = ("ishyp " + line(sub, 30)).strip() + " · " + exit_summary(exit_code)
    return plain_presentation(identification, output, exit_code, truncated or cut, summary, last=True)


def match_call(name: str, arguments: dict) -> str | None:
    kind = arguments.get("kind")
    argv = arguments.get("argv")
    if kind == "run" and isinstance(argv, list) and argv and all(isinstance(a, str) for a in argv):
        import shlex
        return tr("asks to run {command}", command=line(shlex.join(argv), 120))
    if isinstance(kind, str) and kind:
        return tr("asks for {kind}", kind=line(kind, 40))
    return None


def parse_call(identification, result: str):
    from isycode.tool_presentation import Presentation
    data = json_object(result)
    if data is None:
        return None
    if isinstance(data.get("error"), str) and "decision" not in data:
        return Presentation(identification, "error", line(data["error"], 160),
                            diagnostics=(line(data["error"]),))
    decision = data.get("decision")
    reason = data.get("result") if isinstance(data.get("result"), str) else ""
    if decision == "deny":
        return Presentation(identification, "denied", tr("Orchestrator: DENY"),
                            diagnostics=(line(reason),) if reason else ())
    if decision != "allow":
        return None
    groups, notes = (), ()
    command_outcome = "ok"
    command_status = ""
    if isinstance(data.get("ran"), str):
        rows, hidden = text_rows(data.get("output") if isinstance(data.get("output"), str) else "")
        groups = (group("$ " + data["ran"], rows, hidden=hidden),)
        # The orchestrator can allow the request while the command owner denies
        # execution or the command itself fails. The nested workspace_run result
        # is evidence of that separate outcome, not a second approval decision.
        try:
            command = json.loads(data.get("output", ""))
        except (TypeError, ValueError):
            command = None
        if isinstance(command, dict):
            if command.get("error") or str(command.get("decision", "")).upper() == "DENY":
                command_outcome = "denied" if str(command.get("decision", "")).upper() == "DENY" else "error"
                command_status = tr("Denied before dispatch") if command_outcome == "denied" else line(command["error"], 100)
            elif command.get("status") == "rejected_by_user":
                command_outcome, command_status = "cancelled", tr("Command rejected · nothing ran")
            elif command.get("timed_out") is True:
                command_outcome, command_status = "timed_out", tr("Timed out")
            elif isinstance(command.get("exit_code"), int) and command["exit_code"] != 0:
                command_outcome = "error"
                command_status = tr("exit code {code}", code=command["exit_code"])
    if reason:
        notes = (line(reason),)
    summary = tr("Orchestrator: ALLOW")
    if isinstance(data.get("ran"), str):
        summary += " · " + (command_status or tr("ran by ISyCode with the orchestrator's authority"))
    return Presentation(identification, command_outcome, summary, groups, notes=notes)


def _spec():
    from isycode.tool_presentation import ToolIdentity, ToolSpec
    identity = ToolIdentity("ishyp", "⟳", "[hyp]", "ISHYP", CYAN)
    return ToolSpec(identity, frozenset({"ishyp"}), parse,
                    tool_names=frozenset({ACCESS_TOOL}), match_call=match_call,
                    parse_call=parse_call)


SPEC = _spec()
