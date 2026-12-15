"""Conservative local context-size display helpers.

Character counts are exact for the material ISyCode currently holds. Token
counts are only a display estimate unless a provider reports input usage.
These display estimates never drive authority or request truncation decisions.
"""
from __future__ import annotations

import json
from typing import Any

from isycode.localization import tr


def _message_chars(message: dict[str, Any]) -> int:
    content = message.get("content")
    if isinstance(content, list):
        count = sum(len(str(part.get("text") or "")) for part in content
                    if isinstance(part, dict) and part.get("type") == "text")
    else:
        count = len(str(content or ""))
    calls = message.get("tool_calls")
    if calls:
        count += len(json.dumps(calls, ensure_ascii=False, sort_keys=True))
    return count


def context_snapshot(messages: list[dict[str, Any]], *,
                     provider_limit_tokens: int | None = None,
                     reported_tokens: int | None = None,
                     estimate: int | None = None, limit_source: str = "unknown") -> dict[str, int | str | None]:
    characters = sum(_message_chars(message) for message in messages if isinstance(message, dict))
    estimated_tokens = estimate if estimate is not None else (characters + 3) // 4
    measured = type(reported_tokens) is int and reported_tokens >= 0
    used_tokens = reported_tokens if measured else estimated_tokens
    limit = (provider_limit_tokens if type(provider_limit_tokens) is int
             and provider_limit_tokens > 0 else None)
    percent = min(100, round(used_tokens * 100 / limit)) if limit is not None else None
    return {
        "characters": characters,
        "estimated_tokens": estimated_tokens,
        "used_tokens": used_tokens,
        "provider_limit_tokens": limit,
        "used_source": "provider-usage" if measured else "local-estimate",
        "limit_source": limit_source if limit is not None else "unknown",
        "percent": percent,
        "status": "measured" if measured and limit is not None else
                  "partial" if measured or limit is not None else "estimated",
    }


def _compact_tokens(tokens: int) -> str:
    if tokens >= 1_000_000:
        return f"{tokens / 1_000_000:.1f}".rstrip("0").rstrip(".") + "M"
    return f"{tokens / 1000:.0f}k" if tokens >= 1000 else str(tokens)


def compact_context_label(messages: list[dict[str, Any]], *,
                          provider_limit_tokens: int | None = None,
                          reported_tokens: int | None = None, estimate: int | None = None) -> str:
    snapshot = context_snapshot(messages, provider_limit_tokens=provider_limit_tokens,
                                reported_tokens=reported_tokens, estimate=estimate)
    used = int(snapshot["used_tokens"] or 0)
    if snapshot["provider_limit_tokens"] is None:
        value = _compact_tokens(used)
        if snapshot["used_source"] == "local-estimate":
            value = "~" + value
        return f"ctx {value} est · window ?" if snapshot["used_source"] == "local-estimate" else f"ctx {value} · window ?"
    limit = int(snapshot["provider_limit_tokens"])
    mark = "~" if snapshot["used_source"] == "local-estimate" else ""
    return f"ctx {mark}{_compact_tokens(used)}/{_compact_tokens(limit)} {snapshot['percent']}%"


def _parts(messages, provider_limit_tokens, reported_tokens, estimate, limit_source, ascii_only):
    snap = context_snapshot(messages, provider_limit_tokens=provider_limit_tokens,
                            reported_tokens=reported_tokens, estimate=estimate)
    used = int(snap["used_tokens"])
    limit = snap["provider_limit_tokens"]
    prefix = "~" if snap["used_source"] == "local-estimate" else ""
    mark = ("~" if ascii_only else "≈") if limit_source in {"snapshot", "session-soft-limit"} else ""
    window = "?" if limit is None else mark + _compact_tokens(limit)
    full = f"{prefix}{used:,}/" + ("?" if limit is None else f"{mark}{limit:,}")
    return full, f"{prefix}{_compact_tokens(used)}/{window}", snap["percent"]


