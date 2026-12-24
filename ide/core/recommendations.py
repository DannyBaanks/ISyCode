"""Next-step recommendations the model appends to its final answer.

The system prompt asks for exactly one trailing marker line:

    <!--isycode-next:["...", "...", "..."]-->

Parsing is fail-closed: anything that is not exactly three short,
non-empty, distinct strings yields no recommendations at all, and the
marker (well-formed or not) is always stripped from what the user sees
and from what gets copied. No extra model call is spent on this.
"""

from __future__ import annotations

import json
import re

_MARKER = re.compile(r"<!--\s*isycode-next\s*:(.*?)-->\s*$", re.DOTALL)
_MAX_LEN = 280


def split_recommendations(text: str) -> tuple[str, list[str]]:
    """Return (visible_text, recommendations). Recommendations may be []."""
    if not text:
        return text, []
    match = _MARKER.search(text)
    if not match:
        # While it is still arriving, a half-written marker is not part of the answer.
        start = text.rfind("<!--")
        if start >= 0 and "-->" not in text[start:]:
            begun = re.sub(r"\s", "", text[start:])
            if begun.startswith("<!--isycode-next") or "<!--isycode-next".startswith(begun):
                return text[:start].rstrip(), []
        return text, []
    visible = text[: match.start()].rstrip()
    try:
        parsed = json.loads(match.group(1).strip())
    except (ValueError, TypeError):
        return visible, []
    if not isinstance(parsed, list) or len(parsed) != 3:
        return visible, []
    cleaned: list[str] = []
    for item in parsed:
        if not isinstance(item, str):
            return visible, []
        item = " ".join(item.split())
        if not item or len(item) > _MAX_LEN or item in cleaned:
            return visible, []
        cleaned.append(item)
    return visible, cleaned
