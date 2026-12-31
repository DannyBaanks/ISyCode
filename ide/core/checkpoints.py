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

Un proyecto grande tambien se deshace: lo que Git ya guarda no se copia, lo
que no cambio no se vuelve a leer y lo que no cabe se vigila (si el turno lo
toca, ese checkpoint queda incompleto y lo dice). Lo que la persona guardo en
el editor durante el turno es suyo: deshacer no lo toca.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import os
import secrets
import stat
import subprocess
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from core.sensitive_paths import has_sensitive_path_part, is_sensitive_path_name

# Limites exactos.
MAX_SCAN_FILES = 20_000          # archivos regulares vistos por escaneo
MAX_FILE_BYTES = 2 * 1024 * 1024         # por archivo capturado (2 MiB)
MAX_BINARY_BYTES = 512 * 1024            # binario mayor: excluido vigilado
MAX_SNAPSHOT_BYTES = 256 * 1024 * 1024   # copia que no esta en Git; lo demas se vigila
MAX_CHECKPOINTS = 50                     # retencion por workspace
MAX_STORE_BYTES = 256 * 1024 * 1024      # historia por workspace, sin contar esa copia
DIFF_MAX_CHARS = 20_000

EXCLUDED_DIRS = frozenset({".git", ".isycode-ide", ".isycode", "__pycache__",
                           ".zig-cache", "node_modules", ".venv", "target",
                           "dist", "build"})
GENESIS = "0" * 64
_LOCK = threading.Lock()
_ACTIVE: dict[str, "TurnCapture"] = {}   # turnos abiertos: sus copias no se limpian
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


def local_time(stamp: str) -> str:
    """La hora de la persona, no la de Londres."""
    try:
        return datetime.fromisoformat(stamp).astimezone().strftime("%d/%m/%Y %H:%M")
    except (TypeError, ValueError):
        return str(stamp or "")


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
            return False, count, f"línea {number}: JSON inválido"
        if record.get("prev_hash") != prev:
            return False, count, f"línea {number}: prev_hash no encadena"
        body = {k: record[k] for k in _RECEIPT_FIELDS if k in record}
        body["prev_hash"] = record.get("prev_hash", "")
        if _digest(body) != record.get("hash"):
            return False, count, f"línea {number}: hash no coincide (editado)"
        prev, count = record["hash"], count + 1
    return True, count, ""


# --- escaneo ---------------------------------------------------------------

@dataclass
class _Scan:
    files: dict = field(default_factory=dict)      # rel -> {hash,size,mode}
    excluded: dict = field(default_factory=dict)   # rel -> firma vigilada
    git: dict = field(default_factory=dict)        # rel -> sha1 que Git ya guarda
    reasons: list = field(default_factory=list)    # incompletitud (parcial)


