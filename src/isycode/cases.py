"""Durable, project-scoped case records, independent of agent sessions.

The store handles local metadata only: it does not open referenced files or URLs,
invoke tools, share with a memory service, or check Git. A verified verdict is a
user record against an exact commit, not a result inferred from imported metadata.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
import json
import os
from pathlib import Path, PureWindowsPath
import re
import sqlite3
import stat
import unicodedata
from typing import Iterator
from urllib.parse import urlsplit
from uuid import uuid4

from isycode.platform_storage import held, storage

KINDS = ("security", "regression", "hypothesis")
SEVERITIES = ("", "critical", "high", "medium", "low", "info", "unknown")
VERDICT_OUTCOMES = ("verified", "confirmed", "refuted", "inconclusive", "reopened")
MAX_IMPORT_BYTES = 256 * 1024
MAX_IMPORT_CASES = 200
_MAX_ATTACHMENTS = 200
_SHA = re.compile(r"(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})\Z")
_MAIN = ("main", "refs/heads/main", "origin/main", "refs/remotes/origin/main")
_BIDI = frozenset("\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")


class CaseError(ValueError):
    """Invalid case input or a case not visible in this project."""


@dataclass(frozen=True)
class Evidence:
    text: str
    path: str = ""
    line: int | None = None
    sha: str = ""


@dataclass(frozen=True)
class Fix:
    text: str
    pr_url: str = ""
    merge_sha: str = ""
    target_ref: str = ""


@dataclass(frozen=True)
class Verdict:
    outcome: str
    text: str
    sha: str = ""
    recorded_at: str = ""


@dataclass(frozen=True)
class Case:
    id: str
    kind: str
    title: str
    summary: str = ""
    severity: str = ""
    source: str = ""
    source_id: str = ""
    evidence: tuple[Evidence, ...] = ()
    fixes: tuple[Fix, ...] = ()
    verdicts: tuple[Verdict, ...] = ()

    @property
    def status(self) -> str:
        """Latest recorded outcome, without claiming any commit is current."""
        if self.verdicts:
            return self.verdicts[-1].outcome
        if any(fix.merge_sha and fix.target_ref in _MAIN for fix in self.fixes):
            return "main_review_pending"
        if any(fix.merge_sha for fix in self.fixes):
            return "merged_elsewhere"
        if any(fix.pr_url for fix in self.fixes):
            return "pr_linked"
        if self.fixes:
            return "fix_proposed"
        return "open"

    def status_at(self, sha: str | None) -> str:
        """A checked commit is historical unless it matches the observed tip."""
        if self.status == "verified" and (not sha or self.verdicts[-1].sha != sha.lower()):
            return "verified_historical"
        return self.status


def _text(
    value: object, name: str, limit: int, *, required: bool = False, multiline: bool = False,
) -> str:
    if not isinstance(value, str) or len(value) > limit:
        raise CaseError(f"{name} must be text of at most {limit} characters")
    allowed = "\n\t" if multiline else ""
    if any(
        (unicodedata.category(char) in ("Cc", "Cs", "Zl", "Zp") and char not in allowed)
        or char in _BIDI
        for char in value
    ):
        raise CaseError(f"{name} contains unsupported control characters")
    value = value.strip()
    if required and not value:
        raise CaseError(f"{name} is required")
    return value


def _choice(value: object, name: str, choices: tuple[str, ...]) -> str:
    if not isinstance(value, str) or value not in choices:
        raise CaseError(f"{name} must be one of: {', '.join(choices)}")
    return value


def _sha(value: object, *, required: bool = False) -> str:
    value = _text(value, "commit SHA", 64, required=required)
    if value and not _SHA.fullmatch(value):
        raise CaseError("commit SHA must be a full 40- or 64-character hexadecimal ID")
    return value.lower()


def _base(
    *, kind: object, title: object, summary: object = "", severity: object = "",
    source: object = "", source_id: object = "",
) -> dict[str, str]:
    source = _text(source, "source", 100)
    source_id = _text(source_id, "source ID", 200)
    if bool(source) != bool(source_id):
        raise CaseError("source and source ID must be supplied together")
    return {
        "kind": _choice(kind, "kind", KINDS),
        "title": _text(title, "title", 200, required=True),
        "summary": _text(summary, "summary", 8_000, multiline=True),
        "severity": _choice(severity, "severity", SEVERITIES),
        "source": source,
        "source_id": source_id,
    }


def _evidence(
    *, text: object, path: object = "", line: object = None, sha: object = "",
) -> Evidence:
    path = _text(path, "evidence path", 1_024)
    if path and (
        path.startswith("/") or "\\" in path or PureWindowsPath(path).drive
        or any(part in ("", ".", "..") for part in path.split("/"))
    ):
        raise CaseError("evidence path must be repository-relative")
    if line is not None and (type(line) is not int or not 1 <= line <= 2**31 - 1 or not path):
        raise CaseError("evidence line requires a path and a positive integer")
    return Evidence(_text(text, "evidence text", 8_000, required=True, multiline=True),
                    path, line, _sha(sha))


def _fix(
    *, text: object, pr_url: object = "", merge_sha: object = "", target_ref: object = "",
) -> Fix:
    url = _text(pr_url, "PR URL", 2_048)
    if url:
        try:
            parts = urlsplit(url)
            valid = (
                parts.scheme == "https" and parts.hostname and parts.username is None
                and parts.password is None and not parts.query and not parts.fragment
                and not any(char.isspace() or char == "\\" for char in url)
            )
        except ValueError:
            valid = False
        if not valid:
            raise CaseError("PR URL must be an HTTPS URL without credentials, query or fragment")
    sha = _sha(merge_sha)
    ref = _text(target_ref, "target ref", 250)
    if sha and not ref:
        raise CaseError("a merge commit requires a target ref")
    return Fix(_text(text, "fix text", 8_000, required=True, multiline=True), url, sha, ref)


def _object(value: object, allowed: set[str], required: set[str]) -> dict:
    if not isinstance(value, dict) or not required <= value.keys() or value.keys() - allowed:
        raise CaseError("unexpected fields or missing required fields in case JSON")
    return value


def _array(value: object, name: str, limit: int) -> list:
    if not isinstance(value, list) or len(value) > limit:
        raise CaseError(f"{name} must be an array of at most {limit} entries")
    return value


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise CaseError("duplicate field in case JSON")
        result[key] = value
    return result


_SCHEMA = """
CREATE TABLE IF NOT EXISTS cases (
    id TEXT PRIMARY KEY,
    project TEXT NOT NULL,
    kind TEXT NOT NULL,
    source TEXT NOT NULL,
    source_id TEXT NOT NULL,
    data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS cases_project ON cases(project, kind);
CREATE UNIQUE INDEX IF NOT EXISTS cases_source ON cases(project, source, source_id)
    WHERE source_id <> '';
"""


class CaseStore:
    """A SQLite file in app state with all operations scoped to one project key."""

    def __init__(self, path: str | Path, *, project: str):
        self.path = Path(path)
        self.project = _text(project, "project key", 4_096, required=True)

    @staticmethod
    def _private_regular(path: Path) -> bool:
        try:
            info = path.lstat()
        except FileNotFoundError:
            return False
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not storage.private(path):
            raise CaseError("case database or journal is not a private regular file")
        return True

    @contextmanager
    def _connect(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        if write:
            storage.ensure_directory(self.path.parent)
        if not storage.private(self.path.parent):
            raise CaseError("case database directory is not private")
        # Protect validation and first-open initialization from concurrent app
        # processes, including races with SQLite's temporary journal removal.
        lock = self.path.with_name(self.path.name + ".lock")
        with held(lock):
            with self._open_protected(write=write) as db:
                yield db

    @contextmanager
    def _open_protected(self, *, write: bool) -> Iterator[sqlite3.Connection]:
        if write and not self._private_regular(self.path):
            fd = os.open(
                self.path,
                os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0),
                0o600,
            )
            os.close(fd)
            storage.protect(self.path)
        self._private_regular(self.path)
        for suffix in ("-journal", "-wal", "-shm"):
            self._private_regular(self.path.with_name(self.path.name + suffix))
        # Read-only operations must not create a database or its directory.
        location = str(self.path) if write else self.path.absolute().as_uri() + "?mode=ro"
        db = sqlite3.connect(location, uri=not write, timeout=5)
        try:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, 1):
                raise CaseError("unsupported local case database version")
            if write:
                db.executescript(_SCHEMA)
                if version == 0:
                    db.execute("PRAGMA user_version = 1")
                db.execute("BEGIN IMMEDIATE")
            yield db
            if write:
                db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def _decode(payload: str) -> Case:
        data = json.loads(payload)
        data["evidence"] = tuple(Evidence(**row) for row in data["evidence"])
        data["fixes"] = tuple(Fix(**row) for row in data["fixes"])
        data["verdicts"] = tuple(Verdict(**row) for row in data["verdicts"])
        return Case(**data)

    def _get(self, db: sqlite3.Connection, case_id: str) -> Case | None:
        row = db.execute("SELECT data FROM cases WHERE project = ? AND id = ?",
                         (self.project, case_id)).fetchone()
        return self._decode(row[0]) if row else None

    def _get_required(self, db: sqlite3.Connection, case_id: str) -> Case:
        case = self._get(db, case_id)
        if case is None:
            raise CaseError("case not found in this project")
        return case

    def _save(self, db: sqlite3.Connection, case: Case) -> None:
        db.execute(
            """INSERT INTO cases (id, project, kind, source, source_id, data)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(id) DO UPDATE SET data = excluded.data
               WHERE cases.project = excluded.project""",
            (case.id, self.project, case.kind, case.source, case.source_id,
             json.dumps(asdict(case), ensure_ascii=False, separators=(",", ":"))),
        )

    def _upsert(
        self, db: sqlite3.Connection, fields: dict[str, str],
        evidence: tuple[Evidence, ...] = (), fixes: tuple[Fix, ...] = (),
    ) -> Case:
        previous = None
        if fields["source_id"]:
            row = db.execute(
                "SELECT data FROM cases WHERE project = ? AND source = ? AND source_id = ?",
                (self.project, fields["source"], fields["source_id"]),
            ).fetchone()
            previous = self._decode(row[0]) if row else None
        if previous and previous.kind != fields["kind"]:
            raise CaseError("an existing source ID cannot change case kind")
        unique_evidence = tuple(dict.fromkeys((previous.evidence if previous else ()) + evidence))
        unique_fixes = tuple(dict.fromkeys((previous.fixes if previous else ()) + fixes))
        if len(unique_evidence) > _MAX_ATTACHMENTS or len(unique_fixes) > _MAX_ATTACHMENTS:
            raise CaseError("too many evidence or fix records for this case")
        case = Case(
            id=previous.id if previous else uuid4().hex, **fields,
            evidence=unique_evidence, fixes=unique_fixes,
            verdicts=previous.verdicts if previous else (),
        )
        self._save(db, case)
        return case

    def list_cases(self, kind: str | None = None) -> list[Case]:
        if kind is not None:
            _choice(kind, "kind", KINDS)
        if not self._private_regular(self.path):
            return []
        with self._connect() as db:
            # A process can see the empty file before the creator builds its table.
            ready = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'cases'"
            ).fetchone()
            if not ready:
                return []
            sql = "SELECT data FROM cases WHERE project = ?"
            params = (self.project,)
            if kind is not None:
                sql += " AND kind = ?"
                params += (kind,)
            rows = db.execute(sql + " ORDER BY rowid DESC", params)
            return [self._decode(row[0]) for row in rows]

    def get_case(self, case_id: str) -> Case | None:
        if not self._private_regular(self.path):
            return None
        with self._connect() as db:
            ready = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'cases'"
            ).fetchone()
            return self._get(db, case_id) if ready else None

    def add_case(
        self, *, kind: str, title: str, summary: str = "", severity: str = "",
        source: str = "", source_id: str = "",
    ) -> Case:
        fields = _base(kind=kind, title=title, summary=summary, severity=severity,
                       source=source, source_id=source_id)
        with self._connect(write=True) as db:
            return self._upsert(db, fields)

    def import_json(self, text: str) -> list[Case]:
        """Atomically import case metadata; never accept externally supplied verdicts."""
        if not isinstance(text, str) or len(text) > MAX_IMPORT_BYTES:
            raise CaseError("case JSON exceeds the import size limit")
        try:
            if len(text.encode("utf-8")) > MAX_IMPORT_BYTES:
                raise CaseError("case JSON exceeds the import size limit")
            data = json.loads(text, object_pairs_hook=_unique_json_object)
        except (ValueError, RecursionError) as exc:
            if isinstance(exc, CaseError):
                raise
            raise CaseError("invalid case JSON") from exc
        envelope = _object(data, {"version", "cases"}, {"version", "cases"})
        if type(envelope["version"]) is not int or envelope["version"] != 1:
            raise CaseError("unsupported case import version")
        prepared = []
        required = {"kind", "title", "source", "source_id"}
        for entry in _array(envelope["cases"], "cases", MAX_IMPORT_CASES):
            row = _object(entry, required | {"summary", "severity", "evidence", "fixes"}, required)
            fields = _base(**{
                key: val for key, val in row.items() if key not in {"fixes", "evidence"}
            })
            if not fields["source_id"]:
                raise CaseError("imported cases require a source ID")
            evidence = tuple(
                _evidence(**_object(item, {"text", "path", "line", "sha"}, {"text"}))
                for item in _array(row.get("evidence", []), "evidence", _MAX_ATTACHMENTS)
            )
            fixes = tuple(
                _fix(**_object(item, {"text", "pr_url", "merge_sha", "target_ref"}, {"text"}))
                for item in _array(row.get("fixes", []), "fixes", _MAX_ATTACHMENTS)
            )
            prepared.append((fields, evidence, fixes))
        if not prepared:
            return []
        with self._connect(write=True) as db:
            imported: dict[str, Case] = {}
            for fields, evidence, fixes in prepared:
                case = self._upsert(db, fields, evidence, fixes)
                imported[case.id] = case
            return list(imported.values())

    def add_evidence(
        self, case_id: str, *, text: str, path: str = "", line: int | None = None, sha: str = "",
    ) -> Case:
        evidence = _evidence(text=text, path=path, line=line, sha=sha)
        with self._connect(write=True) as db:
            case = self._get_required(db, case_id)
            return self._upsert_for_id(db, case, evidence=evidence)

    def add_fix(
        self, case_id: str, *, text: str, pr_url: str = "", merge_sha: str = "",
        target_ref: str = "",
    ) -> Case:
        fix = _fix(text=text, pr_url=pr_url, merge_sha=merge_sha, target_ref=target_ref)
        with self._connect(write=True) as db:
            case = self._get_required(db, case_id)
            return self._upsert_for_id(db, case, fix=fix)

    def record_verdict(self, case_id: str, *, outcome: str, text: str, sha: str = "") -> Case:
        outcome = _choice(outcome, "outcome", VERDICT_OUTCOMES)
        text = _text(text, "verdict text", 8_000, required=True, multiline=True)
        sha = _sha(sha, required=outcome == "verified")
        with self._connect(write=True) as db:
            case = self._get_required(db, case_id)
            if case.kind == "security" and outcome not in ("verified", "reopened"):
                raise CaseError("a security case may only be verified against main or reopened")
            verdict = Verdict(outcome, text, sha, datetime.now(timezone.utc).isoformat())
            return self._upsert_for_id(db, case, verdict=verdict)

    def _upsert_for_id(
        self, db: sqlite3.Connection, case: Case, *, evidence: Evidence | None = None,
        fix: Fix | None = None, verdict: Verdict | None = None,
    ) -> Case:
        if evidence is not None and evidence not in case.evidence:
            case = replace(case, evidence=case.evidence + (evidence,))
        if fix is not None and fix not in case.fixes:
            case = replace(case, fixes=case.fixes + (fix,))
        if verdict is not None:
            case = replace(case, verdicts=case.verdicts + (verdict,))
        groups = (case.evidence, case.fixes, case.verdicts)
        if any(len(items) > _MAX_ATTACHMENTS for items in groups):
            raise CaseError("too many evidence, fix or verdict records for this case")
        self._save(db, case)
        return case
