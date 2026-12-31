"""Recibos de subagentes: JSONL append-only con hash-chain.

Sin tarea ni resultado en claro: viajan como hash+longitud. El recibo prueba
quién lanzó a quién, con qué proveedor/modelo, aprobación, límites, uso y
estado final; no guarda prompts, secretos ni salida del hijo.
"""
from __future__ import annotations

import hashlib
import json
import threading
from datetime import datetime, timezone
from pathlib import Path

_LOCK = threading.Lock()
GENESIS = "0" * 64
_FIELDS = ("ts", "action", "child", "parent", "provider", "model", "mode",
           "approval", "result", "detail", "task_hash", "task_len",
           "result_hash", "result_len", "max_steps", "timeout_s",
           "token_budget", "usd_budget", "input_tokens", "output_tokens",
           "unknown_requests", "cost_usd")


def receipts_path(workspace) -> Path:
    return Path(workspace) / ".isycode-ide" / "subagent-receipts.jsonl"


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


def _float(value) -> float:
    return float(value) if type(value) in (int, float) and value >= 0 else 0.0


def append_receipt(workspace, *, action, child="", parent="", provider="",
                   model="", mode="", approval="", result="", detail="",
                   task="", result_text="", max_steps=0, timeout_s=0,
                   token_budget=0, usd_budget=0.0, input_tokens=0,
                   output_tokens=0, unknown_requests=0, cost_usd=0.0) -> dict:
    path = receipts_path(workspace)
    task_hash, task_len = fingerprint(task)
    result_hash, result_len = fingerprint(result_text)
    record = {
        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "action": str(action)[:40], "child": str(child)[:80],
        "parent": str(parent)[:120], "provider": str(provider)[:80],
        "model": str(model)[:200], "mode": str(mode)[:20],
        "approval": str(approval)[:40], "result": str(result)[:40],
        "detail": " ".join(str(detail).split())[:300],
        "task_hash": task_hash, "task_len": task_len,
        "result_hash": result_hash, "result_len": result_len,
        "max_steps": _int(max_steps), "timeout_s": _int(timeout_s),
        "token_budget": _int(token_budget), "usd_budget": _float(usd_budget),
        "input_tokens": _int(input_tokens), "output_tokens": _int(output_tokens),
        "unknown_requests": _int(unknown_requests), "cost_usd": _float(cost_usd),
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
