"""Private, append-only audit journal for local ISyCode action decisions."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import stat
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from isycode.actions import ACTION_BY_ID
from isycode.effect_policy import EFFECTS, POLICY_VERSION, effect_class
from isycode.security import ActionRequest, AuthorityDecision, DecisionCheck, SentinelDecision
from isycode.state_index import get_state_index
from isycode.platform_storage import storage, held
from isycode import native_journal


# In-process observers of journaled decisions (the IsySentinel rail). They get
# a copy of the record exactly as written, only after it was durably appended,
# and they can never change, block or fail a decision.
_decision_listeners: list = []


def add_decision_listener(listener) -> None:
    if listener not in _decision_listeners:
        _decision_listeners.append(listener)


def remove_decision_listener(listener) -> None:
    if listener in _decision_listeners:
        _decision_listeners.remove(listener)


def _notify_decision(record: dict[str, Any]) -> None:
    for listener in list(_decision_listeners):
        try:
            listener(json.loads(json.dumps(record)))
        except Exception:  # an observer must never affect the action gate
            pass


@dataclass(frozen=True)
class _SealedPrefix:
    """Verified chain state at the end of the sealed segments (never mutated)."""
    RECENT = 500
    seals: tuple[tuple[str, tuple[int, int, int, int, int]], ...]
    root_id: str
    previous: str
    decisions: dict[str, list[tuple[str, str, bool]]]
    receipt_ids: set[str]
    decisions_count: int
    receipts_count: int
    unverifiable: int
    count: int
    recent: tuple[dict[str, Any], ...]
    last_sha: str
    last_count: int


class ActionAuditError(RuntimeError):
    """The private action journal is unsafe, corrupt, or unavailable."""


def _journal_effect(action_id: str) -> str:
    """Effect class recorded for one action, or a fail-closed error.

    The gate classifies an action before it records a decision, so an
    unclassified action reaching this point is a programming error and not a
    reason to write a decision whose meaning cannot be re-checked later.
    """
    try:
        return effect_class(action_id)
    except KeyError as exc:
        raise ActionAuditError("decision has no effect classification") from exc


@dataclass(frozen=True)
class ActionAuditReport:
    status: str
    records: int
    decisions: int
    receipts: int
    unverifiable: int
    recent: tuple[dict[str, Any], ...]
    reason: str = ""


class ActionAuditJournal:
    """Hash-chain authorization and receipt metadata outside the workspace.

    Prompts, request parameters, targets, file contents, and credentials are
    deliberately excluded. If the journal cannot accept a decision, the
    action gate must fail closed.
    """

    MAX_BYTES = 16 * 1024 * 1024
    MAX_RECORD_BYTES = 16 * 1024
    # The active file is sealed into a numbered segment at this size; the next
    # file starts with a "segment" record that anchors the sealed file's last
    # digest, byte digest and record count, so the hash chain spans segments.
    SEGMENT_BYTES = 4 * 1024 * 1024
    MAX_SEGMENTS = 100_000
    FAILURE_RECEIPT_ACTIONS = frozenset({
        "tailscale.install.prepare",
        "tailscale.install.stage",
        "tailscale.install",
        "tailscale.login",
        "tailscale.serve.enable",
        "tailscale.serve.disable",
        "web.fetch",
        "mcp.local.invoke",
    })

    def __init__(self, workspace_root: Path, *, state_directory: Path | None = None):
        root = Path(workspace_root).expanduser().resolve(strict=True)
        root_id = get_state_index().workspace_digest(root, length=32)
        directory = get_state_index().journal_directory(state_directory=state_directory)
        try:
            # Cross-platform private directory creation (Windows ACLs / POSIX
            # mode); StateIndex stays the single path authority (F-10/M7).
            storage.ensure_directory(directory)
        except ValueError as exc:
            raise ActionAuditError("private action journal directory is unsafe") from exc
        if directory.is_symlink() or not directory.is_dir():
            raise ActionAuditError("private action journal directory is unsafe")
        directory = directory.resolve(strict=True)
        if os.name == "posix":
            directory.chmod(0o700)
        self.path = directory / f"actions-{root_id}.jsonl"
        self.root_id = root_id

    @classmethod
    def for_read_only_inspection(cls, workspace_root: Path,
                                 *, state_directory: Path | None = None) -> "ActionAuditJournal":
        """Build a verifier handle without creating or changing state files."""
        root = Path(workspace_root).expanduser().resolve(strict=True)
        root_id = get_state_index().workspace_digest(root, length=32)
        directory = get_state_index().journal_directory(state_directory=state_directory)
        instance = cls.__new__(cls)
        instance.path = directory / f"actions-{root_id}.jsonl"
        instance.root_id = root_id
        return instance

    # ── process-wide verification caches ───────────────────────
    # Several gates in one process open their own handle on the same journal.
    # A per-handle tail cache made them invalidate each other on every append,
    # so nearly every append re-verified the whole chain (26 s at 200k records,
    # on the TUI thread). The caches are keyed by journal path and shared; the
    # trust model is unchanged: a hit still needs identical inode, size, mtime
    # and ctime of the active file and of every sealed segment.
    _TAILS: dict[str, tuple[int, int, int, int, int, str] | None] = {}
    _SEALS: dict[str, tuple[tuple[str, tuple[int, int, int, int, int]], ...]] = {}
    _PREFIXES: dict[str, "_SealedPrefix"] = {}

    @property
    def _verified_tail(self) -> tuple[int, int, int, int, int, str] | None:
        return self._TAILS.get(str(self.path))

    @_verified_tail.setter
    def _verified_tail(self, value: tuple[int, int, int, int, int, str] | None) -> None:
        self._TAILS[str(self.path)] = value

    @property
    def _verified_seals(self) -> tuple[tuple[str, tuple[int, int, int, int, int]], ...]:
        return self._SEALS.get(str(self.path), ())

    @_verified_seals.setter
    def _verified_seals(self, value: tuple[tuple[str, tuple[int, int, int, int, int]], ...]) -> None:
        self._SEALS[str(self.path)] = value

    # ── segments ───────────────────────────────────────────────

    def _segment_path(self, index: int) -> Path:
        return self.path.with_name(f"{self.path.stem}.{index:06d}.jsonl")

    def _sealed_segments(self) -> list[Path]:
        """Sealed segments in order; gaps or unexpected names are corruption."""
        pattern = re.compile(rf"^{re.escape(self.path.stem)}\.(\d{{6}})\.jsonl$")
        try:
            names = os.listdir(self.path.parent)
        except FileNotFoundError:
            return []
        indexes = sorted(int(match.group(1)) for name in names
                         if (match := pattern.fullmatch(name)))
        if indexes != list(range(1, len(indexes) + 1)) or len(indexes) > self.MAX_SEGMENTS:
            raise ValueError("sealed journal segments are missing or out of order")
        return [self._segment_path(index) for index in indexes]

    def _read_private_file(self, path: Path) -> bytes:
        """Read one journal file without following links, bounded and stable."""
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_size > self.MAX_BYTES
                or (os.name == "posix" and
                    (info.st_uid != os.getuid() or info.st_mode & 0o077))):
            raise ValueError("journal file is unsafe or exceeds its size limit")
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                     | getattr(os, "O_BINARY", 0))
        try:
            try:
                import fcntl
            except ImportError:          # non-POSIX: stability check alone
                fcntl = None
            if fcntl is not None:
                # F-03: hold a shared lock for the whole read so a cooperating
                # writer (LOCK_EX in the append path) cannot append mid-verify
                # and trip the stability check below. The lock is taken BEFORE
                # the reference fstat so a writer cannot slip a whole append
                # between the reference snapshot and the lock acquisition.
                # Non-cooperating writers are still caught by the
                # size/mtime/ctime comparison.
                fcntl.flock(fd, fcntl.LOCK_SH)
            opened = os.fstat(fd)
            if not storage.private(path, fd=fd):
                raise ValueError('journal file is not private')
            if (not stat.S_ISREG(opened.st_mode) or opened.st_ino != info.st_ino
                    or opened.st_dev != info.st_dev or opened.st_size > self.MAX_BYTES):
                raise ValueError("journal changed during verification")
            chunks: list[bytes] = []
            while True:
                chunk = os.read(fd, 64 * 1024)
                if not chunk:
                    break
                chunks.append(chunk)
            after = os.fstat(fd)
            if (after.st_size != opened.st_size or after.st_mtime_ns != opened.st_mtime_ns
                    or after.st_ctime_ns != opened.st_ctime_ns):
                raise ValueError("journal changed during verification")
        finally:
            if fcntl is not None:
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                except OSError:
                    pass
            os.close(fd)
        raw = b"".join(chunks)
        if len(raw) > self.MAX_BYTES or (raw and not raw.endswith(b"\n")):
            raise ValueError("journal is truncated or exceeds its size limit")
        return raw

    @staticmethod
    def _split_lf_records(raw: bytes) -> list[str]:
        """Split a LF-delimited UTF-8 journal buffer into record strings.

        JSON records are emitted with ``ensure_ascii=False`` and terminated by
        ASCII LF (0x0A). Using ``str.splitlines()`` would split on Unicode line
        separators (U+0085, U+2028, U+2029) inside valid JSON strings.
        """
        if not raw:
            return []
        if not raw.endswith(b"\n"):
            raise ValueError("incomplete journal line")
        return [chunk.decode("utf-8") for chunk in raw[:-1].split(b"\n")]

    @staticmethod
    def _chain_tail(raw: bytes) -> tuple[str, int]:
        """Last digest and record count of a complete, already-sealed segment."""
        lines = ActionAuditJournal._split_lf_records(raw)
        if not lines:
            raise ValueError("sealed journal segment is empty")
        last = json.loads(lines[-1])
        digest = last.get("digest") if isinstance(last, dict) else None
        if not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None:
            raise ValueError("sealed journal segment has no valid tail digest")
        return digest, len(lines)

    def record_decision(self, request: ActionRequest, authority: AuthorityDecision,
                        decision: SentinelDecision, *, approval_mode: str | None = None) -> None:
        if (not isinstance(request, ActionRequest)
                or not isinstance(authority, AuthorityDecision)
                or not isinstance(decision, SentinelDecision)):
            raise ActionAuditError("action decision is malformed")
        if (authority.request_digest != request.digest
                or decision.action_id != request.action_id
                or decision.request_digest != request.digest):
            raise ActionAuditError("action decision does not match its immutable request")
        if (len(decision.checks) > 64 or any(
                not isinstance(check, DecisionCheck) or not isinstance(check.name, str)
                or not isinstance(check.passed, bool)
                for check in decision.checks)):
            raise ActionAuditError("action decision checks are malformed")
        if approval_mode not in {None, "user", "delegated"}:
            raise ActionAuditError("approval mode is malformed")
        failed = [check.name[:120] for check in decision.checks if not check.passed]
        record = {
            "kind": "decision", "time": time.time(),
            "workspace": hashlib.sha256(str(request.workspace_root).encode()).hexdigest()[:32],
            "action": request.action_id, "owner": request.execution_owner,
            "request_digest": request.digest,
            "authority": bool(isinstance(authority, AuthorityDecision) and authority.allowed),
            "sentinel": decision.status, "failed_checks": failed[:64],
            "checks": [{"name": check.name[:120], "passed": check.passed}
                       for check in decision.checks[:64]],
            # The taxonomy that classified this action and the policy version
            # that did it. Without them a later edit of the action catalog can
            # re-label an old decision, or move an action out of the Classic
            # preset, without leaving a trace in the journal.
            "effect": _journal_effect(request.action_id),
            "policy_version": POLICY_VERSION,
        }
        if approval_mode is not None:
            record["approval"] = approval_mode  # who approved: the user, or a setting they enabled
        self._append(record)
        _notify_decision(record)

    def record_receipt(self, request: ActionRequest, receipt: Any) -> None:
        if not isinstance(request, ActionRequest):
            raise ActionAuditError("action receipt request is malformed")
        receipt_action = getattr(receipt, "action_id", None)
        receipt_id = getattr(receipt, "receipt_id", None)
        result_digest = getattr(receipt, "result_digest", None)
        outcome = getattr(receipt, "outcome", None)
        valid_outcome = (
            outcome == "SUCCESS"
            or (request.action_id in self.FAILURE_RECEIPT_ACTIONS and outcome == "FAILURE")
        )
        action_matches = receipt_action == request.action_id or (
            request.action_id == "broker.start"
            and request.execution_owner == "broker_provision"
            and receipt_action == "broker.build+broker.start"
        )
        if (getattr(receipt, "request_digest", None) != request.digest
                or not action_matches
                or getattr(receipt, "decision", None) != "ALLOW"
                or not valid_outcome
                or not isinstance(receipt_id, str) or not receipt_id or len(receipt_id) > 160
                or not isinstance(result_digest, str) or len(result_digest) != 64
                or any(char not in "0123456789abcdef" for char in result_digest)):
            raise ActionAuditError("action receipt does not match its request")
        self._append({
            "kind": "receipt", "time": time.time(),
            "workspace": hashlib.sha256(str(request.workspace_root).encode()).hexdigest()[:32],
            "action": request.action_id, "owner": request.execution_owner,
            "request_digest": request.digest,
            "receipt_id": receipt_id,
            "result_digest": result_digest,
            "outcome": outcome,
        })

    def verify(self, *, recent_limit: int = 80) -> ActionAuditReport:
        """Verify under the stable native sidecar lock so rotation cannot race reads."""
        if not isinstance(recent_limit, int) or not 0 <= recent_limit <= 500:
            raise ValueError("recent_limit must be between 0 and 500")
        try:
            parent_info = self.path.parent.lstat()
        except FileNotFoundError:
            return ActionAuditReport("NOT_VERIFIABLE", 0, 0, 0, 0, (),
                                     "no durable journal exists for this workspace")
        except OSError:
            return ActionAuditReport("JOURNAL_INVALID", 0, 0, 0, 0, (),
                                     "journal directory metadata is unavailable")
        if (not stat.S_ISDIR(parent_info.st_mode) or self.path.parent.is_symlink()
                or (os.name == "posix" and
                    (parent_info.st_uid != os.getuid() or parent_info.st_mode & 0o077))):
            return ActionAuditReport("JOURNAL_INVALID", 0, 0, 0, 0, (),
                                     "journal directory is unsafe")
        try:
            has_journal = (self.path.exists() or self.path.is_symlink()
                           or bool(self._sealed_segments()))
        except (OSError, ValueError):
            return ActionAuditReport("JOURNAL_INVALID", 0, 0, 0, 0, (),
                                     "journal segments are missing or out of order")
        if not has_journal:
            return ActionAuditReport("NOT_VERIFIABLE", 0, 0, 0, 0, (),
                                     "no durable journal exists for this workspace")
        try:
            with held(self.path.with_suffix('.lock')):
                return self._verify_locked(recent_limit=recent_limit)
        except (OSError, ValueError) as exc:
            return ActionAuditReport("JOURNAL_INVALID", 0, 0, 0, 0, (),
                                     f"journal lock is unsafe or unavailable ({type(exc).__name__})")

    def _verify_locked(self, *, recent_limit: int = 80,
                       active_raw: bytes | None = None) -> ActionAuditReport:
        """Verify the journal without repairing, rewriting, or following links."""
        if not isinstance(recent_limit, int) or not 0 <= recent_limit <= 500:
            raise ValueError("recent_limit must be between 0 and 500")
        try:
            parent_info = self.path.parent.lstat()
        except FileNotFoundError:
            return ActionAuditReport("NOT_VERIFIABLE", 0, 0, 0, 0, (),
                                     "no durable journal exists for this workspace")
        except OSError:
            return ActionAuditReport("JOURNAL_INVALID", 0, 0, 0, 0, (),
                                     "journal directory metadata is unavailable")
        if (not stat.S_ISDIR(parent_info.st_mode) or self.path.parent.is_symlink()
                or (os.name == "posix" and
                    (parent_info.st_uid != os.getuid() or parent_info.st_mode & 0o077))):
            return ActionAuditReport("JOURNAL_INVALID", 0, 0, 0, 0, (),
                                     "journal directory is unsafe")
        try:
            sealed = self._sealed_segments()
            files = sealed + ([self.path] if self.path.exists() or self.path.is_symlink() else [])
        except (OSError, ValueError):
            return ActionAuditReport("JOURNAL_INVALID", 0, 0, 0, 0, (),
                                     "journal segments are missing or out of order")
        if not files:
            return ActionAuditReport("NOT_VERIFIABLE", 0, 0, 0, 0, (),
                                     "no durable journal exists for this workspace")
        # Sealed segments never change once renamed. Their verified chain state
        # is reused while every sealed file keeps the same inode, size, mtime
        # and ctime; any difference re-verifies the whole chain as before.
        try:
            seals = self._seal_state() if sealed else ()
        except OSError:
            return ActionAuditReport("JOURNAL_INVALID", 0, 0, 0, 0, (),
                                     "journal segments are missing or out of order")
        prefix = self._PREFIXES.get(str(self.path)) if sealed else None
        if prefix is not None and (prefix.seals != seals or prefix.root_id != self.root_id):
            prefix = None
        read_files = [path for path in files if path == self.path] if prefix is not None else files
        try:
            raws = [
                active_raw if active_raw is not None and path == self.path
                else self._read_private_file(path)
                for path in read_files
            ]
        except (OSError, ValueError):
            return ActionAuditReport("JOURNAL_INVALID", 0, 0, 0, 0, (),
                                     "journal file is unsafe or exceeds its size limit")
        try:
            lines: list[str] = []
            # line number -> (sealed index, sha256 of the file before, its record count)
            boundaries: dict[int, tuple[int, str, int]] = {}
            sealed_lines = 0
            last_sealed: tuple[str, int] | None = None
            if prefix is not None:
                if raws:
                    boundaries[1] = (len(sealed), prefix.last_sha, prefix.last_count)
                    lines.extend(self._split_lf_records(raws[0]))
            else:
                prev_count = 0
                for index, raw in enumerate(raws):
                    if index:
                        # The first line of each later file must anchor the file before it.
                        boundaries[len(lines) + 1] = (index, hashlib.sha256(raws[index - 1]).hexdigest(),
                                                      prev_count)
                    seg_lines = self._split_lf_records(raw)
                    prev_count = len(seg_lines)
                    lines.extend(seg_lines)
                    if index == len(sealed) - 1:
                        sealed_lines = len(lines)
                        last_sealed = (hashlib.sha256(raw).hexdigest(), prev_count)
            previous = prefix.previous if prefix is not None else "0" * 64
            # Decisions and receipt ids from the sealed prefix are read-only;
            # this run only adds to its own dict/set.
            base_decisions: dict[str, list[tuple[str, str, bool]]] = (
                prefix.decisions if prefix is not None else {})
            base_receipts: set[str] = prefix.receipt_ids if prefix is not None else set()
            decisions_by_digest: dict[str, list[tuple[str, str, bool]]] = {}
            receipt_ids: set[str] = set()
            records: list[dict[str, Any]] = list(prefix.recent) if prefix is not None else []
            dropped = prefix.count - len(prefix.recent) if prefix is not None else 0
            decisions = prefix.decisions_count if prefix is not None else 0
            receipts = prefix.receipts_count if prefix is not None else 0
            unverifiable = prefix.unverifiable if prefix is not None else 0
            new_prefix: _SealedPrefix | None = None
            for line_number, line in enumerate(lines, 1):
                if len(line.encode("utf-8")) > self.MAX_RECORD_BYTES:
                    raise ValueError(f"record {line_number} exceeds the record limit")
                record = json.loads(line)
                if not isinstance(record, dict):
                    raise ValueError(f"record {line_number} is not an object")
                digest = record.get("digest")
                body = {key: value for key, value in record.items() if key != "digest"}
                if (not isinstance(digest, str) or len(digest) != 64
                        or any(char not in "0123456789abcdef" for char in digest)
                        or body.get("previous") != previous):
                    raise ValueError(f"record {line_number} has invalid chain metadata")
                canonical = json.dumps(body, ensure_ascii=False, sort_keys=True,
                                       separators=(",", ":"))
                expected = hashlib.sha256((previous + canonical).encode("utf-8")).hexdigest()
                if not hmac.compare_digest(digest, expected):
                    raise ValueError(f"record {line_number} digest mismatch")
                kind = body.get("kind")
                boundary = boundaries.get(line_number)
                if kind == "segment" or boundary is not None:
                    if (kind != "segment" or boundary is None
                            or body.get("sealed_index") != boundary[0]
                            or body.get("sealed_sha256") != boundary[1]
                            or body.get("sealed_records") != boundary[2]
                            or body.get("workspace") != getattr(self, "root_id", body.get("workspace"))):
                        raise ValueError(f"record {line_number} is not a valid segment anchor")
                    previous = digest
                    continue
                action = body.get("action")
                owner = body.get("owner")
                request_digest = body.get("request_digest")
                if (kind not in {"decision", "receipt"} or action not in ACTION_BY_ID
                        or not isinstance(owner, str) or len(owner) > 120
                        or not isinstance(request_digest, str) or len(request_digest) != 64
                        or any(char not in "0123456789abcdef" for char in request_digest)
                        or not isinstance(body.get("time"), (int, float))
                        or not isinstance(body.get("workspace"), str)
                        or len(body["workspace"]) != 32
                        or body["workspace"] != self.root_id):
                    raise ValueError(f"record {line_number} has invalid identity or structure")
                version = body.get("version")
                if version not in {None, 1}:
                    raise ValueError(f"record {line_number} has an unsupported format version")
                if version is None:
                    unverifiable += 1
                # Effect identity is optional so journals written before it
                # existed keep verifying; when present it must be valid, or a
                # forged label would pass as a recorded decision.
                effect = body.get("effect")
                if effect is not None and effect not in EFFECTS:
                    raise ValueError(f"record {line_number} has an unknown effect class")
                policy_version = body.get("policy_version")
                if policy_version is not None and policy_version != POLICY_VERSION:
                    raise ValueError(f"record {line_number} has an unsupported policy version")
                if kind == "decision":
                    if (not isinstance(body.get("authority"), bool)
                            or body.get("sentinel") not in {"ALLOW", "DENY"}
                            or not isinstance(body.get("failed_checks"), list)
                            or not all(isinstance(item, str) for item in body["failed_checks"])):
                        raise ValueError(f"decision {line_number} has invalid status fields")
                    checks = body.get("checks")
                    if checks is None:
                        unverifiable += 1
                        checks = []
                    if (not isinstance(checks, list) or len(checks) > 64
                            or any(not isinstance(item, dict)
                                   or not isinstance(item.get("name"), str)
                                   or len(item["name"]) > 120
                                   or not isinstance(item.get("passed"), bool)
                                   for item in checks)):
                        raise ValueError(f"decision {line_number} has invalid check metadata")
                    if body.get("approval") not in {None, "user", "delegated"}:
                        raise ValueError(f"decision {line_number} has an invalid approval mode")
                    # A frozen request can be re-evaluated after grant state changes.
                    # Keep each chronological decision; a later DENY does not erase an
                    # earlier successful execution receipt.
                    decisions_by_digest.setdefault(request_digest, []).append(
                        (action, owner, body["authority"] and body["sentinel"] == "ALLOW"))
                    decisions += 1
                    if not owner:
                        unverifiable += 1
                else:
                    receipt_id = body.get("receipt_id")
                    result_digest = body.get("result_digest")
                    outcome = body.get("outcome", "SUCCESS")
                    bound = ((action, owner, True) in base_decisions.get(request_digest, ())
                             or (action, owner, True) in decisions_by_digest.get(request_digest, ()))
                    if (not isinstance(receipt_id, str) or not receipt_id
                            or receipt_id in receipt_ids or receipt_id in base_receipts
                            or (outcome != "SUCCESS" and
                                not (action in self.FAILURE_RECEIPT_ACTIONS
                                     and outcome == "FAILURE"))
                            or not isinstance(result_digest, str) or len(result_digest) != 64
                            or any(char not in "0123456789abcdef" for char in result_digest)
                            or not bound):
                        raise ValueError(f"receipt {line_number} is invalid, replayed, or unbound")
                    receipt_ids.add(receipt_id)
                    receipts += 1
                    if not owner:
                        unverifiable += 1
                records.append(body)
                previous = digest
                if line_number == sealed_lines and last_sealed is not None:
                    keep = records[-_SealedPrefix.RECENT:]
                    new_prefix = _SealedPrefix(
                        seals, self.root_id, previous, decisions_by_digest, receipt_ids,
                        decisions, receipts, unverifiable, dropped + len(records),
                        tuple(keep), last_sealed[0], last_sealed[1])
                    base_decisions, base_receipts = decisions_by_digest, receipt_ids
                    decisions_by_digest, receipt_ids = {}, set()
                    dropped += len(records) - len(keep)
                    records = list(keep)
            safe_recent = tuple({
                "kind": item["kind"], "time": item["time"], "action": item["action"],
                "owner": item["owner"], "request_digest": item["request_digest"],
                "authority": item.get("authority"), "sentinel": item.get("sentinel"),
                "failed_checks": item.get("failed_checks", []),
                "checks": item.get("checks", []),
                "effect": item.get("effect"),
                "approval": item.get("approval"),
                "receipt_id": item.get("receipt_id"),
                "result_digest": item.get("result_digest"),
                "outcome": item.get("outcome", "SUCCESS") if item["kind"] == "receipt" else None,
            } for item in records[-recent_limit:] if recent_limit)
            status = "NOT_VERIFIABLE" if unverifiable else "PASS"
            if new_prefix is not None:
                self._PREFIXES[str(self.path)] = new_prefix
            return ActionAuditReport(status, dropped + len(records), decisions, receipts,
                                     unverifiable, safe_recent)
        except (OSError, UnicodeError, json.JSONDecodeError, TypeError, ValueError) as exc:
            return ActionAuditReport("JOURNAL_INVALID", 0, 0, 0, 0, (),
                                     f"journal verification failed ({type(exc).__name__})")

    def _append(self, body: dict[str, Any]) -> None:
        # The sidecar lock remains stable while the journal file rotates. POSIX
        # readers also lock the journal itself to keep verification snapshots stable.
        try:
            with held(self.path.with_suffix('.lock')):
                for _ in range(4):
                    if self._append_once(dict(body)):
                        return
        except (OSError, ValueError) as exc:
            raise ActionAuditError('private action journal lock is unavailable or unsafe') from exc
        raise ActionAuditError("private action journal kept rotating; action denied")

    def _append_once(self, body: dict[str, Any]) -> bool:
        try:
            import fcntl
        except ImportError:  # pragma: no cover - non-POSIX fallback uses exclusive file access
            fcntl = None
        flags = (os.O_RDWR | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
                 | getattr(os, "O_BINARY", 0))
        try:
            fd = os.open(self.path, flags, 0o600)
        except OSError as exc:
            raise ActionAuditError("private action journal cannot be opened") from exc
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or info.st_size > self.MAX_BYTES
                    or (os.name == "posix" and info.st_uid != os.getuid())):
                raise ActionAuditError("private action journal is unsafe or full")
            if os.name == "posix" and stat.S_IMODE(info.st_mode) != 0o600:
                # F-03: the append runs inside the sidecar lock (held in
                # _append), so this fchmod cannot sneak a ctime update between
                # a concurrent reader's two fstat calls — the reader holds the
                # same sidecar while it stats. It only runs when the mode is
                # wrong: an unconditional fchmod bumps ctime on every append,
                # and ctime is what proves the file unchanged since our last write.
                os.fchmod(fd, 0o600)
            if not storage.private(self.path, fd=fd):
                raise ActionAuditError("private action journal ACL or ownership is unsafe")
            try:
                current = self.path.lstat()
            except FileNotFoundError:
                return False
            if (current.st_ino, current.st_dev) != (info.st_ino, info.st_dev):
                return False
            info = os.fstat(fd)
            # Verified-tail cache. The whole active file was verified by this
            # handle, then only our own appends touched it: same inode, size,
            # mtime and ctime. ctime cannot be set back by touch/utime, so any
            # other write, truncation or metadata change forces a full
            # re-verification exactly as before.
            cached = self._verified_tail
            seals = self._seal_state()
            cache_hit = (info.st_size > 0 and cached is not None
                         and cached[:5] == self._stat_key(info)
                         and seals == self._verified_seals)
            if cache_hit:
                raw_present = True
                previous = cached[5]
                pending: list[dict[str, Any]] = []
            else:
                raw, previous, pending = self._read_verified(fd)
                if self._stat_key(os.fstat(fd)) != self._stat_key(info) or self._seal_state() != seals:
                    raise ActionAuditError("private action journal changed during verification")
                raw_present = bool(raw)
            encoded = b""
            for record in pending + [body]:
                record["previous"] = previous
                record.setdefault("version", 1)
                canonical = json.dumps(record, ensure_ascii=False, sort_keys=True,
                                       separators=(",", ":"))
                record["digest"] = hashlib.sha256((previous + canonical).encode("utf-8")).hexdigest()
                line = (json.dumps(record, ensure_ascii=False, sort_keys=True,
                                   separators=(",", ":")) + "\n").encode("utf-8")
                if len(line) > self.MAX_RECORD_BYTES:
                    raise ActionAuditError("private action journal record exceeds its limit")
                encoded += line
                previous = record["digest"]
            if raw_present and info.st_size + len(encoded) > self.SEGMENT_BYTES:
                if cache_hit:
                    # Seal-time full verification: a segment is never sealed
                    # on the strength of the cache alone.
                    _, sealed_tail, _ = self._read_verified(fd)
                    if sealed_tail != cached[5]:
                        raise ActionAuditError("private action journal integrity check failed")
                sealed_count = len(self._sealed_segments())
                target = self._segment_path(sealed_count + 1)
                if target.exists() or target.is_symlink():
                    raise ActionAuditError("private action journal segment already exists")
                os.fsync(fd)
                os.close(fd)
                fd = None
                os.rename(self.path, target)
                self._verified_tail = None
                return False
            if info.st_size + len(encoded) > self.MAX_BYTES:
                raise ActionAuditError("private action journal has reached its size limit")
            os.lseek(fd, 0, os.SEEK_END)
            self._verified_tail = None
            native = native_journal.load()
            if native is not None:
                native.write_fsync(fd, encoded)
            else:
                view = memoryview(encoded)
                while view:
                    written = os.write(fd, view)
                    if written <= 0:
                        raise OSError("short journal write")
                    view = view[written:]
                os.fsync(fd)
            after = os.fstat(fd)
            if after.st_size == info.st_size + len(encoded):
                self._verified_tail = self._stat_key(after) + (previous,)
                self._verified_seals = seals
            return True
        except ActionAuditError:
            self._verified_tail = None
            raise
        except (OSError, ValueError) as exc:
            self._verified_tail = None
            raise ActionAuditError("private action journal could not be committed") from exc
        finally:
            if fd is not None:
                if fcntl is not None:
                    try:
                        fcntl.flock(fd, fcntl.LOCK_UN)
                    except OSError:
                        pass
                os.close(fd)

    @staticmethod
    def _stat_key(info: os.stat_result) -> tuple[int, int, int, int, int]:
        return (info.st_ino, info.st_dev, info.st_size, info.st_mtime_ns, info.st_ctime_ns)

    def _seal_state(self) -> tuple[tuple[str, tuple[int, int, int, int, int]], ...]:
        return tuple((path.name, self._stat_key(path.lstat())) for path in self._sealed_segments())

    def _read_verified(self, fd: int) -> tuple[bytes, str, list[dict[str, Any]]]:
        """Read and fully verify the active file: (raw, chain tail, anchor records)."""
        os.lseek(fd, 0, os.SEEK_SET)
        chunks: list[bytes] = []
        remaining = self.MAX_BYTES + 1
        while remaining:
            chunk = os.read(fd, min(remaining, 64 * 1024))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        raw = b"".join(chunks)
        if len(raw) > self.MAX_BYTES:
            raise ActionAuditError("private action journal is full")
        if raw and not raw.endswith(b"\n"):
            raise ActionAuditError("private action journal has an incomplete record")
        report = self._verify_locked(recent_limit=0, active_raw=raw)
        if report.status == "JOURNAL_INVALID":
            raise ActionAuditError("private action journal integrity check failed")
        previous = "0" * 64
        pending: list[dict[str, Any]] = []
        if not raw:
            try:
                sealed = self._sealed_segments()
                if sealed:
                    sealed_raw = self._read_private_file(sealed[-1])
                    tail, count = self._chain_tail(sealed_raw)
                    pending.append({
                        "kind": "segment", "time": time.time(), "workspace": self.root_id,
                        "sealed_index": len(sealed),
                        "sealed_sha256": hashlib.sha256(sealed_raw).hexdigest(),
                        "sealed_records": count,
                    })
                    previous = tail
            except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
                raise ActionAuditError("sealed journal segments cannot be anchored") from exc
            return raw, previous, pending
        try:
            last_line_start = raw.rfind(b"\n", 0, len(raw) - 1) + 1
            previous = json.loads(raw[last_line_start:])["digest"]
        except (UnicodeError, KeyError, TypeError, ValueError) as exc:
            raise ActionAuditError("private action journal integrity check failed") from exc
        return raw, previous, pending


__all__ = ["ActionAuditError", "ActionAuditJournal", "ActionAuditReport"]
