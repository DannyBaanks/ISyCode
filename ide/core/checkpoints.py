"""Checkpoint timeline por turno: undo/redo de archivos del workspace.

Antes de que arranque el worker se captura un manifiesto (hash+size+mode)
y los blobs content-addressed de los archivos capturables; al terminar el
turno se compara y solo se guarda el checkpoint de archivos creados,
modificados o borrados. Undo/redo son fail-closed: solo aplican si el
estado actual coincide EXACTO (hash+mode, o ausencia) con el lado esperado
en TODOS los archivos; un cambio manual posterior es conflicto y no se
toca nada. Cada create/undo/redo/conflict/reject deja recibo hash-chain
sin contenido ni prompt en claro (solo hash+longitud).

Alcance honesto: solo archivos capturados del workspace. NO deshace red,
GitHub, bases de datos, procesos ni efectos externos, ni archivos
excluidos (sensibles, .git, generados, symlinks, binarios/grandes).
"""
from __future__ import annotations

import difflib
import hashlib
import json
import os
import secrets
import stat
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from core.sensitive_paths import has_sensitive_path_part, is_sensitive_path_name

# Limites exactos (documentados en docs/checkpoints-ide.md).
MAX_SCAN_FILES = 20_000          # archivos regulares vistos por escaneo
MAX_FILE_BYTES = 2 * 1024 * 1024         # por archivo capturado (2 MiB)
MAX_BINARY_BYTES = 512 * 1024            # binario mayor: excluido vigilado
MAX_SNAPSHOT_BYTES = 64 * 1024 * 1024    # suma capturada por turno (64 MiB)
MAX_CHECKPOINTS = 50                     # retencion por workspace
MAX_STORE_BYTES = 256 * 1024 * 1024      # blobs+metadata por workspace
DIFF_MAX_CHARS = 20_000

EXCLUDED_DIRS = frozenset({".git", ".isycode-ide", ".isycode", "__pycache__",
                           ".zig-cache", "node_modules", ".venv", "target",
                           "dist", "build"})
GENESIS = "0" * 64
_LOCK = threading.Lock()
_RECEIPT_FIELDS = ("ts", "action", "checkpoint", "session", "result",
                   "files", "detail", "prompt_hash", "prompt_len")


class CheckpointError(Exception):
    """Undo/redo denegado o checkpoint invalido; nada se toco."""


def store_dir(workspace) -> Path:
    return Path(workspace) / ".isycode-ide" / "checkpoints"


def receipts_path(workspace) -> Path:
    return Path(workspace) / ".isycode-ide" / "checkpoint-receipts.jsonl"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _blob_path(workspace, digest: str) -> Path:
    return store_dir(workspace) / "blobs" / digest[:2] / digest


def _store_blob(workspace, digest: str, data: bytes) -> None:
    path = _blob_path(workspace, digest)
    if path.is_file() and path.stat().st_size == len(data):
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp-" + secrets.token_hex(4))
    tmp.write_bytes(data)
    os.replace(tmp, path)


def _read_blob(workspace, digest: str) -> bytes:
    data = _blob_path(workspace, digest).read_bytes()
    if _sha256(data) != digest:
        raise CheckpointError(f"blob corrupto o alterado: {digest[:12]}")
    return data


# --- recibos hash-chain (patron compact_receipts) -------------------------

def _digest(record: dict) -> str:
    canonical = json.dumps(record, sort_keys=True, ensure_ascii=False,
                           separators=(",", ":"))
    return _sha256(canonical.encode("utf-8"))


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