def _git(workspace: Path, *args: str) -> bytes:
    """Git de solo lectura: sin hooks, sin monitor, sin red."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0")
    try:
        done = subprocess.run(["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", *args],
                              cwd=workspace, env=env, capture_output=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return b""
    return done.stdout if done.returncode == 0 else b""


def _git_blobs(workspace: Path) -> set[str]:
    """Los contenidos que el indice de Git ya guarda, por su sha1."""
    found = set()
    for row in _git(workspace, "ls-files", "-s", "-z").split(b"\0"):
        parts = row.split(b"\t", 1)[0].split()
        if len(parts) == 3 and len(parts[1]) == 40 and parts[0].startswith(b"100"):
            found.add(parts[1].decode())
    return found


def _index_path(workspace) -> Path:
    return store_dir(workspace) / "index"


def _load_index(workspace) -> dict:
    """rel -> [size, mtime, ctime, inode, sha256, sha1]: lo que no cambio no se relee."""
    try:
        rows = json.loads(_index_path(workspace).read_text(encoding="utf-8"))
        return rows if isinstance(rows, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_index(workspace, rows: dict) -> None:
    path = _index_path(workspace)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp-" + secrets.token_hex(4))
        tmp.write_text(json.dumps(rows), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass        # solo cuesta releer la proxima vez


def _scan(workspace: Path, *, store_blobs: bool) -> _Scan:
    scan = _Scan()
    known, index = _load_index(workspace), {}
    in_git = _git_blobs(workspace)
    # Un archivo tocado hace un instante puede volver a cambiar con la misma fecha.
    settled = time.time_ns() - 2_000_000_000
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
            stamp = [info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_ino]
            row, data = known.get(rel), None
            fresh = not (isinstance(row, list) and len(row) == 6 and row[:4] == stamp)
            stored = not fresh and (row[5] in in_git or _blob_path(workspace, row[4]).is_file())
            if fresh or (store_blobs and not stored):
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
                row = [*stamp, _sha256(data),
                       hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()]
            digest, sha1 = row[4], row[5]
            if sha1 in in_git:
                scan.git[rel] = sha1
            else:
                total += info.st_size
                if total > MAX_SNAPSHOT_BYTES:
                    scan.excluded[rel] = f"over-limit:{info.st_size}:{info.st_mtime_ns}"
                    continue
                if store_blobs and data is not None:
                    try:
                        _store_blob(workspace, digest, data)
                    except OSError:
                        scan.reasons.append(f"blob-store-failed:{rel}")
            scan.files[rel] = {"hash": digest, "size": info.st_size, "mode": mode}
            if info.st_ctime_ns < settled:
                index[rel] = row
    if index != known:
        _save_index(workspace, index)
    return scan


def _keep_from_git(workspace: Path, digest: str, sha1: str) -> bool:
    """Trae de Git a la historia el contenido de un archivo que el turno cambio."""
    if _blob_path(workspace, digest).is_file():
        return True
    data = _git(workspace, "cat-file", "blob", sha1) if sha1 else b""
    if _sha256(data) != digest:
        return False
    _store_blob(workspace, digest, data)
    return True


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
    git_before: dict = field(default_factory=dict)
    by_person: dict = field(default_factory=dict)  # rel -> sha256 que guardo en el editor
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
        turn.git_before = scan.git
        turn.reasons.extend(scan.reasons)
    except Exception as exc:  # captura jamas tumba el turno
        turn.reasons.append(f"capture-failed:{type(exc).__name__}")
    _ACTIVE[turn.checkpoint_id] = turn
    return turn


def note_person_edit(turn, path) -> None:
    """La persona guardo este archivo en el editor mientras el agente trabajaba."""
    if turn is None:
        return
    try:
        target = Path(path).resolve()
        rel = target.relative_to(turn.workspace).as_posix()
        turn.by_person[rel] = _sha256(target.read_bytes())
    except (OSError, ValueError):
        pass


def mark_overlapped(turn) -> None:
    if turn is not None and "overlap-same-workspace" not in turn.reasons:
        turn.reasons.append("overlap-same-workspace")


def _checkpoint_path(workspace, checkpoint_id: str) -> Path:
    if not checkpoint_id or Path(checkpoint_id).name != checkpoint_id:
        raise CheckpointError("id de checkpoint inválido")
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
        raise CheckpointError(f"checkpoint inválido: {checkpoint_id}")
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
    try:
        return _finish(turn)
    finally:
        _ACTIVE.pop(turn.checkpoint_id, None)


def _finish(turn: TurnCapture) -> dict | None:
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
        entry = {"path": rel, "kind": kind, "before": before, "after": after}
        if rel in turn.by_person:
            entry["by"] = "you" if after and after["hash"] == turn.by_person[rel] else "both"
        for side, sources in ((before, turn.git_before), (after, scan.git)):
            if side and not _keep_from_git(ws, side["hash"], sources.get(rel, "")):
                reasons.append(f"blob-store-failed:{rel}")
        files.append(entry)
    if not files and not reasons:
        return None
    record = {
        "id": turn.checkpoint_id, "started": turn.started,
        "finished": _now(), "session": turn.session,
        "provider": turn.provider, "model": turn.model,
        "title": local_time(turn.started) + (f" · {turn.model}" if turn.model else ""),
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
    _prune(ws, keep_id=record["id"], current=scan.files)
    return load_checkpoint(ws, record["id"])


def _hashes(record: dict) -> dict[str, int]:
    return {meta["hash"]: int(meta.get("size") or 0)
            for entry in record.get("files", []) for side in ("before", "after")
            if (meta := entry.get(side)) and meta.get("hash")}


def _prune(workspace, keep_id="", current=None) -> None:
    """Quita los checkpoints mas viejos que no caben y las copias que nadie usa.

    La copia del estado actual (``current``) no cuenta como historia: si contara,
    un proyecto mediano borraria sus checkpoints en cada turno.
    """
    records = list_checkpoints(workspace)  # newest first
    while records:
        history: dict[str, int] = {}
        for record in records:
            history.update(_hashes(record))
        if len(records) <= MAX_CHECKPOINTS and sum(history.values()) <= MAX_STORE_BYTES:
            break
        victim = next((r for r in reversed(records) if r["id"] != keep_id), None)
        if victim is None:
            break
        try:
            _checkpoint_path(workspace, victim["id"]).unlink()
        except OSError:
            break
        records.remove(victim)
    used = {digest for record in records for digest in _hashes(record)}
    used.update(meta["hash"] for meta in (current or {}).values())
    for turn in list(_ACTIVE.values()):
        if turn.workspace == Path(workspace).resolve():
            used.update(meta["hash"] for meta in turn.before.values())
    blobs = store_dir(workspace) / "blobs"
    if blobs.is_dir():
        for path in blobs.rglob("*"):
            if path.is_file() and path.name not in used:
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


def restorable(record: dict) -> list[dict]:
    """Lo que cambio el agente. Lo que la persona guardo en el editor se queda como esta."""
    return [entry for entry in record.get("files", []) if not entry.get("by")]


_REASONS = {
    "overlap-same-workspace": "dos conversaciones trabajaron a la vez en esta carpeta",
    "scan-limit": "la carpeta tiene demasiados archivos",
    "snapshot-limit": "la carpeta pesa demasiado",
    "excluded-changed": "cambió un archivo que no se guarda (muy grande, binario o enlace)",
    "unreadable": "no se pudo leer un archivo", "changed-during-scan": "un archivo cambió mientras se guardaba",
    "blob-store-failed": "no se pudo guardar una copia", "capture-failed": "no se pudo guardar el estado inicial",
    "finish-scan-failed": "no se pudo guardar el estado final",
}


def explain(reasons) -> str:
    """Por que un checkpoint no se puede deshacer, en palabras."""
    found: dict[str, list[str]] = {}
    for reason in reasons or ():
        code, _sep, detail = str(reason).partition(":")
        code = code.partition(">")[0]
        found.setdefault(_REASONS.get(code, code), []).extend([detail] if detail else [])
    return "; ".join(text + (": " + ", ".join(names[:3]) + (f" y {len(names) - 3} más" if len(names) > 3 else "")
                             if names else "") for text, names in found.items()) or "falta información"


def _apply_side(workspace, record, side: str) -> None:
    for entry in restorable(record):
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
                       detail="sin aprobación explicita")
        raise CheckpointError("Hace falta tu aprobación.")
    want_state = "applied" if action == "undo" else "undone"
    expect_side = "after" if action == "undo" else "before"
    apply_side = "before" if action == "undo" else "after"
    def deny(result, message):
        append_receipt(ws, action=action, checkpoint=checkpoint_id,
                       session=record.get("session", ""), result=result,
                       files=len(record.get("files", [])), detail=message)
        raise CheckpointError(message)
    if record.get("completeness") != "complete":
        deny("reject", "Este checkpoint está incompleto y no se puede deshacer: "
             + explain(record.get("reasons")) + ".")
    if record.get("state") != want_state:
        deny("reject", "Este turno ya está deshecho." if action == "undo" else "Este turno no está deshecho.")
    # Pre-verificacion total ANTES de tocar nada (conflicto = cero escrituras).
    if not restorable(record):
        deny("reject", "Los cambios de este turno los guardaste tú en el editor: no hay nada del agente que deshacer.")
    for entry in restorable(record):
        target = _safe_target(ws, entry["path"])
        if _current_meta(target) != entry.get(expect_side):
            deny("conflict", f"Hay un conflicto: {entry['path']} cambió después "
                 "del turno. No se tocó nada.")
        meta = entry.get(apply_side)
        if meta is not None:
            try:
                _read_blob(ws, meta["hash"])
            except (OSError, CheckpointError):
                deny("reject", f"Falta la copia guardada de {entry['path']}. No se tocó nada.")
    try:
        _apply_side(ws, record, apply_side)
    except OSError as exc:
        try:  # rollback best-effort al lado esperado
            _apply_side(ws, record, expect_side)
        except Exception:
            pass
        deny("conflict", f"No se pudo escribir ({exc}); los archivos volvieron a como estaban.")
    for entry in restorable(record):
        if _current_meta(_safe_target(ws, entry["path"])) != entry.get(apply_side):
            deny("conflict", f"{entry['path']} no quedó como se esperaba; revísalo.")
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
