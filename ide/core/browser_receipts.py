"""Recibos del navegador embebido: JSONL append-only con hash-chain.

Cada paso del agente (tambien los denegados) deja una línea en
<workspace>/.isycode-ide/browser-receipts.jsonl. Sin secretos: el texto
escrito viaja como hash+longitud y las URLs sin query ni fragmento.
La cadena permite detectar edición o borrado intermedio (verify_chain).
"""
from __future__ import annotations

import hashlib
import json
import threading
from datetime import datetime, timezone
from pathlib import Path

_LOCK = threading.Lock()
GENESIS = "0" * 64
_FIELDS = ("ts", "action", "origin", "ref", "role", "name", "url_before",
           "url_after", "snapshot_hash", "approval", "result", "detail")


def receipts_path(workspace) -> Path:
    return Path(workspace) / ".isycode-ide" / "browser-receipts.jsonl"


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


def append_receipt(workspace, *, action, origin="", ref="", role="", name="",
                   url_before="", url_after="", snapshot_hash="",
                   approval="", result="", detail="") -> dict:
    path = receipts_path(workspace)
    record = {
        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "action": str(action)[:40], "origin": str(origin)[:200],
        "ref": str(ref)[:20], "role": str(role)[:40],
        "name": " ".join(str(name).split())[:160],
        "url_before": str(url_before)[:400], "url_after": str(url_after)[:400],
        "snapshot_hash": str(snapshot_hash)[:64],
        "approval": str(approval)[:40], "result": str(result)[:40],
        "detail": " ".join(str(detail).split())[:300],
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
        body = {key: record.get(key, "") for key in _FIELDS}
        body["prev_hash"] = record.get("prev_hash", "")
        if _digest(body) != record.get("hash"):
            return False, count, f"línea {number}: hash no coincide (editado)"
        prev = record["hash"]
        count += 1
    return True, count, ""