def append_receipt(workspace, *, action, checkpoint="", session="",
                   result="", files=0, detail="", prompt_hash="",
                   prompt_len=0) -> dict:
    path = receipts_path(workspace)
    record = {"ts": _now(), "action": str(action)[:20],
              "checkpoint": str(checkpoint)[:80], "session": str(session)[:80],
              "result": str(result)[:40], "files": int(files or 0),
              "detail": " ".join(str(detail).split())[:200],
              "prompt_hash": str(prompt_hash)[:64],
              "prompt_len": int(prompt_len or 0)}
    with _LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        record["prev_hash"] = _last_hash(path)
        record["hash"] = _digest(record)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def verify_receipt_chain(workspace) -> tuple[bool, int, str]:
    path = receipts_path(workspace)
    if not path.exists():
        return True, 0, ""
    prev, count = GENESIS, 0
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except ValueError:
            return False, count, f"linea {number}: JSON invalido"
        if record.get("prev_hash") != prev:
            return False, count, f"linea {number}: prev_hash no encadena"
        body = {k: record[k] for k in _RECEIPT_FIELDS if k in record}
        body["prev_hash"] = record.get("prev_hash", "")
        if _digest(body) != record.get("hash"):
            return False, count, f"linea {number}: hash no coincide (editado)"
        prev, count = record["hash"], count + 1
    return True, count, ""


# --- escaneo ---------------------------------------------------------------

@dataclass
class _Scan:
    files: dict = field(default_factory=dict)      # rel -> {hash,size,mode}
    excluded: dict = field(default_factory=dict)   # rel -> firma vigilada
    reasons: list = field(default_factory=list)    # incompletitud (parcial)


def _scan(workspace: Path, *, store_blobs: bool) -> _Scan:
    scan = _Scan()
    total = 0
    seen = 0
    for root, dirs, names in os.walk(workspace, followlinks=False):
        root_path = Path(root)
        rel_root = root_path.relative_to(workspace)
        keep = []
        for name in sorted(dirs):
            child = root_path / name
            rel = (rel_root / name).as_posix()
            if name in EXCLUDED_DIRS or is_sensitive_path_name(name):
                continue
            if child.is_symlink():
                scan.excluded[rel] = "symlink:" + _sha256(
                    os.readlink(child).encode("utf-8", "surrogateescape"))
                continue
            keep.append(name)
        dirs[:] = keep
        for name in sorted(names):
            rel = (rel_root / name).as_posix() if str(rel_root) != "." else name
            if has_sensitive_path_part(rel):
                continue
            path = root_path / name
            seen += 1
            if seen > MAX_SCAN_FILES:
                scan.reasons.append(f"scan-limit>{MAX_SCAN_FILES}")
                return scan
            try:
                info = path.lstat()
            except OSError:
                scan.reasons.append(f"unreadable:{rel}")
                continue
            if stat.S_ISLNK(info.st_mode):
                try:
                    target = os.readlink(path)
                except OSError:
                    target = ""
                scan.excluded[rel] = "symlink:" + _sha256(
                    target.encode("utf-8", "surrogateescape"))
                continue
            if not stat.S_ISREG(info.st_mode):
                continue
            mode = stat.S_IMODE(info.st_mode)
            if info.st_size > MAX_FILE_BYTES:
                scan.excluded[rel] = f"large:{info.st_size}:{info.st_mtime_ns}"
                continue
            try:
                data = path.read_bytes()
            except OSError:
                scan.reasons.append(f"unreadable:{rel}")
                continue
            if len(data) != info.st_size:
                scan.reasons.append(f"changed-during-scan:{rel}")
                continue
            if len(data) > MAX_BINARY_BYTES and b"\x00" in data[:8192]:
                scan.excluded[rel] = f"binary:{info.st_size}:{info.st_mtime_ns}"
                continue
            total += len(data)
            if total > MAX_SNAPSHOT_BYTES:
                scan.reasons.append(f"snapshot-limit>{MAX_SNAPSHOT_BYTES}")
                return scan
            digest = _sha256(data)
            scan.files[rel] = {"hash": digest, "size": len(data), "mode": mode}
            if store_blobs:
                try:
                    _store_blob(workspace, digest, data)
                except OSError:
                    scan.reasons.append(f"blob-store-failed:{rel}")
    return scan


# --- turno -----------------------------------------------------------------

