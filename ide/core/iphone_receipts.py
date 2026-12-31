"""Recibos del iPhone: JSONL append-only con hash-chain.

Cada paso del agente (también los denegados) y cada toque humano explícito
deja una línea en <workspace>/.isycode-ide/iphone-receipts.jsonl. Sin
secretos ni imágenes: la captura viaja como hash+dimensiones, el texto
escrito y el elemento tocado como hash+longitud. La cadena permite
detectar edición o borrado intermedio (verify_chain), igual que
core/browser_receipts.py.
"""
from __future__ import annotations

import hashlib
import json
import threading
from datetime import datetime, timezone
from pathlib import Path

_LOCK = threading.Lock()
GENESIS = "0" * 64
_FIELDS = ("ts", "action", "actor", "device", "foreground_before",
           "foreground_after", "approval", "result", "detail", "x", "y",
           "target_hash", "target_len", "image_hash", "image_bytes",
           "image_width", "image_height")


def receipts_path(workspace) -> Path:
    return Path(workspace) / ".isycode-ide" / "iphone-receipts.jsonl"


def _digest(record: dict) -> str:
    canonical = json.dumps(record, sort_keys=True, ensure_ascii=False,
                           separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def text_fingerprint(text) -> tuple[str, int]:
    """(sha256, longitud) sin guardar el texto (puede ser privado)."""
    raw = str(text or "")
    if not raw:
        return "", 0
    return hashlib.sha256(raw.encode("utf-8")).hexdigest(), len(raw)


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


def _num(value) -> float:
    return float(value) if type(value) in (int, float) else 0.0


def append_receipt(workspace, *, action, actor="AGENTE", device="iphone",
                   foreground_before="", foreground_after="", approval="",
                   result="", detail="", x=0.0, y=0.0, target="",
                   image_hash="", image_bytes=0, image_width=0,
                   image_height=0) -> dict:
    # Nunca la imagen ni el texto: solo hashes y dimensiones.
    path = receipts_path(workspace)
    target_hash, target_len = text_fingerprint(target)
    record = {
        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "action": str(action)[:40], "actor": str(actor)[:20],
        "device": str(device)[:60],
        "foreground_before": str(foreground_before)[:160],
        "foreground_after": str(foreground_after)[:160],
        "approval": str(approval)[:40], "result": str(result)[:40],
        "detail": " ".join(str(detail).split())[:300],
        "x": _num(x), "y": _num(y),
        "target_hash": target_hash, "target_len": target_len,
        "image_hash": str(image_hash)[:64],
        "image_bytes": int(image_bytes) if type(image_bytes) is int else 0,
        "image_width": int(image_width) if type(image_width) is int else 0,
        "image_height": int(image_height) if type(image_height) is int else 0,
    }
    with _LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        record["prev_hash"] = _last_hash(path)
        record["hash"] = _digest(record)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def verify_chain(path) -> tuple[bool, int, str]:
    """(ok, líneas, error). Detecta edición, reorden y borrado intermedio."""
    path = Path(path)
    if not path.exists():
        return True, 0, ""
    prev = GENESIS
    count = 0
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
        prev = record["hash"]
        count += 1
    return True, count, ""
