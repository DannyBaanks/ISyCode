"""Bridge tool calls (``bridge_peers``, ``bridge_send``, ``bridge_wake``)
→ typed presentation. Display only.

The title says who the message goes to and its topic; the message text is
the agent's own argument and the peers list is the bridge's data: both are
sanitized and shown inert. The decision and the receipt id come from the
owner's result, never from here.

Glyph ``⇄ [brg]`` approved by Danny on 2026-12-03; ASCII fallback retained.
"""
from __future__ import annotations

from isycode.localization import tr
from isycode.tool_presentation._common import group, json_object, line, row
from isycode.tui_theme import SECURITY

TOOLS = frozenset({"bridge_peers", "bridge_send", "bridge_wake"})


def match_call(name: str, arguments: dict) -> str | None:
    if name == "bridge_peers":
        return tr("peers")
    to = arguments.get("to")
    if not isinstance(to, str) or not to:
        return None
    if name == "bridge_send":
        topic = arguments.get("topic")
        kind = arguments.get("kind") if isinstance(arguments.get("kind"), str) else "message"
        subject = tr("send {kind} → {to}", kind=line(kind, 20), to=line(to, 60))
        if isinstance(topic, str) and topic:
            subject += " · " + line(topic, 60)
        return subject
    return tr("wake → {to}", to=line(to, 60))


def parse_call(identification, result: str):
    from isycode.tool_presentation import Presentation
    data = json_object(result)
    if data is None:
        return None
    status = data.get("status")
    if isinstance(data.get("error"), str):
        return Presentation(identification, "error", line(data["error"], 160))
    if status == "declined":
        return Presentation(identification, "cancelled", tr("Declined · nothing was sent"))
    if status == "unavailable":
        return Presentation(identification, "error", tr("Bridge unavailable"),
                            diagnostics=(line(data.get("reason", "")),) if data.get("reason") else ())
    if status == "ok" and isinstance(data.get("peers"), list):
        rows = [row(str(peer.get("name", "?")), line(str(peer.get("state", "?")), 20))
                for peer in data["peers"][:200] if isinstance(peer, dict)]
        return Presentation(identification, "ok", tr("{count} peers", count=len(rows)),
                            (group("", rows),) if rows else ())
    if status in ("allow", "deny"):
        notes = ()
        if isinstance(data.get("receipt"), str):
            notes = (tr("Receipt · {receipt_id}", receipt_id=line(data["receipt"], 60)),)
        diagnostics = (line(data["detail"]),) if isinstance(data.get("detail"), str) and data["detail"] else ()
        if status == "deny":
            return Presentation(identification, "denied", "DENY", diagnostics=diagnostics, notes=notes)
        return Presentation(identification, "ok", tr("Delivered · ALLOW"), notes=notes)
    return None


def _spec():
    from isycode.tool_presentation import ToolIdentity, ToolSpec
    identity = ToolIdentity("bridge", "⇄", "[brg]", "Bridge", SECURITY)
    return ToolSpec(identity, frozenset(), None, tool_names=TOOLS,
                    match_call=match_call, parse_call=parse_call)


SPEC = _spec()
