"""Recibos de compactación isycompact: JSONL append-only con hash-chain.

Mismo patrón que subagent_receipts/browser_receipts: sin foco ni cápsula en
claro (viajan como hash+longitud). El recibo prueba qué conversación se
compactó, con qué disparador (manual /compact o auto), cuánto bajó el
contexto estimado y dónde quedó el texto completo numerado; no guarda el
historial, que sigue intacto en la conversación y en el checkpoint.
"""
from __future__ import annotations

import hashlib
import json
import threading
from datetime import datetime, timezone
from pathlib import Path

_LOCK = threading.Lock()
GENESIS = "0" * 64
_FIELDS = ("ts", "action", "trigger", "session", "result", "detail",
           "focus_hash", "focus_len", "capsule_hash", "capsule_len",
           "checkpoint_file", "checkpoint_hash", "messages_before",
           "messages_after", "tokens_before_est", "tokens_after_est")


def receipts_path(workspace) -> Path:
    return Path(workspace) / ".isycode-ide" / "compact-receipts.jsonl"


def fingerprint(text) -> tuple[str, int]:
    raw = str(text or "")
    if not raw:
        return "", 0
    return hashlib.sha256(raw.encode("utf-8")).hexdigest(), len(raw)


def _digest(record: dict) -> str:
    canonical = json.dumps(record, sort_keys=True, ensure_ascii=False,
                           separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _last_hash(path: Path) -> str:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return GENESIS
    for line in reversed(lines):
        if line.strip():
            try:
                return str(json.loads(line).get("hash") or GENESIS)
            except ValueError:
                return GENESIS
    return GENESIS


def _int(value) -> int:
    return int(value) if type(value) is int and value >= 0 else 0


def append_receipt(workspace, *, trigger, session="", result="", detail="",
                   focus="", capsule="", checkpoint_file="",
                   checkpoint_text="", messages_before=0, messages_after=0,
                   tokens_before_est=0, tokens_after_est=0) -> dict:
    path = receipts_path(workspace)
    focus_hash, focus_len = fingerprint(focus)
    capsule_hash, capsule_len = fingerprint(capsule)
    checkpoint_hash, _ = fingerprint(checkpoint_text)
    record = {
        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "action": "compact", "trigger": str(trigger)[:40],
        "session": str(session)[:80], "result": str(result)[:40],
        "detail": " ".join(str(detail).split())[:300],
        "focus_hash": focus_hash, "focus_len": focus_len,
        "capsule_hash": capsule_hash, "capsule_len": capsule_len,
        "checkpoint_file": Path(str(checkpoint_file)).name[:120] if checkpoint_file else "",
        "checkpoint_hash": checkpoint_hash,
        "messages_before": _int(messages_before),
        "messages_after": _int(messages_after),
        "tokens_before_est": _int(tokens_before_est),
        "tokens_after_est": _int(tokens_after_est),
    }
    with _LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        record["prev_hash"] = _last_hash(path)
        record["hash"] = _digest(record)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def verify_chain(path) -> tuple[bool, int, str]:
    path = Path(path)
    if not path.exists():
        return True, 0, ""
    prev, count = GENESIS, 0
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except ValueError:
            return False, count, f"línea {number}: JSON inválido"
        if record.get("prev_hash") != prev:
            return False, count, f"línea {number}: prev_hash no encadena"
        body = {key: record[key] for key in _FIELDS if key in record}
        body["prev_hash"] = record.get("prev_hash", "")
        if _digest(body) != record.get("hash"):
            return False, count, f"línea {number}: hash no coincide (editado)"
        prev, count = record["hash"], count + 1
    return True, count, ""