def _rate_parts(rate_line, ascii_only):
    """Speed and session total in words a person reads at a glance.

    While no rate exists yet the speed says "waiting". A total marked "+?"
    (some requests reported no usage) is a lower bound, so it reads "≥30 tok".
    """
    speed, _, total = rate_line.partition(" · ")
    if speed == "measuring t/s":
        speed = tr("waiting")
    if ascii_only:
        speed = speed.replace("—", "-")
        if not speed.isascii():
            speed = "..."
    if "+?" in total:
        total = (">=" if ascii_only else "≥") + total.replace(" +?", "").replace("+?", "")
    return speed, total


def _incomplete(total):
    return total.startswith(("≥", ">="))


def _session_label(total, ascii_only):
    if not total:
        return ""
    return ("sum " if ascii_only else "Σ ") + total.removesuffix(" tok")


def _trace(samples, width, ascii_only):
    """Relative UTF-8 traffic in half-second buckets. Silence has no height."""
    if width < 3 or not samples:
        return ""
    values = samples[-min(width, 16):]
    peak = max(values)
    if not peak:
        return ""
    if ascii_only:
        return "".join(".:-=+*#@"[(n * 8 - 1) // peak] if n else " " for n in values)
    # Two adjacent dot columns per cell make a continuous thin trace.
    left, right = (64, 4, 2, 1), (128, 32, 16, 8)
    heights = [min(3, (n * 3 + peak // 2) // peak) for n in values]
    return "".join(chr(0x2800 + left[heights[max(0, i - 1)]] + right[h])
                   for i, h in enumerate(heights))


def _traffic_chart(samples, width):
    """Eight seconds of relative stream traffic, two Braille rows (8 dots tall).

    A fixed time axis keeps new requests right-aligned. Interpolate the
    outline between half-second buckets only, never before the first one.
    """
    from rich.text import Text
    from isycode.tui_theme import CYAN, GREEN

    values = samples[-16:]
    peak = max(values, default=0)
    rows = [Text(), Text()]
    dots = ((64, 4, 2, 1), (128, 32, 16, 8))
    span = width * 2 - 1
    previous = None
    for x in range(width):
        masks = [0, 0]
        for side in (0, 1):
            offset = (2 * x + side - span) * 15
            index, rem = divmod(offset, span)
            index += len(values) - 1
            if index < 0 or not peak:
                continue
            value = values[index] * (span - rem) + values[min(index + 1, len(values) - 1)] * rem
            height = round(7 * value / (span * peak))
            # Connect steep changes without turning the trace into columns.
            start = height if previous is None else previous
            for y in range(min(start, height), max(start, height) + 1):
                masks[1 - y // 4] |= dots[side][y % 4]
            previous = height
        for row, mask in enumerate(masks):
            if mask:
                color = GREEN if x == width - 1 else CYAN if row == 0 else "#60bdc8"
                rows[row].append(chr(0x2800 + mask), style=color)
            elif row and previous:
                rows[row].append("⡇", style="#225465")
            else:
                rows[row].append("·" if x % 4 == 0 else " ", style="#3f4d59")
    return rows


def usage_panel(messages, width, rate_line, *, provider_limit_tokens=None, reported_tokens=None,
                limit_source="unknown", quota_line="", estimate=None, samples=(), ascii_only=False,
                height=3, elapsed_s=None):
    """Window, occupancy and output speed. Each row fits the allocated terminal cells."""
    from rich.text import Text

    from isycode.tui_theme import CYAN, GREEN, MUTED, RED, TEXT, YELLOW

    width = max(1, width)
    full, compact, percent = _parts(messages, provider_limit_tokens, reported_tokens,
                                    estimate, limit_source, ascii_only)
    speed, total = _rate_parts(rate_line, ascii_only)
    color = MUTED if percent is None else RED if percent >= 85 else YELLOW if percent >= 60 else CYAN
    session = quota_line or _session_label(total, ascii_only)
    if not total and not quota_line:
        head = "ctx " + compact if len(compact) + 4 <= width else compact
    else:
        head = next((v for v in ("ctx " + full, "ctx " + compact, compact)
                     if len(v) + 2 + len(session) <= width), compact)
    if len(head) + 2 + len(session) > width:
        session = ""
        head = "ctx " + compact if len(compact) + 4 <= width else compact
    panel = Text()
    if head.startswith("ctx "):
        panel.append("ctx ", style=CYAN)
        panel.append(head[4:], style=TEXT)
    else:
        panel.append(head, style=TEXT)
    if session:
        panel.append(" " * (width - len(head) - len(session)) + session, style=MUTED)
    panel.truncate(width)
    panel.pad_right(width - panel.cell_len)
    panel.append("\n")
    label = "?" if percent is None else f"{percent}%"
    cells = max(0, width - len(label) - 1)
    rail = Text()
    if percent is None:
        rail.append(("." if ascii_only else "·") * cells, style="#516574")
    elif cells:
        filled = round((cells - 1) * percent / 100)
        rail.append(("=" if ascii_only else "━") * filled, style=color)
        rail.append("o" if ascii_only else "●", style="bold " + (color if percent >= 60 else TEXT))
        rail.append(("-" if ascii_only else "┄") * (cells - filled - 1), style="#516574")
    rail.append((" " if cells else "") + label, style="bold " + color)
    rail.truncate(width)
    rail.pad_right(width - rail.cell_len)
    panel.append(rail)
    panel.append("\n")
    # On narrower screens reclaim the graph first, never a measured rate.
    chart = height >= 5 and width >= 16 and not ascii_only and bool(samples)
    if chart:
        for row in _traffic_chart(samples, width):
            panel.append(row)
            panel.append("\n")
    side = trace = "" if chart else _trace(samples, width - len(speed) - 2, ascii_only)
    if not session and quota_line:
        side = quota_line.split(" · ")[0]
        if len(side) + len(speed) + 1 > width:
            side = side.split(" (")[0]
        if len(side) + len(speed) + 1 > width and speed in {"t/s —", "t/s -"}:
            speed = ""
    elif not session and _incomplete(total) and speed in {"t/s —", "t/s -"}:
        side, speed = "", total
    elif not session and total and len(total) + len(speed) + 1 <= width:
        side = total
    if chart and not side and elapsed_s is not None:
        from isycode.tui_theme import _elapsed_label
        side = "◷ " + _elapsed_label(elapsed_s)
    if len(side) + len(speed) + 1 > width:
        side = ""
    if side and side == trace and not ascii_only:
        palette = ("#516574", "#5990a2", "#60bdc8", CYAN)
        for i, glyph in enumerate(side):
            panel.append(glyph, style=palette[min(3, 4 * i // len(side))])
    else:
        panel.append(side, style=MUTED)
    panel.append(speed[:width].rjust(width - len(side)), style="bold " + (
        YELLOW if speed.startswith("~") else GREEN if speed[:1].isdigit() else MUTED))
    return panel


def usage_row(messages, width, rate_line, *, provider_limit_tokens=None, reported_tokens=None,
              limit_source="unknown", quota_line="", estimate=None, samples=(), ascii_only=False):
    """Small terminals keep the speed and percentage even when the graph collapses."""
    from rich.text import Text

    from isycode.tui_theme import CYAN, GREEN, MUTED, RED, YELLOW

    width = max(1, width)
    _, compact, percent = _parts(messages, provider_limit_tokens, reported_tokens,
                                 estimate, limit_source, ascii_only)
    speed, total = _rate_parts(rate_line, ascii_only)
    pct = "?" if percent is None else f"{percent}%"
    session = quota_line or _session_label(total, ascii_only)
    if speed in {"t/s —", "t/s -"} and session:
        speed, session = session, ""
    head = next((v for v in (f"ctx {compact} {pct}", f"{compact} {pct}", pct)
                 if len(v) + len(speed) + 2 <= width), "")
    row = Text(head, style=RED if (percent or 0) >= 85 else YELLOW if (percent or 0) >= 60 else CYAN)
    if head:
        row.append("  ")
    row.append(speed, style=YELLOW if speed.startswith("~") else GREEN if speed[:1].isdigit() else MUTED)
    if session and row.cell_len + len(session) + 2 <= width:
        row.append("  " + session, style=MUTED)
    row.truncate(width)
    return row


__all__ = ["compact_context_label", "context_snapshot", "usage_panel", "usage_row"]
