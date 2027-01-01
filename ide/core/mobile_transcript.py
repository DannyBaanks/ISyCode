"""Bounded, text-only projection of the single conversation selected on desktop."""
import re

from core.processes import redact


def _visible(text: str) -> str:
    if re.search(r"(?i)\bdata:[^\s,]{0,256},|-----BEGIN [A-Z ]*PRIVATE KEY-----", text):
        return "[Contenido adjunto o privado omitido]"
    return re.sub(r"(?i)\bbearer\s+\S+", "Bearer …", redact(text))


def snapshot(store, session: str, share_id: str) -> dict:
    messages = []
    remaining = 64_000
    for row in store.recent_chat_text(session):
        text = _visible(row["content"])
        if len(text) > remaining:
            text = text[:remaining - 1] + "…"
        messages.append({"id": str(row["seq"]), "role": row["role"], "text": text})
        remaining -= len(text)
        if not remaining:
            break
    return {"id": share_id, "state": store.turn_status(session), "messages": messages[::-1]}
