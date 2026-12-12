"""What one Flow turn changed, recorded before each change so the turn can be undone.

The journal lives in private app state, outside the checkout. The first time a
turn touches a path it stores the exact preimage (bytes and permission bits, or
"absent"); every later change of that path only updates the hash the turn left.
Undo is not done here: ``WorkspaceWriteOwner`` restores through Authority,
IsySentinel, the effect ledger and the journal (``workspace.turn.undo``).

A full journal refuses the capture. Callers then keep the change from landing
quietly: a command's changes stay staged and nothing is promoted.

Work a turn starts keeps recording into that turn after it ends: the turn is
pinned in a ContextVar, which tasks and threads started inside it inherit, so a
background command that finishes later is still undone with the turn that
launched it. Once that turn is undone, late changes are refused and stay staged.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import stat
import threading
import time
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from isycode.workspace_setup import state_root

TURN_ID = re.compile(r"turn_[0-9]{13}_[0-9a-f]{8}")
SHA256 = re.compile(r"[0-9a-f]{64}")
MAX_TURN_PREIMAGE_BYTES = 256 * 1024 * 1024
MAX_TURN_PATHS = 4000
MAX_KEPT_TURNS = 20
VERIFIED_EFFECT_PROVENANCE = "verified-effect-v1"

_LOCK = threading.Lock()
_ACTIVE: dict[tuple[str, str], "TurnJournal"] = {}
_PINNED: ContextVar["TurnJournal | None"] = ContextVar("isycode_flow_turn", default=None)


class TurnJournalFull(ValueError):
    """The turn cannot record another preimage within its budget; nothing changes."""


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _root_key(root: Path) -> str:
    return str(Path(root).resolve())


def _private_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink() or not path.is_dir():
        raise OSError("turn journal directory is unsafe")
    if os.name == "posix":
        path.chmod(0o700)
    return path


def _write_private(path: Path, payload: bytes) -> None:
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    descriptor = os.open(temporary, flags, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


class TurnJournal:
    """Preimages and final hashes of the paths one turn changed."""

    def __init__(self, root: Path, turn_id: str, directory: Path, *, scope: str = "") -> None:
        self.root = Path(root).resolve()
        self.turn_id = turn_id
        self.directory = directory
        self.scope = str(scope or "")
        self.entries: dict[str, dict[str, Any]] = {}
        self.uncovered: list[dict[str, str]] = []
        self.preimage_bytes = 0
        self.started_at = 0.0
        self.finished = False
        self.undone = False

    # -- lifecycle -----------------------------------------------------
    @staticmethod
    def base_directory(root: Path, base: Path | None = None) -> Path:
        key = _sha(_root_key(root).encode("utf-8"))[:32]
        return Path(base or (state_root() / "turns")).expanduser() / key

    @classmethod
    def begin(cls, root: Path, *, base: Path | None = None, scope: str = "") -> "TurnJournal":
        """Start recording a turn of ``root`` (isolated per conversation scope)."""
        turn_id = f"turn_{int(time.time() * 1000):013d}_{secrets.token_hex(4)}"
        directory = _private_dir(cls.base_directory(root, base) / turn_id)
        scope_key = str(scope or "")
        journal = cls(root, turn_id, directory, scope=scope_key)
        journal.started_at = time.time()
        journal._save()
        active_key = (_root_key(root), scope_key)
        with _LOCK:
            previous = _ACTIVE.get(active_key)
            _ACTIVE[active_key] = journal
        if previous is not None and previous is not journal:
            previous._close()
        journal._prune()
        return journal

    @classmethod
    def active(cls, root: Path, *, scope: str | None = None) -> "TurnJournal | None":
        """Use the pinned turn or an unambiguous owner, never another requested scope."""
        pinned = _PINNED.get()
        if (pinned is not None and pinned.root == Path(root).resolve()
                and (scope is None or pinned.scope == scope)):
            return pinned
        rk = _root_key(root)
        with _LOCK:
            if scope is not None:
                return _ACTIVE.get((rk, str(scope)))
            matches = [turn for (key, _), turn in _ACTIVE.items() if key == rk]
            if len(matches) > 1:
                raise ValueError("multiple Flow turns are recording this workspace")
            return matches[0] if matches else None

    @classmethod
    def running(cls, root: Path, *, scope: str | None = None) -> "TurnJournal | None":
        """The open turn of ``root`` in this process (scoped to one lane when provided)."""
        rk = _root_key(root)
        with _LOCK:
            if scope is None:
                global_match = _ACTIVE.get((rk, ""))
                if global_match is not None:
                    return global_match
                return next((j for (r, _), j in _ACTIVE.items() if r == rk), None)
            scoped = _ACTIVE.get((rk, str(scope)))
            if scoped is not None:
                return scoped
            return _ACTIVE.get((rk, ""))

    def pin(self):
        """Record work started from this context into this turn; returns the reset token."""
        return _PINNED.set(self)

    @staticmethod
    def unpin(token) -> None:
        _PINNED.reset(token)

    @classmethod
    def load(cls, root: Path, turn_id: str, *, base: Path | None = None) -> "TurnJournal":
        if not isinstance(turn_id, str) or not TURN_ID.fullmatch(turn_id):
            raise ValueError("invalid turn id")
        directory = cls.base_directory(root, base) / turn_id
        manifest = directory / "manifest.json"
        info = manifest.lstat()
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("turn manifest is not a regular file")
        data = json.loads(manifest.read_text(encoding="utf-8"))
        if (not isinstance(data, dict) or data.get("turn_id") != turn_id
                or data.get("root") != _root_key(root) or not isinstance(data.get("entries"), dict)):
            raise ValueError("turn manifest does not match this workspace")
        scope = data.get("scope", "")
        if not isinstance(scope, str):
            raise ValueError("invalid turn scope")
        journal = cls(root, turn_id, directory, scope=scope)
        journal.entries = data["entries"]
        raw_uncovered = data.get("uncovered", [])
        journal.uncovered = [
            {"path": str(item.get("path", "")), "reason": str(item.get("reason", ""))}
            for item in raw_uncovered
            if isinstance(item, dict) and item.get("path")
        ] if isinstance(raw_uncovered, list) else []
        journal.preimage_bytes = int(data.get("preimage_bytes", 0))
        journal.started_at = float(data.get("started_at", 0.0))
        journal.finished = bool(data.get("finished"))
        journal.undone = bool(data.get("undone"))
        return journal

    @classmethod
    def latest(cls, root: Path, *, scope: str | None = None,
               recover_temporary: bool = False) -> "TurnJournal | None":
        """Newest nonempty, not-undone turn, also after a process restart.

        A corrupt newest record is an error: never silently undo an older turn.
        An interrupted process may leave finished=False; no in-process active
        turn exists after restart, so its verified preimages remain recoverable.
        """
        directory = cls.base_directory(root)
        if not directory.exists():
            return None
        candidates = sorted((p for p in directory.iterdir()
                             if TURN_ID.fullmatch(p.name)), reverse=True)
        temporary = None
        for path in candidates:
            if path.is_symlink() or not path.is_dir():
                raise ValueError("turn journal directory is unsafe")
            journal = cls.load(root, path.name)
            if journal.undone or not journal.changes():
                continue
            if scope is None or journal.scope == scope:
                return journal
            # A fresh temporary workspace has no saved session ID after restart.
            # Only a single identifiable temporary conversation can be resumed.
            if recover_temporary and journal.scope.startswith("lane-"):
                if temporary is not None and temporary.scope != journal.scope:
                    return None
                if temporary is None:
                    temporary = journal
        return temporary

    def finish(self) -> None:
        """The turn ended; its record stays for review and undo."""
        active_key = (_root_key(self.root), self.scope)
        with _LOCK:
            if _ACTIVE.get(active_key) is self:
                del _ACTIVE[active_key]
        self._close()

    def _close(self) -> None:
        self.finished = True
        self._save()

    # -- recording -----------------------------------------------------
    def capture(self, relative: str, payload: bytes | None, mode: int | None = None) -> None:
        """Remember the state of ``relative`` before this turn first changed it."""
        if self._undone():
            raise TurnJournalFull("the turn was already undone")
        if relative in self.entries:
            return
        if len(self.entries) >= MAX_TURN_PATHS:
            raise TurnJournalFull("the turn changed too many files to undo")
        size = 0 if payload is None else len(payload)
        if self.preimage_bytes + size > MAX_TURN_PREIMAGE_BYTES:
            raise TurnJournalFull("the turn's undo budget is full")
        before = None
        if payload is not None:
            before = _sha(payload)
            blobs = _private_dir(self.directory / "blobs")
            blob = blobs / before
            if not blob.exists():
                _write_private(blob, payload)
        self.entries[relative] = {
            "order": len(self.entries), "before_sha256": before,
            "before_mode": None if mode is None else stat.S_IMODE(mode),
            "after_sha256": before, "after_mode": None if mode is None else stat.S_IMODE(mode),
            "provenance": VERIFIED_EFFECT_PROVENANCE,
        }
        self.preimage_bytes += size
        self._save()

    def note_after(self, relative: str, after_sha256: str | None) -> None:
        """The hash ``relative`` has after this turn's latest change (None: absent)."""
        entry = self.entries.get(relative)
        if entry is None or self._undone():
            return    # never rewrite an undone record as undoable again
        entry["after_sha256"] = after_sha256
        entry["after_mode"] = (stat.S_IMODE((self.root / relative).lstat().st_mode)
                               if after_sha256 is not None else None)
        self._save()

    def note_uncovered(self, relative: str, reason: str) -> None:
        """Record a path whose preimage could not be verified (excluded from auto-undo)."""
        if self._undone():
            return
        clean_path = str(relative or "").strip()
        clean_reason = str(reason or "").strip()[:240]
        if not clean_path:
            return
        if not any(item.get("path") == clean_path and item.get("reason") == clean_reason
                   for item in self.uncovered):
            self.uncovered.append({"path": clean_path, "reason": clean_reason})
            self._save()

    def _undone(self) -> bool:
        """Undone here or by another instance of this turn (undo loads its own copy)."""
        if not self.undone:
            try:
                data = json.loads((self.directory / "manifest.json").read_text(encoding="utf-8"))
                self.undone = isinstance(data, dict) and bool(data.get("undone"))
            except (OSError, ValueError):
                return True   # an unreadable record cannot safely take more changes
        return self.undone

    def mark_undone(self) -> None:
        self.undone = True
        self._save()

    # -- reading -------------------------------------------------------
    def read_before(self, relative: str) -> bytes | None:
        entry = self.entries[relative]
        digest = entry["before_sha256"]
        if digest is None:
            return None
        if not isinstance(digest, str) or not SHA256.fullmatch(digest):
            raise ValueError("turn preimage digest is malformed")
        blob = self.directory / "blobs" / digest
        info = blob.lstat()
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("turn preimage is not a regular file")
        payload = blob.read_bytes()
        if _sha(payload) != digest:
            raise ValueError("turn preimage does not match its digest")
        return payload

    def changes(self) -> list[dict[str, Any]]:
        """Paths whose state differs from before the turn, in capture order."""
        rows = []
        for path, entry in sorted(self.entries.items(), key=lambda item: item[1]["order"]):
            before, after = entry["before_sha256"], entry["after_sha256"]
            if before == after and entry.get("before_mode") == entry.get("after_mode"):
                continue
            kind = "created" if before is None else "deleted" if after is None else "modified"
            rows.append({"path": path, "kind": kind, **entry})
        return rows

    def summary(self) -> dict[str, int]:
        counts = {"created": 0, "modified": 0, "deleted": 0}
        for row in self.changes():
            counts[row["kind"]] += 1
        return counts

    # -- storage -------------------------------------------------------
    def _save(self) -> None:
        data: dict[str, Any] = {
            "turn_id": self.turn_id, "root": _root_key(self.root), "entries": self.entries,
            "scope": self.scope,
            "preimage_bytes": self.preimage_bytes, "started_at": self.started_at,
            "finished": self.finished, "undone": self.undone,
        }
        if self.uncovered:
            data["uncovered"] = self.uncovered
        _write_private(self.directory / "manifest.json",
                       json.dumps(data, ensure_ascii=False, sort_keys=True).encode("utf-8"))

    def _prune(self) -> None:
        parent = self.directory.parent
        turns = sorted(path for path in parent.iterdir()
                       if path.is_dir() and not path.is_symlink() and TURN_ID.fullmatch(path.name))
        for old in turns[:-MAX_KEPT_TURNS]:
            for child in sorted(old.rglob("*"), reverse=True):
                if child.is_symlink() or child.is_file():
                    child.unlink()
                elif child.is_dir():
                    child.rmdir()
            old.rmdir()


__all__ = [
    "MAX_TURN_PREIMAGE_BYTES", "TURN_ID", "VERIFIED_EFFECT_PROVENANCE",
    "TurnJournal", "TurnJournalFull",
]