@dataclass
class TurnCapture:
    workspace: Path
    checkpoint_id: str
    started: str
    session: str = ""
    provider: str = ""
    model: str = ""
    prompt_hash: str = ""
    prompt_len: int = 0
    before: dict = field(default_factory=dict)
    excluded_before: dict = field(default_factory=dict)
    reasons: list = field(default_factory=list)

    @property
    def complete(self) -> bool:
        return not self.reasons


def begin_turn(workspace, session="", prompt="", provider="", model="",
               overlapped=False) -> TurnCapture:
    """Captura manifiesto+blobs ANTES de worker.start(). Nunca bloquea el
    turno: si algo excede, el checkpoint nace PARTIAL y undo se deniega."""
    ws = Path(workspace).resolve()
    raw = str(prompt or "")
    turn = TurnCapture(
        workspace=ws,
        checkpoint_id=datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
        + "-" + secrets.token_hex(4),
        started=_now(), session=str(session or "")[:80],
        provider=str(provider or "")[:80], model=str(model or "")[:120],
        prompt_hash=_sha256(raw.encode("utf-8")) if raw else "",
        prompt_len=len(raw))
    if overlapped:
        turn.reasons.append("overlap-same-workspace")
    try:
        scan = _scan(ws, store_blobs=True)
        turn.before, turn.excluded_before = scan.files, scan.excluded
        turn.reasons.extend(scan.reasons)
    except Exception as exc:  # captura jamas tumba el turno
        turn.reasons.append(f"capture-failed:{type(exc).__name__}")
    return turn


def mark_overlapped(turn) -> None:
    if turn is not None and "overlap-same-workspace" not in turn.reasons:
        turn.reasons.append("overlap-same-workspace")


def _checkpoint_path(workspace, checkpoint_id: str) -> Path:
    if not checkpoint_id or Path(checkpoint_id).name != checkpoint_id:
        raise CheckpointError("id de checkpoint invalido")
    return store_dir(workspace) / (checkpoint_id + ".json")


