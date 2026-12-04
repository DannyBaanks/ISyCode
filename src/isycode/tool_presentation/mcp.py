"""MCP tool calls (local ``mcp__<server>__<tool>`` and Gateway ``gateway__<tool>``)
→ typed presentation. Display only.

The title names the route — ``server › tool`` (and, for the ISyMCP hub's
``hub_execute``, ``hub › server › tool`` taken from the call's own
arguments). The result is untrusted server data: every line is sanitized and
bounded, images/resources are named but never shown, and an oversized text is
cut with an explicit note. Results this module does not recognise keep the
generic tool card.

Glyph: ``⬡ [mcp]`` approved by Danny on 2026-12-03.
The ASCII fallback remains available.
"""
from __future__ import annotations

from isycode.localization import tr
from isycode.tool_presentation._common import (
    MAX_ROWS, group, json_object, line, lines_summary, row, text_rows)
from isycode.tui_theme import SECURITY

GLYPH, ASCII_TAG = "⬡", "[mcp]"
PREFIXES = ("mcp__", "gateway__")
_HUB_ROUTERS = frozenset({"hub_execute", "hub_describe"})


def match_call(name: str, arguments: dict) -> str | None:
    if name.startswith("gateway__"):
        return "gateway › " + line(name[len("gateway__"):], 60)
    server, sep, tool = name[len("mcp__"):].partition("__")
    if not sep or not server or not tool:
        return None
    subject = line(server, 40) + " › " + line(tool, 60)
    inner_server, inner_tool = arguments.get("server"), arguments.get("tool")
    if tool in _HUB_ROUTERS and isinstance(inner_server, str) and inner_server:
        subject += " › " + line(inner_server, 40)
        if isinstance(inner_tool, str) and inner_tool:
            subject += " › " + line(inner_tool, 60)
    return subject


def _content_rows(items) -> tuple[list, int, int]:
    rows, hidden, chars = [], 0, 0
    for item in items[:200]:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("type", "content"))
        if kind == "text" and isinstance(item.get("text"), str):
            text = item["text"]
            chars += len(text)
            found, more = text_rows(text)
            rows.extend(found)
            hidden += more
        else:
            rows.append(row(tr("{kind} omitted", kind=line(kind, 30)), "▪"))
    # Count each content item omitted by this parser bound so the card reports
    # that its structured view is incomplete, even when all retained items fit.
    hidden += max(0, len(items) - 200)
    return rows, hidden, chars


def parse_call(identification, result: str):
    from isycode.tool_presentation import Presentation
    data = json_object(result)
    if data is None:
        return None
    from isycode.tool_presentation._mcp_payload import unwrap, shell_result, json_fields
    data, transport_error, transport_truncated, decoded = unwrap(data)
    shell = shell_result(identification, data, failed=transport_error,
                         truncated=transport_truncated)
    if shell is not None:
        return shell
    status = data.get("status")
    if status in ("rejected_by_user", "declined"):
        return Presentation(identification, "cancelled", tr("Declined · nothing was sent"))
    if isinstance(data.get("error"), str):
        reason = data.get("reason") if isinstance(data.get("reason"), str) else data["error"]
        outcome = "denied" if "did not run" in data["error"] or status == "denied" else "error"
        return Presentation(identification, outcome, line(data["error"], 160),
                            diagnostics=(line(reason),))
    if status in ("denied", "deny") and isinstance(data.get("detail"), str):
        return Presentation(identification, "denied", tr("Denied before dispatch"),
                            diagnostics=(line(data["detail"]),))
    if data.get("browser_read") is True:
        content = data.get("content") if isinstance(data.get("content"), str) else data.get("text", "")
        rows, hidden = text_rows(content or "")
        summary = tr("page text · {count} characters", count=len(content or ""))
        failed = (transport_error or bool(data.get("is_error"))
                  or bool(data.get("isError")))
        return Presentation(identification, "error" if failed else "ok", summary,
                            (group("", rows, hidden=hidden),) if rows else (),
                            output_truncated=(transport_truncated or bool(data.get("truncated"))))
    if isinstance(data.get("text"), str) and "is_error" in data:
        rows, hidden = text_rows(data["text"])
        failed = (transport_error or bool(data.get("is_error")))
        summary = (tr("Server returned an error") if failed
                   else tr("Result · {lines}", lines=lines_summary(len(rows) + hidden)))
        return Presentation(identification, "error" if failed else "ok", summary,
                            (group("", rows, hidden=hidden),) if rows else (),
                            output_truncated=(transport_truncated or bool(data.get("truncated"))))
    if isinstance(data.get("content"), list):
        limited = len(data["content"]) > 200
        rows, hidden, _chars = _content_rows(data["content"])
        failed = (transport_error or bool(data.get("isError")))
        summary = (tr("Server returned an error") if failed
                   else tr("Result · {lines}", lines=lines_summary(len(rows) + hidden)))
        notes = ()
        if len(rows) > MAX_ROWS or hidden:
            notes = (tr("Large result: only the first lines are shown; raw view has all of it."),)
        return Presentation(identification, "error" if failed else "ok", summary,
                            (group("", rows, hidden=hidden),) if rows else (),
                            output_truncated=transport_truncated or bool(data.get("truncated")) or limited,
                            notes=notes)
    if decoded:
        return json_fields(identification, data, failed=transport_error,
                           truncated=transport_truncated)
    return None


def _spec():
    from isycode.tool_presentation import ToolIdentity, ToolSpec
    identity = ToolIdentity("mcp", GLYPH, ASCII_TAG, "MCP", SECURITY)
    return ToolSpec(identity, frozenset(), None, tool_prefixes=PREFIXES,
                    match_call=match_call, parse_call=parse_call)


SPEC = _spec()
