"""Independent staging for one workspace mutation.

Bubblewrap 0.9.0 has no overlay mount, and a user-namespace overlay was not
available on this host. The backend is a byte copy. Hardlinks are not shared
with the original, and promotion is a later step: until it runs, the user
tree stays as it was. There is no unsandboxed fallback.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path

from isycode.action_runtime import (
    COMMAND_DEFAULT_STAGE_BYTES, COMMAND_MAX_STAGE_BYTES, WorkspaceReadSystembility,
)
from isycode.winfs import VerifiedFS, is_link, use_verified_fs

MAX_STAGE_BYTES = COMMAND_DEFAULT_STAGE_BYTES
FREE_MARGIN_BYTES = 64 * 1024 * 1024


class StagingError(OSError):
    """The workspace cannot be staged. Nothing was run on the host."""


class PromotionCancelled(Exception):
    """Promotion stopped at a checkpoint. Later files are not applied."""


@dataclass
class Staging:
    original: Path
    root: Path
    baseline: dict[str, tuple]
    scope: str = "."
    # Masked paths are not copied. Their empty mount points are known by inode,
    # so a renamed parent folder cannot turn one into a promoted change.
    placeholders: frozenset = frozenset()
    skipped: frozenset = frozenset()


def spill_bytes(payload: bytes) -> Path:
    """Store approved bytes outside the workspace, before any user-file replace."""
    if not isinstance(payload, (bytes, bytearray)):
        raise TypeError("staged bytes must be a byte string")
    folder = Path(tempfile.mkdtemp(prefix="isycode-spill-"))
    target = folder / "bytes"
    target.write_bytes(payload)
    return target


def remove_spill(path: Path) -> None:
    folder = path.parent
    if folder.name.startswith("isycode-spill-"):
        shutil.rmtree(folder, ignore_errors=True)


def prepare_staging(original: Path, *, scope: str = ".", max_stage_bytes: int | None = None,
                    masked: tuple[tuple[str, bool], ...] | None = None) -> Staging:
    """Copy ``original`` to a new directory outside it. The original is not mounted writable.

    ``masked`` is the reviewed mask list (workspace-relative paths). Those
    entries are not copied: secrets and ``.git`` never reach the temporary
    folder and do not count against the budget. A sensitive name that is not in
    the list appeared after review, and stops the copy.
    """
    skip = None if masked is None else frozenset(path for path, _ in masked)
    prefix = "" if scope == "." else scope + "/"
    budget = MAX_STAGE_BYTES if max_stage_bytes is None else max_stage_bytes
    if type(budget) is not int or not 1 <= budget <= COMMAND_MAX_STAGE_BYTES:
        raise StagingError("staging budget must be a positive integer of at most 8 GiB")
    source = original.resolve(strict=True)
    if (Path(scope).is_absolute() or ".." in Path(scope).parts
            or not _parents_are_real(source, source / scope)):
        raise StagingError("staging scope must be a real folder inside the workspace")
    selected = source / scope
    if not selected.is_dir() or is_link(selected):
        raise StagingError("staging scope is not an existing folder")
    size = _tree_bytes(selected, budget, skip or frozenset(), prefix)
    if size > budget:
        raise StagingError(f"workspace exceeds staging budget ({budget / (1024 * 1024):g} MiB); command was not run. "
                           "Use a smaller scope or propose max_stage_bytes for user review (up to 8 GiB)")
    usage = shutil.disk_usage(tempfile.gettempdir())
    if usage.free < size * 2 + FREE_MARGIN_BYTES:
        raise StagingError("not enough free space to stage the workspace; command was not run")
    destination = Path(tempfile.mkdtemp(prefix="isycode-stage-"))
    try:
        destination.relative_to(source)
    except ValueError:
        pass
    else:
        shutil.rmtree(destination, ignore_errors=True)
        raise StagingError("staging directory must sit outside the workspace")
    try:
        target = destination / scope
        target.mkdir(parents=True, exist_ok=True)
        placeholders: set[tuple[int, int]] = set()
        _copy_tree(selected, target, [budget], skip, prefix, placeholders)
    except StagingError:
        shutil.rmtree(destination, ignore_errors=True)
        raise
    except OSError as exc:
        shutil.rmtree(destination, ignore_errors=True)
        raise StagingError("workspace could not be copied into staging; command was not run") from exc
    marks = frozenset(placeholders)
    return Staging(source, destination, _index(destination, marks), scope, marks,
                   skip or frozenset())


def cleanup_staging(staging: Staging) -> None:
    if staging.root.name.startswith("isycode-stage-"):
        shutil.rmtree(staging.root, ignore_errors=True)


def measure_changes(staging: Staging) -> list[dict[str, str]]:
    """Paths whose staged bytes differ from the copy-time original."""
    current = _index(staging.root, staging.placeholders)
    changes: list[dict[str, str]] = []
    for relative in sorted(set(staging.baseline) | set(current)):
        if staging.scope != "." and not relative.startswith(staging.scope + "/"):
            continue
        if staging.baseline.get(relative) == current.get(relative):
            continue
        if relative not in current:
            kind = "delete"
        elif relative not in staging.baseline:
            kind = "add"
        else:
            kind = "modify"
        changes.append({"path": relative, "kind": kind})
    return changes


def promote_changes(staging: Staging, changes: list[dict[str, str]]) -> tuple[list[str], list[str]]:
    """Apply a measured diff. Protected paths and human conflicts are left untouched."""
    applied: list[str] = []
    refused: list[str] = []
    live = _scoped_index(staging.original, staging.scope)
    staged_now = _index(staging.root, staging.placeholders)
    ordered = sorted(changes, key=lambda item: (item.get("kind") != "delete", item.get("path", "")))
    for change in ordered:
        relative = str(change.get("path", ""))
        kind = str(change.get("kind", ""))
        if relative in staging.skipped or _refused(
                relative, staging.baseline.get(relative), staged_now.get(relative)):
            refused.append(relative)
            continue
        if live.get(relative) != staging.baseline.get(relative):
            refused.append(relative)
            continue
        try:
            _apply(staging, relative, kind)
        except OSError:
            refused.append(relative)
            continue
        applied.append(relative)
    _remove_empty_deleted_directories(staging, changes, refused)
    return applied, refused


def promote_accounted(staging: Staging, changes: list[dict[str, str]], *,
                      ledger=None, crash_at: str | None = None,
                      operation_id: str | None = None, operations=None,
                      interrupt=None) -> tuple[list[str], list[str], dict]:
    """Reserve a finite effect, back up preimages, then promote. A crash rolls back.

    Directory entries are not part of the reservation. Empty directories are
    removed only after the ledger commit, so a crash before that commit still
    has the files to restore. ``crash_at`` is a test seam. ``interrupt`` is
    the cancel seam: it is called at the same steps and may raise
    ``PromotionCancelled``. The same ``operation_id`` is not applied twice.
    """
    from isycode.effect_ledger import EffectLedger

    if operation_id is not None and operations is not None:
        replayed = _replay_operation(operations, operation_id, ledger, staging, changes)
        if replayed is not None:
            return replayed

    live = _scoped_index(staging.original, staging.scope)
    staged_now = _index(staging.root, staging.placeholders)
    refused: list[str] = []
    eligible: list[tuple[str, str, tuple | None, tuple | None]] = []
    ordered = sorted(changes, key=lambda item: (item.get("kind") != "delete", item.get("path", "")))
    for change in ordered:
        relative = str(change.get("path", ""))
        kind = str(change.get("kind", ""))
        before = staging.baseline.get(relative)
        after = staged_now.get(relative)
        if (relative in staging.skipped or _refused(relative, before, after)
                or live.get(relative) != before):
            refused.append(relative)
            continue
        if before is not None and before[0] == "dir":
            if _protected(relative):
                refused.append(relative)
            continue
        if kind not in {"add", "modify", "delete"}:
            refused.append(relative)
            continue
        if kind == "add" and (after is None or after[0] != "file"):
            refused.append(relative)
            continue
        if kind != "add" and (before is None or before[0] != "file"):
            refused.append(relative)
            continue
        eligible.append((relative, kind, before, after))
    if not eligible:
        _remove_empty_deleted_directories(staging, changes, refused)
        return [], refused, {"state": "idle"}

    plan: list[dict] = []
    churn = 0
    for relative, kind, before, after in eligible:
        preimage = before[1] if before is not None and before[0] == "file" else None
        target = after[1] if after is not None and after[0] == "file" else None
        if kind == "delete":
            file_churn = _nbytes(staging.original, relative)
        elif kind == "add":
            file_churn = _nbytes(staging.root, relative)
        else:
            file_churn = _nbytes(staging.original, relative) + _nbytes(staging.root, relative)
        churn += file_churn
        plan.append({"path": relative, "kind": kind, "preimage": preimage,
                     "target": target, "churn": file_churn,
                     "preimage_mode": None if before is None else before[2],
                     "target_mode": None if after is None else after[2]})
    book = ledger or EffectLedger(staging.original)
    _crash(crash_at, "before-reserve")
    with book.exclusive():
        result = _promote_reserved(book, staging, changes, refused, plan, churn, crash_at,
                                   operation_id, operations, interrupt)
    if result[2].get("state") == "committed":
        _remove_empty_deleted_directories(staging, changes, refused)
    return result


def _turn_capture(staging: Staging, plan: list[dict]):
    """Keep each promoted path's preimage in the active Flow turn (ADR 0010).

    Runs before any file is applied. A full turn journal denies the whole
    promotion, so the command's changes stay staged instead of landing quietly.
    """
    from isycode.effect_ledger import LedgerDenied
    from isycode.turn_journal import TurnJournal, TurnJournalFull

    turn = TurnJournal.active(staging.original)
    if turn is None:
        return None
    try:
        for item in plan:
            payload = None
            if item["preimage"] is not None:
                source = _lexical(staging.original, item["path"])
                if source is None or not source.is_file() or is_link(source):
                    raise LedgerDenied("preimage disappeared before the turn record")
                payload = source.read_bytes()
                if hashlib.sha256(payload).hexdigest() != item["preimage"]:
                    raise LedgerDenied("preimage changed before the turn record")
            turn.capture(item["path"], payload, item["preimage_mode"])
    except (TurnJournalFull, OSError) as exc:
        raise LedgerDenied(f"this turn cannot record more changes to undo ({exc}); "
                           "nothing was promoted and the changes stay staged") from exc
    return turn


def _replay_operation(operations, operation_id: str, ledger, staging: Staging,
                      changes: list[dict[str, str]]):
    """Return the one recorded effect, or raise when the response was lost."""
    from isycode.effect_ledger import EffectLedger, LedgerDenied

    try:
        existing = operations.lookup(operation_id)
    except Exception as exc:
        raise LedgerDenied("promotion is uncertain; the operation journal is unreadable",
                           effect_state="uncertain") from exc
    if existing is None:
        return None
    if existing.phase == "receipt":
        if _receipt_matches_promotion(staging, changes, existing):
            return list(existing.applied), list(existing.refused), {
                "state": "committed", "reconciled": True}
        raise LedgerDenied(
            "promotion is uncertain; the completed receipt does not match the workspace",
            effect_state="uncertain")
    if existing.phase not in {"effected", "uncertain"}:
        return None
    book = ledger or EffectLedger(staging.original)
    try:
        outcome = book.reconcile()
    except LedgerDenied:
        outcome = "UNCERTAIN"
    if outcome == "COMMITTED":
        operations.mark_receipt(operation_id, result="committed",
                                applied=existing.applied, refused=existing.refused,
                                reconciled=True)
        return list(existing.applied), list(existing.refused), {"state": "committed", "reconciled": True}
    if existing.phase != "uncertain":
        operations.mark_uncertain(operation_id, "promotion response was lost", reconciled=True)
    info = book.status()
    raise LedgerDenied(
        "promotion is uncertain; "
        f"ledger has {info['unique_paths']} paths, {info['delete_ops']} deletes "
        f"and {info['churn_bytes']} churn bytes",
        effect_state="uncertain")


def _receipt_matches_promotion(staging: Staging, changes: list[dict[str, str]], record) -> bool:
    """A journal receipt is only a hint; current workspace bytes prove promotion."""
    if record.kind != "promote" or record.result != "committed" or not record.applied:
        return False
    applied = set(record.applied)
    refused = set(record.refused)
    if len(applied) != len(record.applied) or len(refused) != len(record.refused) or applied & refused:
        return False
    live = _scoped_index(staging.original, staging.scope)
    staged_now = _index(staging.root, staging.placeholders)
    eligible: set[str] = set()
    required_refused: set[str] = set()
    ordered = sorted(changes, key=lambda item: (item.get("kind") != "delete", item.get("path", "")))
    for change in ordered:
        relative = str(change.get("path", ""))
        kind = str(change.get("kind", ""))
        before = staging.baseline.get(relative)
        after = staged_now.get(relative)
        if (relative in staging.skipped or _refused(relative, before, after)):
            required_refused.add(relative)
            continue
        if before is not None and before[0] == "dir":
            if _protected(relative):
                required_refused.add(relative)
            continue
        structurally_valid = (
            kind in {"add", "modify", "delete"}
            and (kind != "add" or (after is not None and after[0] == "file"))
            and (kind == "add" or (before is not None and before[0] == "file"))
        )
        if not structurally_valid:
            required_refused.add(relative)
            continue
        eligible.add(relative)
        if relative in applied:
            target = None if kind == "delete" else after
            if live.get(relative) != target:
                return False
        elif relative in refused:
            if live.get(relative) == before:
                return False
        else:
            return False
    named = applied | refused
    return required_refused <= refused and named == eligible | required_refused


def _promote_reserved(book, staging: Staging, changes: list[dict[str, str]], refused: list[str],
                      plan: list[dict], churn: int, crash_at: str | None,
                      operation_id: str | None = None, operations=None, interrupt=None):
    from isycode.effect_ledger import CrashInjected, EffectCost, LedgerDenied

    reservation = book.reserve(EffectCost(tuple(item["path"] for item in plan),
                                          sum(item["kind"] == "delete" for item in plan), churn))
    _checkpoint(crash_at, interrupt, "after-reserve")
    started = False
    committed = False
    applied: list[str] = []
    try:
        for item in plan:
            if item["preimage"] is None:
                continue
            source = _lexical(staging.original, item["path"])
            if source is None or not source.is_file() or is_link(source):
                raise LedgerDenied("preimage disappeared before backup")
            payload = source.read_bytes()
            if hashlib.sha256(payload).hexdigest() != item["preimage"]:
                raise LedgerDenied("preimage changed before backup")
            book.backup_file(reservation, item["path"], payload)
        turn = _turn_capture(staging, plan)
        _checkpoint(crash_at, interrupt, "after-backup")
        book.store_plan(reservation, plan)
        _checkpoint(crash_at, interrupt, "after-plan")
        for index, item in enumerate(plan):
            _checkpoint(crash_at, interrupt, f"before-apply:{index}")
            if index == 0 and operation_id is not None and operations is not None:
                record, claimed = operations.claim_effect(
                    operation_id, kind="promote",
                    applied=[entry["path"] for entry in plan], refused=list(refused))
                if not claimed:
                    if record.phase == "receipt":
                        try:
                            book.abort(reservation)
                        except LedgerDenied:
                            pass
                        if _receipt_matches_promotion(staging, changes, record):
                            return list(record.applied), list(record.refused), {
                                "state": "committed", "reconciled": True}
                        raise LedgerDenied(
                            "promotion is uncertain; the completed receipt does not match "
                            "the workspace", effect_state="uncertain")
                    raise LedgerDenied("promotion is uncertain; reconcile before repeating",
                                       effect_state="uncertain")
            started = True
            book.mark_applying(reservation, item["path"])
            _checkpoint(crash_at, interrupt, f"after-mark-applying:{index}")
            _apply(staging, item["path"], item["kind"])
            _checkpoint(crash_at, interrupt, f"after-apply:{index}")
            book.mark_applied(reservation, item["path"])
            applied.append(item["path"])
            if turn is not None:
                turn.note_after(item["path"], None if item["kind"] == "delete" else item["target"])
            _checkpoint(crash_at, interrupt, f"after-mark-applied:{index}")
        _checkpoint(crash_at, interrupt, "before-commit")
        book.commit(reservation, applied_paths=tuple(applied),
                    deletes=sum(item["kind"] == "delete" for item in plan), churn_bytes=churn)
        committed = True
        if operation_id is not None and operations is not None:
            operations.mark_receipt(operation_id, result="committed",
                                    applied=applied, refused=list(refused))
        _checkpoint(crash_at, interrupt, "after-commit")
    except PromotionCancelled:
        if not committed and started:
            try:
                outcome = book.reconcile()
            except LedgerDenied:
                outcome = "UNCERTAIN"
            if operation_id is not None and operations is not None:
                if outcome == "COMMITTED":
                    operations.mark_receipt(operation_id, result="committed",
                                            applied=applied, refused=list(refused))
                else:
                    operations.mark_uncertain(operation_id, "cancelled during promotion")
        elif not committed:
            try:
                book.abort(reservation)
            except LedgerDenied:
                pass
        raise
    except CrashInjected:
        raise
    except (LedgerDenied, OSError) as exc:
        if not committed and started:
            outcome = book.reconcile()
            if outcome == "COMMITTED":
                return applied, refused, {"state": "committed"}
            if outcome == "UNCERTAIN":
                info = book.status()
                raise LedgerDenied(
                    "promotion is uncertain; "
                    f"ledger has {info['unique_paths']} paths, {info['delete_ops']} deletes "
                    f"and {info['churn_bytes']} churn bytes",
                    effect_state="uncertain") from exc
        elif not committed:
            try:
                book.abort(reservation)
            except LedgerDenied:
                pass
        message = str(exc).strip() or type(exc).__name__
        raise LedgerDenied(f"promotion stopped; the workspace was not changed ({message[:200]})") from exc
    return applied, refused, {"state": "committed"}


def _crash(crash_at: str | None, step: str) -> None:
    if crash_at == step:
        from isycode.effect_ledger import CrashInjected
        raise CrashInjected(step)


def _checkpoint(crash_at: str | None, interrupt, step: str) -> None:
    _crash(crash_at, step)
    if interrupt is not None:
        interrupt(step)


def _nbytes(root: Path, relative: str) -> int:
    from isycode.effect_ledger import LedgerDenied
    path = _lexical(root, relative)
    if path is None:
        raise LedgerDenied("effect path escapes the workspace")
    try:
        info = path.lstat()
    except OSError as exc:
        raise LedgerDenied("effect path cannot be measured") from exc
    if not stat.S_ISREG(info.st_mode):
        raise LedgerDenied("effect path is not a regular file")
    return info.st_size


def _refused(relative: str, before: tuple | None, after: tuple | None) -> bool:
    if _protected(relative):
        return True
    if before is not None and before[0] in {"symlink", "masked"}:
        return True
    if after is not None and after[0] in {"symlink", "masked"}:
        return True
    return False


def _protected(relative: str) -> bool:
    parts = Path(relative).parts
    if not parts or any(part in {"", ".", ".."} for part in parts):
        return True
    if parts[0] in {".git", ".isyroot", ".isycode"}:
        return True
    return any(WorkspaceReadSystembility.is_sensitive_name(part) for part in parts)


def _apply(staging: Staging, relative: str, kind: str) -> None:
    from isycode.effect_fs import apply_file, read_file

    if staging.scope != "." and not relative.startswith(staging.scope + "/"):
        raise OSError("effect path is outside the selected staging scope")
    before = staging.baseline.get(relative)
    if (_protected(relative) or relative in staging.skipped
            or (before is not None and before[0] != "file")):
        raise OSError("effect path is protected or not a regular file")
    after = None if kind == "delete" else read_file(staging.root, relative)
    if kind != "delete" and after is None:
        raise OSError("staged path is not a regular file")
    apply_file(staging.original, relative, None if after is None else after[0],
               expected=None if before is None else before[1],
               mode=0o644 if after is None else after[1],
               expected_mode=None if before is None else before[2])


def _parents_are_real(root: Path, parent: Path) -> bool:
    """Walk the lexical path. A resolved path would follow a swapped-in symlink."""
    try:
        relative = parent.relative_to(root)
    except ValueError:
        return False
    walked = root
    for part in relative.parts:
        walked = walked / part
        if is_link(walked):
            return False
        if walked.exists() and not walked.is_dir():
            return False
    return True


def _remove_empty_deleted_directories(staging: Staging, changes: list[dict[str, str]],
                                      refused: list[str]) -> None:
    refused_set = set(refused)
    directories = sorted(
        (item["path"] for item in changes
         if item.get("kind") == "delete" and item.get("path") not in refused_set
         and staging.baseline.get(item["path"], (None,))[0] == "dir"),
        key=len, reverse=True)
    if not directories:
        return
    if use_verified_fs():
        vfs = VerifiedFS(staging.original)
        for relative in directories:
            if _protected(relative):
                continue
            target = _lexical(staging.original, relative)
            if target is None:
                continue
            try:
                vfs.check_chain(target)
                if not is_link(target):
                    target.rmdir()
            except OSError:
                continue
        return
    from isycode.platform_posix_effect_fs import open_parent
    for relative in directories:
        if _protected(relative):
            continue
        if _lexical(staging.original, relative) is None:
            continue
        try:
            parent_fd = open_parent(staging.original, relative, create=False)
        except OSError:
            continue
        try:
            os.rmdir(Path(relative).name, dir_fd=parent_fd)
        except OSError:
            continue
        finally:
            os.close(parent_fd)


def _lexical(root: Path, relative: str) -> Path | None:
    parts = Path(relative).parts
    if not parts or any(part in {"", ".", ".."} for part in parts):
        return None
    return root / relative


def _tree_bytes(root: Path, budget: int, skip: frozenset = frozenset(), prefix: str = "") -> int:
    total = 0
    for path in _walk_files(root, skip, prefix):
        try:
            total += path.stat(follow_symlinks=False).st_size
        except OSError:
            continue
        if total > budget:
            return total
    return total


def _copy_tree(source: Path, destination: Path, remaining: list[int],
               skip: frozenset | None = None, prefix: str = "",
               placeholders: set | None = None) -> None:
    if use_verified_fs():
        _copy_tree_verified(VerifiedFS(source), source, destination, remaining, skip, prefix, placeholders)
        return
    dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    root_fd = os.open(source, dir_flags)
    try:
        _copy_tree_fd(root_fd, destination, remaining, skip, prefix, placeholders)
    finally:
        os.close(root_fd)


def _copy_tree_fd(src_fd: int, destination: Path, remaining: list[int],
                  skip: frozenset | None = None, prefix: str = "",
                  placeholders: set | None = None) -> None:
    dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    file_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.scandir(src_fd) as iterator:
        entries = list(iterator)
    for entry in entries:
        name = entry.name
        target = destination / name
        relative = prefix + name
        try:
            st = os.stat(name, dir_fd=src_fd, follow_symlinks=False)
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(st.st_mode):
            os.symlink(os.readlink(name, dir_fd=src_fd), target)
            continue
        is_folder = stat.S_ISDIR(st.st_mode)
        if skip is not None:
            if relative in skip:
                # An empty mount point for the mask; the content stays where it is.
                if is_folder:
                    target.mkdir(mode=0o700)
                else:
                    os.close(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
                info = target.lstat()
                if placeholders is not None:
                    placeholders.add((info.st_dev, info.st_ino))
                continue
            if WorkspaceReadSystembility.is_sensitive_name(name):
                raise StagingError("a sensitive path appeared after review; command was not run")
        if is_folder:
            child_fd = os.open(name, dir_flags, dir_fd=src_fd)
            try:
                target.mkdir()
                _copy_tree_fd(child_fd, target, remaining, skip, relative + "/", placeholders)
            finally:
                os.close(child_fd)
            continue
        if stat.S_ISREG(st.st_mode):
            fd = os.open(name, file_flags, dir_fd=src_fd)
            _copy_regular_file(fd, st, target, remaining)


def _copy_regular_file(fd: int, expected: os.stat_result, target: Path,
                       remaining: list[int]) -> None:
    """Consume the descriptor, validating the opened object before copying bytes."""
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or (info.st_dev, info.st_ino) != (expected.st_dev, expected.st_ino)):
            raise StagingError("file identity, type or link count changed or is unsafe during staging")
        with os.fdopen(fd, "rb", closefd=False) as incoming, target.open("wb") as outgoing:
            while chunk := incoming.read(min(1024 * 1024, remaining[0] + 1)):
                if len(chunk) > remaining[0]:
                    raise StagingError("workspace grew beyond the staging budget; command was not run")
                outgoing.write(chunk)
                remaining[0] -= len(chunk)
    finally:
        os.close(fd)
    os.chmod(target, stat.S_IMODE(info.st_mode))
    os.utime(target, ns=(info.st_atime_ns, info.st_mtime_ns))


def _copy_tree_verified(vfs: VerifiedFS, source: Path, destination: Path, remaining: list[int],
                        skip: frozenset | None = None, prefix: str = "",
                        placeholders: set | None = None) -> None:
    vfs.check_chain(source)
    for entry in os.scandir(source):
        entry_path = Path(entry.path)
        target = destination / entry.name
        relative = prefix + entry.name
        if is_link(entry_path):
            os.symlink(os.readlink(entry_path), target)
            continue
        is_folder = entry.is_dir(follow_symlinks=False)
        if skip is not None:
            if relative in skip:
                if is_folder:
                    target.mkdir(mode=0o700)
                else:
                    os.close(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
                info = target.lstat()
                if placeholders is not None:
                    placeholders.add((info.st_dev, info.st_ino))
                continue
            if WorkspaceReadSystembility.is_sensitive_name(entry.name):
                raise StagingError("a sensitive path appeared after review; command was not run")
        if is_folder:
            vfs.check_chain(entry_path)
            target.mkdir()
            _copy_tree_verified(vfs, entry_path, target, remaining, skip, relative + "/", placeholders)
            continue
        if entry.is_file(follow_symlinks=False):
            # Windows DirEntry.stat() does not provide file identity.
            expected = entry_path.lstat()
            fd = vfs.open_read(entry_path)
            _copy_regular_file(fd, expected, target, remaining)


def _walk_files(root: Path, skip: frozenset = frozenset(), prefix: str = ""):
    for entry in os.scandir(root):
        if is_link(Path(entry.path)) or prefix + entry.name in skip:
            continue
        if entry.is_dir(follow_symlinks=False):
            yield from _walk_files(Path(entry.path), skip, prefix + entry.name + "/")
        elif entry.is_file(follow_symlinks=False):
            yield Path(entry.path)


def _index(root: Path, placeholders: frozenset = frozenset()) -> dict[str, tuple]:
    found: dict[str, tuple] = {}

    def walk(current: Path) -> None:
        for entry in os.scandir(current):
            # A mount point of a mask keeps its own kind, wherever it is found:
            # anything measured on it or under it is refused, never promoted.
            masked = False
            if placeholders:
                info = entry.stat(follow_symlinks=False)
                masked = (info.st_dev, info.st_ino) in placeholders
            relative = Path(entry.path).relative_to(root).as_posix()
            if is_link(Path(entry.path)):
                found[relative] = ("symlink", os.readlink(entry.path))
                continue
            if entry.is_dir(follow_symlinks=False):
                found[relative] = ("masked",) if masked else ("dir",)
                walk(Path(entry.path))
                continue
            if entry.is_file(follow_symlinks=False):
                found[relative] = ("masked" if masked else "file", _sha(Path(entry.path)),
                                   stat.S_IMODE(entry.stat(follow_symlinks=False).st_mode))

    walk(root)
    return found


def _scoped_index(root: Path, scope: str) -> dict[str, tuple]:
    if scope == ".":
        return _index(root)
    if not _parents_are_real(root, root / scope):
        raise StagingError("selected folder changed before promotion")
    return {scope + "/" + path: value for path, value in _index(root / scope).items()}


def _sha(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