def _save(workspace, record: dict) -> None:
    path = _checkpoint_path(workspace, record["id"])
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp-" + secrets.token_hex(4))
    tmp.write_text(json.dumps(record, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    os.replace(tmp, path)


def load_checkpoint(workspace, checkpoint_id: str) -> dict:
    path = _checkpoint_path(Path(workspace).resolve(), checkpoint_id)
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CheckpointError(f"checkpoint no legible: {checkpoint_id}") from exc
    if not isinstance(record, dict) or record.get("id") != checkpoint_id:
        raise CheckpointError(f"checkpoint invalido: {checkpoint_id}")
    return record


def list_checkpoints(workspace) -> list[dict]:
    folder = store_dir(Path(workspace).resolve())
    records = []
    if folder.is_dir():
        for path in folder.glob("*.json"):
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(record, dict) and record.get("id"):
                records.append(record)
    records.sort(key=lambda r: (r.get("finished") or r.get("started") or "",
                                r.get("id") or ""), reverse=True)
    return records


def finish_turn(turn: TurnCapture) -> dict | None:
    """Compara contra el manifiesto inicial y guarda solo lo cambiado.
    None = turno sin cambios capturados y captura completa."""
    ws = turn.workspace
    reasons = list(turn.reasons)
    try:
        scan = _scan(ws, store_blobs=True)
        reasons.extend(r for r in scan.reasons if r not in reasons)
    except Exception as exc:
        scan = _Scan()
        reasons.append(f"finish-scan-failed:{type(exc).__name__}")
    for rel in sorted(set(turn.excluded_before) | set(scan.excluded)):
        if turn.excluded_before.get(rel) != scan.excluded.get(rel):
            reasons.append(f"excluded-changed:{rel}")
    files = []
    for rel in sorted(set(turn.before) | set(scan.files)):
        before, after = turn.before.get(rel), scan.files.get(rel)
        if before == after:
            continue
        kind = ("created" if before is None else
                "deleted" if after is None else "modified")
        files.append({"path": rel, "kind": kind,
                      "before": before, "after": after})
    if not files and not reasons:
        return None
    record = {
        "id": turn.checkpoint_id, "started": turn.started,
        "finished": _now(), "session": turn.session,
        "provider": turn.provider, "model": turn.model,
        "title": f"{turn.started[:16].replace('T', ' ')} UTC"
                 + (f" · {turn.model}" if turn.model else ""),
        "prompt_hash": turn.prompt_hash, "prompt_len": turn.prompt_len,
        "completeness": "partial" if reasons else "complete",
        "reasons": reasons[:50], "state": "applied", "files": files,
    }
    _save(ws, record)
    append_receipt(ws, action="create", checkpoint=record["id"],
                   session=turn.session,
                   result=record["completeness"], files=len(files),
                   detail=";".join(reasons[:5]),
                   prompt_hash=turn.prompt_hash, prompt_len=turn.prompt_len)
    _prune(ws, keep_id=record["id"])
    return load_checkpoint(ws, record["id"])


def _store_bytes(workspace) -> int:
    total = 0
    folder = store_dir(workspace)
    if folder.is_dir():
        for path in folder.rglob("*"):
            if path.is_file() and not path.is_symlink():
                try:
                    total += path.stat().st_size
                except OSError:
                    pass
    return total


def _prune(workspace, keep_id="") -> None:
    records = list_checkpoints(workspace)  # newest first
    removed = False
    while len(records) > MAX_CHECKPOINTS or _store_bytes(workspace) > MAX_STORE_BYTES:
        victim = next((r for r in reversed(records) if r["id"] != keep_id), None)
        if victim is None:
            break
        try:
            _checkpoint_path(workspace, victim["id"]).unlink()
        except OSError:
            break
        records.remove(victim)
        removed = True
    if not removed:
        return
    referenced = set()
    for record in records:
        for entry in record.get("files", []):
            for side in ("before", "after"):
                meta = entry.get(side)
                if meta and meta.get("hash"):
                    referenced.add(meta["hash"])
    blobs = store_dir(workspace) / "blobs"
    if blobs.is_dir():
        for path in blobs.rglob("*"):
            if path.is_file() and path.name not in referenced:
                try:
                    path.unlink()
                except OSError:
                    pass


# --- undo / redo fail-closed ------------------------------------------------

def _safe_target(workspace: Path, rel: str) -> Path:
    pure = PurePosixPath(rel)
    if (pure.is_absolute() or ".." in pure.parts or not pure.parts
            or has_sensitive_path_part(rel)
            or any(part in EXCLUDED_DIRS for part in pure.parts)):
        raise CheckpointError(f"ruta no restaurable: {rel}")
    target = workspace.joinpath(*pure.parts)
    parent = target.parent
    while parent != workspace:
        if parent.is_symlink():
            raise CheckpointError(f"symlink en la ruta, no se toca: {rel}")
        if parent.parent == parent:
            break
        parent = parent.parent
    return target


def _current_meta(target: Path):
    try:
        info = target.lstat()
    except OSError:
        return None
    if not stat.S_ISREG(info.st_mode):
        return {"hash": "", "size": -1, "mode": -1}  # nunca coincide
    try:
        data = target.read_bytes()
    except OSError:
        return {"hash": "", "size": -1, "mode": -1}
    return {"hash": _sha256(data), "size": len(data),
            "mode": stat.S_IMODE(info.st_mode)}


def _apply_side(workspace, record, side: str) -> None:
    for entry in record["files"]:
        target = _safe_target(workspace, entry["path"])
        meta = entry.get(side)
        if meta is None:
            if target.exists() or target.is_symlink():
                target.unlink()
            continue
        data = _read_blob(workspace, meta["hash"])
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".isyckpt-" + secrets.token_hex(4))
        try:
            tmp.write_bytes(data)
            os.chmod(tmp, int(meta.get("mode") or 0o644))
            os.replace(tmp, target)
        finally:
            if tmp.exists():
                tmp.unlink()


def _transition(workspace, checkpoint_id, *, action, approved):
    ws = Path(workspace).resolve()
    record = load_checkpoint(ws, checkpoint_id)
    if not approved:
        append_receipt(ws, action=action, checkpoint=checkpoint_id,
                       session=record.get("session", ""), result="reject",
                       files=len(record.get("files", [])),
                       detail="sin aprobacion explicita")
        raise CheckpointError("undo/redo requiere aprobacion explicita")
    want_state = "applied" if action == "undo" else "undone"
    expect_side = "after" if action == "undo" else "before"
    apply_side = "before" if action == "undo" else "after"
    def deny(result, message):
        append_receipt(ws, action=action, checkpoint=checkpoint_id,
                       session=record.get("session", ""), result=result,
                       files=len(record.get("files", [])), detail=message)
        raise CheckpointError(message)
    if record.get("completeness") != "complete":
        deny("reject", "checkpoint PARTIAL/UNAVAILABLE: "
             + "; ".join(record.get("reasons") or ["incompleto"]))
    if record.get("state") != want_state:
        deny("reject", f"estado {record.get('state')}: no se puede {action}")
    # Pre-verificacion total ANTES de tocar nada (conflicto = cero escrituras).
    for entry in record["files"]:
        target = _safe_target(ws, entry["path"])
        if _current_meta(target) != entry.get(expect_side):
            deny("conflict", f"conflicto: {entry['path']} cambio despues "
                 f"del turno; no se toco nada")
        meta = entry.get(apply_side)
        if meta is not None:
            try:
                _read_blob(ws, meta["hash"])
            except (OSError, CheckpointError) as exc:
                deny("reject", f"blob no disponible para {entry['path']}: {exc}")
    try:
        _apply_side(ws, record, apply_side)
    except OSError as exc:
        try:  # rollback best-effort al lado esperado
            _apply_side(ws, record, expect_side)
        except Exception:
            pass
        deny("conflict", f"fallo aplicando {action}: {exc}")
    for entry in record["files"]:
        if _current_meta(_safe_target(ws, entry["path"])) != entry.get(apply_side):
            deny("conflict", f"verificacion post-{action} fallo: {entry['path']}")
    record["state"] = "undone" if action == "undo" else "applied"
    record[action + "_at"] = _now()
    _save(ws, record)
    append_receipt(ws, action=action, checkpoint=checkpoint_id,
                   session=record.get("session", ""), result="ok",
                   files=len(record["files"]))
    return record


def undo(workspace, checkpoint_id, approved=True) -> dict:
    return _transition(workspace, checkpoint_id, action="undo",
                       approved=approved)


def redo(workspace, checkpoint_id, approved=True) -> dict:
    return _transition(workspace, checkpoint_id, action="redo",
                       approved=approved)


def diff_preview(workspace, checkpoint_id, max_chars=DIFF_MAX_CHARS) -> str:
    ws = Path(workspace).resolve()
    record = load_checkpoint(ws, checkpoint_id)
    chunks = []
    for entry in record.get("files", []):
        texts = {}
        binary = False
        for side in ("before", "after"):
            meta = entry.get(side)
            if meta is None:
                texts[side] = ""
                continue
            try:
                data = _read_blob(ws, meta["hash"])
            except (OSError, CheckpointError):
                texts[side] = "<blob no disponible>\n"
                continue
            if b"\x00" in data[:8192]:
                binary = True
            texts[side] = data.decode("utf-8", "replace")
        if binary:
            chunks.append(f"--- {entry['path']} ({entry['kind']}, binario) "
                          f"{entry.get('before')} -> {entry.get('after')}")
            continue
        diff = difflib.unified_diff(
            texts["before"].splitlines(keepends=True),
            texts["after"].splitlines(keepends=True),
            fromfile=f"a/{entry['path']}", tofile=f"b/{entry['path']}")
        chunks.append("".join(diff) or f"--- {entry['path']} (solo mode)\n")
    text = "\n".join(chunks) if chunks else "(sin archivos capturados)"
    if len(text) > max_chars:
        text = text[:max_chars] + f"\n... [diff truncado a {max_chars} caracteres]"
    return text
