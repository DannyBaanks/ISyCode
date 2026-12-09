"""Durable operation identity and bounded transport retry.

A rendered token and a tool note are not an effect. An operation is recorded
before the effect and becomes a receipt only after the result is durable.
The active owner can reuse its receipt; after restart, consumers reconcile
the observable effect before returning it. Reopening an effect that has no
receipt is UNCERTAIN: the effect is not repeated, because a lost response is
not proof that nothing happened.

This is not an agent supervisor. It does not send provider traffic, change
grants, or replay a chat turn.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import random
import threading
from dataclasses import dataclass
from pathlib import Path

from isycode.effect_ledger import MAX_PATHS_PER_OPERATION, workspace_identity
from isycode.workspace_setup import state_root
from isycode.platform_storage import storage

JOURNAL_VERSION = 1
MAX_OPERATIONS = 500
MAX_JOURNAL_BYTES = 8 * 1024 * 1024
MAX_OPERATION_PATHS = MAX_PATHS_PER_OPERATION
_RETRYABLE = (ConnectionRefusedError, ConnectionAbortedError, TimeoutError, asyncio.TimeoutError, OSError)
_RECORD_FIELDS = {"phase", "kind", "result", "applied", "refused", "reason"}


class OperationError(Exception):
    """The operation journal cannot be trusted. Do not repeat the effect."""


class RetryCancelled(Exception):
    """A connect retry stopped before another attempt. No request was sent."""


@dataclass(frozen=True)
class OperationRecord:
    operation_id: str
    phase: str
    kind: str
    result: str
    applied: tuple[str, ...]
    refused: tuple[str, ...]
    reason: str
    authenticated: bool = False


def tool_arguments_complete(raw: object) -> bool:
    """True only for one complete JSON object. A truncated stream is not a call."""
    if not isinstance(raw, str) or not raw or len(raw) > 64 * 1024:
        return False
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        return False
    return isinstance(value, dict)


class OperationJournal:
    """One file per workspace identity, outside the workspace."""

    def __init__(self, root: Path, *, state_directory: Path | None = None):
        self.root = root.resolve(strict=True)
        self.identity = workspace_identity(self.root)
        base = Path(state_directory) if state_directory is not None else state_root() / "operations"
        self.directory = base
        self.path = base / f"{self.identity}.json"
        self.lock_path = base / f"{self.identity}.lock"
        self._depth = 0
        # flock is per process and _depth counts reentry: without this a second
        # thread on the same instance would look like reentry and skip the lock.
        self._thread_lock = threading.RLock()
        self._descriptor: int | None = None
        # Durable JSON is a recovery hint, not its own proof.  This map holds
        # fingerprints only after this instance has durably written them, so a
        # same-user writer cannot turn an edited on-disk record into an owned
        # receipt.  A restarted owner must reconcile the observable effect.
        self._owned_records: dict[str, str] = {}

    def lookup(self, operation_id: str) -> OperationRecord | None:
        _operation_id(operation_id)

        def op(state: dict) -> OperationRecord | None:
            current = state["operations"].get(operation_id)
            if current is None:
                return None
            return self._view(operation_id, current)
        return self._locked(op)

    def claim_effect(self, operation_id: str, *, kind: str,
                     applied: list[str] | None = None,
                     refused: list[str] | None = None) -> tuple[OperationRecord, bool]:
        """Mark the effect as started, once. False means this caller must not run it."""
        _operation_id(operation_id)
        if not isinstance(kind, str) or kind not in {"publish", "promote"}:
            raise OperationError("unknown operation kind")

        def op(state: dict) -> tuple[OperationRecord, bool]:
            current = state["operations"].get(operation_id)
            if current is None:
                if len(state["operations"]) >= MAX_OPERATIONS:
                    raise OperationError("operation journal is full; reconcile before another effect")
                current = {
                    "phase": "effected", "kind": kind, "result": "",
                    "applied": list(applied or []), "refused": list(refused or []),
                    "reason": "",
                }
                state["operations"][operation_id] = current
                return _view(operation_id, current, authenticated=True), True
            return self._view(operation_id, current), False
        record, claimed = self._locked(op)
        if claimed:
            self._remember(record)
        return record, claimed

    def mark_receipt(self, operation_id: str, *, result: str,
                     applied: list[str] | tuple[str, ...] = (),
                     refused: list[str] | tuple[str, ...] = (),
                     reconciled: bool = False) -> OperationRecord:
        _operation_id(operation_id)
        if not isinstance(result, str) or not result:
            raise OperationError("a receipt needs a non-empty result")
        applied_list = list(applied) if isinstance(applied, (list, tuple)) else applied
        refused_list = list(refused) if isinstance(refused, (list, tuple)) else refused

        def op(state: dict) -> OperationRecord:
            current = state["operations"].get(operation_id)
            if current is None or current.get("phase") not in {"effected", "receipt"}:
                raise OperationError("a receipt needs an effect that already started")
            owned = self._is_owned(operation_id, current)
            if not owned and not reconciled:
                raise OperationError("a receipt needs an owned or reconciled effect")
            if current["phase"] == "receipt":
                if (current.get("result") != result[:4000]
                        or current.get("applied") != applied_list
                        or current.get("refused") != refused_list):
                    raise OperationError("the completed receipt does not match the effect")
            else:
                if (current.get("applied") != applied_list
                        or current.get("refused") != refused_list):
                    raise OperationError("the receipt paths do not match the claimed effect")
                current["phase"] = "receipt"
                current["result"] = result[:4000]
                current["applied"] = applied_list
                current["refused"] = refused_list
                current["reason"] = ""
            return _view(operation_id, current, authenticated=True)
        record = self._locked(op)
        self._remember(record)
        return record

    def mark_uncertain(self, operation_id: str, reason: str, *,
                       reconciled: bool = False) -> OperationRecord:
        """A receipt stays a receipt. Anything else must not be run again."""
        _operation_id(operation_id)
        if not isinstance(reason, str) or not reason:
            raise OperationError("an uncertain operation needs a reason")

        def op(state: dict) -> tuple[OperationRecord, bool]:
            current = state["operations"].get(operation_id)
            if current is None:
                raise OperationError("operation is not open")
            owned = self._is_owned(operation_id, current)
            if current.get("phase") == "receipt":
                return self._view(operation_id, current), False
            if not owned and not reconciled:
                raise OperationError("an uncertain transition needs an owned or reconciled effect")
            if current.get("phase") != "uncertain":
                current["phase"] = "uncertain"
                current["reason"] = reason[:300]
            return _view(operation_id, current, authenticated=True), True
        record, remember = self._locked(op)
        if remember:
            self._remember(record)
        return record

    def _fresh(self) -> dict:
        return {"version": JOURNAL_VERSION, "identity": self.identity, "operations": {}}

    def _acquire(self) -> None:
        self._thread_lock.acquire()
        try:
            self._acquire_file()
        except BaseException:
            self._thread_lock.release()
            raise

    def _acquire_file(self) -> None:
        if self._depth:
            self._depth += 1
            return
        storage.ensure_directory(self.directory)
        if self.directory.is_symlink():
            raise OperationError("operation journal directory is a symlink")
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        descriptor = os.open(self.lock_path, flags, 0o600)
        try:
            if os.name == "posix":
                os.fchmod(descriptor, 0o600)
            storage.lock(descriptor)
        except Exception:
            os.close(descriptor)
            raise
        self._descriptor = descriptor
        self._depth = 1

    def _release(self) -> None:
        if self._depth == 0:
            return
        try:
            self._release_file()
        finally:
            self._thread_lock.release()

    def _release_file(self) -> None:
        self._depth -= 1
        if self._depth:
            return
        descriptor = self._descriptor
        self._descriptor = None
        if descriptor is None:
            return
        try:
            storage.unlock(descriptor)
        finally:
            os.close(descriptor)

    def _locked(self, function):
        self._acquire()
        try:
            state = self._read()
            error: Exception | None = None
            result = None
            try:
                result = function(state)
            except Exception as exc:
                error = exc
            try:
                self._write(state)
            except Exception as exc:
                if error is not None:
                    raise exc from error
                raise
            if error is not None:
                raise error
            return result
        finally:
            self._release()

    def _read(self) -> dict:
        if not self.path.exists():
            return self._fresh()
        if self.path.is_symlink() or not self.path.is_file() or not storage.private(self.path):
            raise OperationError("operation journal is not a regular file")
        try:
            if self.path.stat().st_size > MAX_JOURNAL_BYTES:
                raise OperationError("operation journal exceeds its size limit")
            loaded = json.loads(
                self.path.read_text(encoding="utf-8"), object_pairs_hook=_unique_object)
        except OperationError:
            raise
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
            raise OperationError("operation journal is unreadable") from exc
        _validate_state(loaded, self.identity)
        return loaded

    def _write(self, state: dict) -> None:
        _validate_state(state, self.identity)
        payload = json.dumps(state, ensure_ascii=False, sort_keys=True).encode("utf-8")
        if len(payload) > MAX_JOURNAL_BYTES:
            raise OperationError("operation journal exceeds its size limit")
        temporary = self.path.with_name(self.path.name + ".tmp")
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC
                             | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600)
        try:
            view = memoryview(payload)
            while view:
                view = view[os.write(descriptor, view):]
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        storage.replace(temporary, self.path)
        if os.name == "posix":
            os.chmod(self.path, 0o600)
        storage.sync_directory(self.directory)

    def _is_owned(self, operation_id: str, current: dict) -> bool:
        expected = self._owned_records.get(operation_id)
        return (expected is not None
                and hmac.compare_digest(expected, _record_fingerprint(operation_id, current)))

    def _view(self, operation_id: str, current: dict) -> OperationRecord:
        return _view(operation_id, current,
                     authenticated=self._is_owned(operation_id, current))

    def _remember(self, record: OperationRecord) -> None:
        current = {
            "phase": record.phase, "kind": record.kind, "result": record.result,
            "applied": list(record.applied), "refused": list(record.refused),
            "reason": record.reason,
        }
        with self._thread_lock:
            self._owned_records[record.operation_id] = _record_fingerprint(
                record.operation_id, current)


class TransportRetry:
    """Retry a connect that has not sent request bytes.

    At most four attempts. The wait is capped and jittered. Cancellation stops
    the next attempt. This does not retry an HTTP status, a redirect, an
    egress denial, a tool, or a chat turn.
    """

    def __init__(self, *, max_attempts: int = 3, base_delay_s: float = 0.05,
                 max_delay_s: float = 0.2, sleeper=None, rng: random.Random | None = None):
        if type(max_attempts) is not int or not 1 <= max_attempts <= 4:
            raise ValueError("transport retries are bounded to 4 attempts")
        if base_delay_s < 0 or max_delay_s < base_delay_s:
            raise ValueError("transport retry delay is invalid")
        self.max_attempts = max_attempts
        self.base_delay_s = base_delay_s
        self.max_delay_s = max_delay_s
        self.sleeper = sleeper
        self.rng = rng or random.Random()

    def delay_for(self, retry_index: int) -> float:
        growth = self.base_delay_s * (2 ** retry_index)
        capped = min(self.max_delay_s, growth)
        return capped * (0.5 + 0.5 * self.rng.random())

    async def attempt(self, connect, *, cancelled: asyncio.Event | None = None):
        last: BaseException | None = None
        for number in range(self.max_attempts):
            self._raise_if_cancelled(cancelled)
            try:
                return await connect()
            except asyncio.CancelledError:
                raise
            except RetryCancelled:
                raise
            except _RETRYABLE as exc:
                last = exc
                if number + 1 >= self.max_attempts:
                    break
                await self._wait(self.delay_for(number), cancelled)
        if last is None:
            raise OperationError("transport retry made no attempt")
        raise last

    async def _wait(self, delay: float, cancelled: asyncio.Event | None) -> None:
        if self.sleeper is not None:
            await self.sleeper(delay)
            self._raise_if_cancelled(cancelled)
            return
        loop = asyncio.get_running_loop()
        deadline = loop.time() + delay
        while True:
            self._raise_if_cancelled(cancelled)
            remaining = deadline - loop.time()
            if remaining <= 0:
                return
            try:
                if cancelled is None:
                    await asyncio.sleep(min(0.05, remaining))
                else:
                    await asyncio.wait_for(cancelled.wait(), timeout=min(0.05, remaining))
                    raise RetryCancelled("transport retry cancelled")
            except asyncio.TimeoutError:
                continue

    @staticmethod
    def _raise_if_cancelled(cancelled: asyncio.Event | None) -> None:
        task = asyncio.current_task()
        # Task.cancelling() is Python 3.11+. The Linux CI job is 3.10, where
        # the next await raises CancelledError before another connect starts.
        cancelling = getattr(task, "cancelling", None) if task is not None else None
        if cancelling is not None and cancelling():
            raise asyncio.CancelledError()
        if cancelled is not None and cancelled.is_set():
            raise RetryCancelled("transport retry cancelled")


def _operation_id(value: str) -> None:
    if not isinstance(value, str) or len(value) != 64 or any(char not in "0123456789abcdef" for char in value):
        raise OperationError("operation id must be a 64 character hex digest")


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate JSON object key")
        value[key] = item
    return value


def _validate_paths(value: object, field: str) -> None:
    if (not isinstance(value, list) or len(value) > MAX_OPERATION_PATHS
            or any(not isinstance(item, str) or not item or len(item) > 4096
                   or "\x00" in item for item in value)
            or len(set(value)) != len(value)):
        raise OperationError(f"operation {field} paths are unusable")


def _validate_record(operation_id: object, current: object) -> None:
    _operation_id(operation_id)  # type: ignore[arg-type]
    if not isinstance(current, dict) or set(current) != _RECORD_FIELDS:
        raise OperationError("operation record has an unusable schema")
    phase = current["phase"]
    kind = current["kind"]
    result = current["result"]
    reason = current["reason"]
    if not isinstance(phase, str) or phase not in {"effected", "receipt", "uncertain"}:
        raise OperationError("operation record has an unknown phase")
    if not isinstance(kind, str) or kind not in {"publish", "promote"}:
        raise OperationError("operation record has an unknown kind")
    if not isinstance(result, str) or len(result) > 4000:
        raise OperationError("operation result is unusable")
    if not isinstance(reason, str) or len(reason) > 300:
        raise OperationError("operation reason is unusable")
    _validate_paths(current["applied"], "applied")
    _validate_paths(current["refused"], "refused")
    if set(current["applied"]) & set(current["refused"]):
        raise OperationError("operation paths cannot be both applied and refused")
    if kind == "publish" and (current["applied"] or current["refused"]):
        raise OperationError("publication records cannot name workspace paths")
    if kind == "publish" and phase == "receipt" and result != "published":
        raise OperationError("publication receipt result is unusable")
    if phase == "effected" and (result or reason):
        raise OperationError("an open effect cannot contain a result or reason")
    if phase == "receipt" and (not result or reason):
        raise OperationError("a receipt needs only a completed result")
    if phase == "uncertain" and (result or not reason):
        raise OperationError("an uncertain effect needs only a reason")


def _validate_state(state: object, identity: str) -> None:
    if not isinstance(state, dict) or set(state) != {"version", "identity", "operations"}:
        raise OperationError("operation journal has an unusable schema")
    if type(state["version"]) is not int or state["version"] != JOURNAL_VERSION:
        raise OperationError("operation journal version is unusable")
    operations = state["operations"]
    if state["identity"] != identity or not isinstance(operations, dict):
        raise OperationError("operation journal does not match this workspace")
    if len(operations) > MAX_OPERATIONS:
        raise OperationError("operation journal contains too many records")
    for operation_id, current in operations.items():
        _validate_record(operation_id, current)


def _record_fingerprint(operation_id: str, current: dict) -> str:
    canonical = json.dumps(
        {"operation_id": operation_id, "record": current},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _view(operation_id: str, current: dict, *, authenticated: bool = False) -> OperationRecord:
    return OperationRecord(
        operation_id, current["phase"], current["kind"], current["result"],
        tuple(current["applied"]), tuple(current["refused"]), current["reason"],
        authenticated)


__all__ = [
    "OperationError", "OperationJournal", "OperationRecord", "RetryCancelled",
    "TransportRetry", "tool_arguments_complete",
]
