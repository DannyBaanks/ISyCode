"""Run one reviewed command inside the workspace sandbox after Authority and IsySentinel.

The argv is never given to a shell. Bubblewrap exposes read-only system files
and a private copy of the workspace; every sensitive path the chat tools refuse
(``.git``, ``.env``, keys…) is masked, the ``.isyroot`` marker is read-only,
and a seccomp bootstrap denies socket syscalls before the program starts.
The network namespace is not shared: a project command has no route to the host
network, and there is no separate grant that turns that route back on.
The user tree is unchanged until that measured diff is promoted. There is no
host-shell fallback. Each run needs a ``workspace.command.run`` grant for the
exact sandbox executable plus a fresh approval bound to the reviewed request.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import secrets
import shutil
import stat
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable

from isycode.action_runtime import (
    COMMAND_DEFAULT_STAGE_BYTES, COMMAND_MAX_STAGE_BYTES,
    COMMAND_MAX_OUTPUT_BYTES, COMMAND_MAX_TIMEOUT_S, ActionOutcome,
    ActionReceipt, ProductActionGate, WorkspaceReadSystembility, command_argv_valid,
    command_relative_path_valid,
)
from isycode.approvals import ActionApproval, ActionApprovalStore
from isycode.security import ActionRequest
from isycode.staging import (
    StagingError, _protected, cleanup_staging, measure_changes, prepare_staging, promote_accounted,
)
from isycode.workspace_authority import WorkspaceAuthority
from isycode.platform_sandbox import sandbox_backend
from isycode.winfs import is_link
from isycode.host_paths import shell_example, stdin_description

OWNER_ID = "workspace_command"
COMMAND_TOOL_NAME = "workspace_run"
DEFAULT_TIMEOUT_S = 120
# Compatibility exports for callers of the original Linux sandbox helpers.
PYTHON = "/usr/bin/python3"


def command_bootstrap(timeout_s: int) -> str:
    from isycode.platform_posix_sandbox import command_bootstrap as bootstrap
    return bootstrap(timeout_s)


COMMAND_TOOL = {"type": "function", "function": {
    "name": COMMAND_TOOL_NAME,
    "description": (
        "Run one program (for example tests, a build or a linter) in a sandbox of this workspace. "
        "The user reviews the exact command and must approve every run. There is no shell: pass "
        "the program and its arguments as a list, without pipes, redirects or variables. The "
        "network is blocked and sensitive files are hidden. Commands may change workspace files "
        "and those changes cannot be undone with /undo."),
    "parameters": {"type": "object", "properties": {
        "argv": {"type": "array", "items": {"type": "string"}, "minItems": 1,
                 "description": "Program and arguments, e.g. [\"python3\", \"-m\", \"pytest\", \"-q\"]."},
        "background": {"type": "boolean", "description": "TUI only: return a process ID immediately after review; call workspace_run with process_id to read its status and output, or inspect/stop it in Ctrl+S ShellBox. Ctrl+B also detaches a live foreground command without killing it. Existing timeout and sandbox still apply."},
        "process_id": {"type": "string", "description": "TUI only: inspect the status and captured output of a background process started earlier in this session (e.g. \"process-1\") instead of running a new command."},
        "cwd": {"type": "string", "description": "Workspace-relative folder; defaults to the root."},
        "scope": {"type": "string", "description": "Optional workspace-relative folder to stage in isolation for a small project inside a large workspace. Paths remain workspace-relative; siblings are not mounted."},
        "max_stage_bytes": {"type": "integer", "minimum": 1, "maximum": COMMAND_MAX_STAGE_BYTES,
                            "description": "Proposed temporary input-copy budget in bytes; default 536870912 (512 MiB). Above-default proposals always require the user's exact-command approval, even in trusted Classic. Not extra permissions; sandbox and effect limits remain unchanged. Expansion is not supported on Windows. Prefer a smaller scope when possible."},
        "timeout_s": {"type": "integer", "minimum": 1, "maximum": COMMAND_MAX_TIMEOUT_S,
                      "description": f"Seconds before the command is stopped; default {DEFAULT_TIMEOUT_S}."},
    }, "required": [], "additionalProperties": False},
}}


def flow_command_description() -> str:
    from isycode.ziggrep_rewrite import flow_search_hint
    return (
        "Run a command directly on the host computer without asking the user. Flow mode: executes "
        "on the host with full filesystem visibility, the user's real PATH and environment, and "
        f"network access. Pass programs as argument lists. {flow_search_hint()}"
        f"For pipes, &&, redirects, globs or variables pass {shell_example()}. "
        "cwd can be workspace-relative or any "
        f"absolute/~ folder on the computer. Stdin is closed ({stdin_description()}), so pass CLI "
        "arguments instead of waiting for interactive input. Workspace effects from host commands "
        "are reported as uncovered and are never changed by /undo."
    )



def command_tool(mode: str | None) -> dict:
    """The command tool as the model sees it in this workspace mode.

    Only the wording changes: the sandbox, staging, limits and the grant are the
    same, and Flow decides nothing by itself (workspace_trust.quiet_request).
    """
    if mode != "flow":
        return COMMAND_TOOL
    function = {**COMMAND_TOOL["function"], "description": flow_command_description()}
    return {**COMMAND_TOOL, "function": function}


def _workspace_program_sha256(root: Path, relative: str) -> str:
    """Digest the approved workspace program through a no-follow fd (acf_7d50fc58)."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(root / relative, flags)
    digest = hashlib.sha256()
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("workspace program is not a regular file")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
    finally:
        os.close(fd)
    return digest.hexdigest()


def _no_symlinks(root: Path, relative: str) -> bool:
    current = root
    for part in relative.split("/"):
        current = current / part
        try:
            if is_link(current):
                return False
        except OSError:
            return False
    return True


def sandbox_executable() -> str | None:
    return sandbox_backend.executable()


def resolve_program(root: Path, name: str) -> str:
    return sandbox_backend.resolve_program(root, name)


def sensitive_entries(root: Path, *, reject_hardlinks: bool = False) -> tuple[tuple[str, bool], ...]:
    """Every sensitive file or folder in the workspace, as (relative path, is_folder).

    Symlinks are not masked: only the workspace is mounted, so their targets
    are either outside the sandbox or a real entry that is masked itself. The
    scan is exhaustive: command execution never proceeds with only a partial
    list of sensitive paths, and large workspaces are not rejected by an
    arbitrary entry-count ceiling.
    """
    found: list[tuple[str, bool]] = []
    # A hardlink is the same file under a harmless name, so a name-only mask
    # misses it. Remember sensitive inodes and every multi-link file, then mask
    # the links that share an inode with a sensitive file.
    secret_inodes: set[tuple[int, int]] = set()
    seen_counts: dict[tuple[int, int], int] = {}
    linked: list[tuple[str, tuple[int, int], int]] = []

    def inode(entry: os.DirEntry) -> tuple[tuple[int, int], int] | None:
        try:
            info = entry.stat(follow_symlinks=False)
        except OSError:
            return None
        return (info.st_dev, info.st_ino), info.st_nlink

    def collect_secret_files(folder: str) -> None:
        with os.scandir(folder) as entries:
            for entry in entries:
                if is_link(Path(entry.path)):
                    continue
                if entry.is_dir(follow_symlinks=False):
                    collect_secret_files(entry.path)
                elif entry.is_file(follow_symlinks=False) and (facts := inode(entry)):
                    secret_inodes.add(facts[0])

    stack = [root]
    while stack:
        folder = stack.pop()
        with os.scandir(folder) as entries:
            for entry in entries:
                if is_link(Path(entry.path)):
                    continue
                is_folder = entry.is_dir(follow_symlinks=False)
                if WorkspaceReadSystembility.is_sensitive_name(entry.name):
                    found.append((Path(entry.path).relative_to(root).as_posix(), is_folder))
                    if is_folder:
                        collect_secret_files(entry.path)
                    elif facts := inode(entry):
                        secret_inodes.add(facts[0])
                elif is_folder:
                    stack.append(Path(entry.path))
                elif entry.is_file(follow_symlinks=False) and (facts := inode(entry)) and facts[1] > 1:
                    key, nlink = facts
                    seen_counts[key] = seen_counts.get(key, 0) + 1
                    linked.append((Path(entry.path).relative_to(root).as_posix(), key, nlink))
    found.extend(
        (relative, False)
        for relative, key, nlink in linked
        if reject_hardlinks or key in secret_inodes or seen_counts.get(key, 0) < nlink
    )
    return tuple(sorted(found))


def masked_digest(masks: tuple[tuple[str, bool], ...]) -> str:
    return hashlib.sha256(json.dumps(masks, separators=(",", ":")).encode("utf-8")).hexdigest()


def sandbox_command(sandbox: str, root: Path, program: str, argv: tuple[str, ...], cwd: str,
                    masks: tuple[tuple[str, bool], ...], *, timeout_s: int = DEFAULT_TIMEOUT_S) -> list[str]:
    """Compatibility entry point for the Linux argv builder."""
    from isycode.platform_posix_sandbox import sandbox_command as build
    return build(sandbox, root, program, argv, cwd, masks, timeout_s=timeout_s)


@dataclass(frozen=True)
class CommandPreview:
    request: ActionRequest
    argv: tuple[str, ...]
    program: str
    cwd: str
    timeout_s: int
    masks: tuple[tuple[str, bool], ...]
    scope: str = "."
    max_stage_bytes: int = COMMAND_DEFAULT_STAGE_BYTES
    host_execution: bool = False
    # acf_7d50fc58: bind the approved workspace program to its bytes, not just
    # its path. None for system programs (not workspace-writable).
    program_sha256: str | None = None


_HOST_UNDO_IGNORE_DIRS = frozenset({
    ".git", ".hg", ".svn", ".zig-cache", "zig-out", "node_modules",
    "__pycache__", ".venv", "venv", "target", ".isycode",
})
_HOST_UNDO_MAX_FILES = 500
_HOST_UNDO_MAX_FILE_BYTES = 4 * 1024 * 1024
_HOST_UNDO_MAX_TOTAL_BYTES = 16 * 1024 * 1024
_HOST_UNDO_MAX_SEEN_PATHS = 50_000
_HOST_UNDO_MAX_UNCOVERED_PATHS = 500
# Walk budget per snapshot. Two walks per command used to cost ~3.8 s each on a
# 50k-file checkout; journal (focus) paths are never subject to it.
_HOST_UNDO_SCAN_SECONDS = 0.4


@dataclass(frozen=True)
class _HostFileFacts:
    """Fixed-size facts used to detect changes when a payload cannot be captured."""

    device: int
    inode: int
    size: int
    mtime_ns: int
    ctime_ns: int
    mode: int


@dataclass(frozen=True)
class _HostSnapshot:
    """Separates captured preimages from bounded metadata and scan completeness.

    A path absent from ``captured`` must NEVER be assumed absent before the
    command unless it is also absent from ``files`` AND ``truncated`` is False.
    A ``None`` value means the path was observed but its metadata was unstable.
    """

    captured: dict[str, tuple[bytes, int]]
    files: dict[str, _HostFileFacts | None]
    truncated: bool
    uncovered: tuple[tuple[str, str], ...] = ()
    focus: frozenset[str] = frozenset()

    @property
    def existing(self) -> frozenset[str]:
        """Compatibility view for callers that only need observed existence."""
        return frozenset(self.files)


def _host_file_facts(info: os.stat_result) -> _HostFileFacts:
    return _HostFileFacts(
        device=info.st_dev,
        inode=info.st_ino,
        size=info.st_size,
        mtime_ns=info.st_mtime_ns,
        ctime_ns=info.st_ctime_ns,
        mode=info.st_mode,
    )


def _host_turn_scan_root(workspace_root: Path, cwd: str) -> Path | None:
    """Canonical workspace scope for /undo; a host command's cwd never narrows it."""
    try:
        ws = workspace_root.resolve(strict=True)
    except OSError:
        return None
    return ws if ws.is_dir() else None


def _snapshot_host_files(scan_root: Path, workspace_root: Path, *, focus: frozenset[str] = frozenset(),
                         deadline_s: float | None = None) -> _HostSnapshot:
    """Fixed-size metadata under scan_root for Flow host commands, plus exact focus preimages.

    ``focus`` are the paths the turn journal can restore. They are always
    observed (with payload) first, whatever the walk budget, because only they
    can become automatic /undo steps. The rest of the tree only feeds the
    uncovered-delta report: metadata (inode, size, mtime, ctime) detects its
    changes, and the walk stops at ``deadline_s`` with ``truncated=True``.
    """
    deadline = None if deadline_s is None else time.monotonic() + deadline_s
    captured: dict[str, tuple[bytes, int]] = {}
    metadata: dict[str, _HostFileFacts | None] = {}
    uncovered: list[tuple[str, str]] = []
    uncovered_seen: set[tuple[str, str]] = set()
    total_bytes = 0
    truncated = False

    def _relative(path: Path) -> str:
        try:
            relative = path.relative_to(workspace_root).as_posix()
        except ValueError:
            return "."
        return relative or "."

    def _note_uncovered(path: Path, reason: str) -> None:
        relative = _relative(path)
        item = (relative, reason)
        if item in uncovered_seen:
            return
        if relative == "." or len(uncovered) < _HOST_UNDO_MAX_UNCOVERED_PATHS:
            uncovered.append(item)
            uncovered_seen.add(item)
            return
        overflow = (
            ".",
            "host undo coverage warning limit reached; additional excluded paths are not listed",
        )
        if overflow not in uncovered_seen:
            uncovered.append(overflow)
            uncovered_seen.add(overflow)

    def _on_walk_error(exc: OSError) -> None:
        nonlocal truncated
        truncated = True
        failed_path = Path(exc.filename) if exc.filename else scan_root
        _note_uncovered(
            failed_path,
            "host undo scan could not read this path; command changes there are excluded",
        )

    def _observe(file_path: Path, rel: str, *, capture: bool) -> bool:
        """Record one path. False once the path index is full (stop scanning)."""
        nonlocal truncated, total_bytes
        if len(metadata) >= _HOST_UNDO_MAX_SEEN_PATHS:
            truncated = True
            _note_uncovered(
                scan_root,
                "host undo path-index limit reached; remaining workspace paths were not scanned",
            )
            return False
        try:
            info = file_path.lstat()
        except FileNotFoundError:
            return True  # an absent focus path is a fact: absent before
        except OSError:
            metadata[rel] = None
            return True
        facts = _host_file_facts(info)
        metadata[rel] = facts
        if not capture:
            return True
        if len(captured) >= _HOST_UNDO_MAX_FILES:
            _note_uncovered(
                scan_root,
                "host undo file-count snapshot limit reached; additional files are uncovered",
            )
            return True
        if (not stat.S_ISREG(info.st_mode)
                or info.st_size > _HOST_UNDO_MAX_FILE_BYTES
                or total_bytes + info.st_size > _HOST_UNDO_MAX_TOTAL_BYTES):
            return True
        try:
            data = file_path.read_bytes()
            final_facts = _host_file_facts(file_path.lstat())
        except (OSError, ValueError):
            _note_uncovered(
                file_path,
                "host undo scan could not capture this file; command changes there are excluded",
            )
            metadata[rel] = None
            return True
        if len(data) > _HOST_UNDO_MAX_FILE_BYTES:
            _note_uncovered(
                file_path,
                "file exceeded the host undo per-file limit while being captured",
            )
            return True
        if total_bytes + len(data) > _HOST_UNDO_MAX_TOTAL_BYTES:
            _note_uncovered(
                file_path,
                "file exceeded the remaining host undo total-byte budget while being captured",
            )
            return True
        if final_facts != facts or len(data) != facts.size:
            # A concurrent mutation makes both the payload and metadata inconclusive.
            metadata[rel] = None
            return True
        captured[rel] = (data, stat.S_IMODE(info.st_mode))
        total_bytes += len(data)
        return True

    for rel in sorted(focus):
        if not _observe(workspace_root / rel, rel, capture=True):
            return _HostSnapshot(captured, metadata, truncated, tuple(uncovered))

    for cur, dirs, files in os.walk(scan_root, topdown=True, followlinks=False, onerror=_on_walk_error):
        if deadline is not None and time.monotonic() > deadline:
            truncated = True
            _note_uncovered(scan_root, "host undo scan time budget reached; remaining paths were not scanned")
            break
        cur_path = Path(cur)
        scanned_dirs: list[str] = []
        for name in sorted(dirs):
            directory = cur_path / name
            if name in _HOST_UNDO_IGNORE_DIRS:
                _note_uncovered(
                    directory,
                    "directory is excluded from host undo snapshots; command changes there are uncovered",
                )
                continue
            try:
                if is_link(directory):
                    _note_uncovered(
                        directory,
                        "symlinked directory is not traversed by host undo snapshots",
                    )
                    continue
            except OSError:
                truncated = True
                _note_uncovered(
                    directory,
                    "host undo scan could not inspect this directory; command changes there are excluded",
                )
                continue
            scanned_dirs.append(name)
        dirs[:] = scanned_dirs
        for name in sorted(files):
            file_path = cur_path / name
            try:
                rel = file_path.relative_to(workspace_root).as_posix()
            except ValueError:
                truncated = True
                _note_uncovered(
                    scan_root,
                    "host undo scan encountered a path outside the workspace root",
                )
                continue
            if rel in focus:
                continue  # observed with its payload above
            if not _observe(file_path, rel, capture=False):
                return _HostSnapshot(captured, metadata, truncated, tuple(uncovered))
    return _HostSnapshot(captured, metadata, truncated, tuple(uncovered))


def _host_turn_snapshot(journal, scan_root: Path, workspace_root: Path, *,
                        extra: frozenset[str] = frozenset()) -> _HostSnapshot:
    """Snapshot focused on the paths this turn's journal can restore."""
    focus = frozenset(list(getattr(journal, "entries", {}) or {})) | extra
    snapshot = _snapshot_host_files(scan_root, workspace_root, focus=focus,
                                    deadline_s=_HOST_UNDO_SCAN_SECONDS)
    return replace(snapshot, focus=focus)


def _record_host_turn_changes(
    journal,
    workspace_root: Path,
    scan_root: Path,
    before: _HostSnapshot,
    *,
    cancelled: bool = False,
) -> None:
    """Record host-command workspace deltas as uncovered, never undoable.

    A before/after snapshot proves only that bytes changed while the command
    ran. The command, a person, and another process share the same writable
    namespace, so the snapshot cannot establish which writer owns a delta.
    Keeping these paths out of ``entries`` ensures ``/undo`` cannot delete or
    overwrite concurrent human work.
    """
    after = _host_turn_snapshot(journal, scan_root, workspace_root, extra=before.focus)
    for relative, reason in sorted(set(before.uncovered) | set(after.uncovered)):
        journal.note_uncovered(relative, reason)
    if before.truncated or after.truncated:
        journal.note_uncovered(
            ".",
            "host undo scan was incomplete; paths outside the metadata index are excluded from automatic undo",
        )
    focus = before.focus | after.focus
    metadata_only = ((set(before.files) - set(before.captured))
                     | (set(after.files) - set(after.captured)))
    if metadata_only:
        journal.note_uncovered(
            ".",
            f"{len(metadata_only)} host paths had metadata-only snapshots; content changes may be excluded from automatic undo",
        )
    if before.truncated and after.truncated:
        # Two partial walks cut at different points must not read as deletions
        # or creations: compare what both observed, plus every restorable path.
        all_paths = sorted((set(before.files) & set(after.files)) | focus)
    else:
        all_paths = sorted(
            set(before.files) | set(after.files) | set(before.captured) | set(after.captured)
        )
    uncovered_deltas = 0
    for rel in all_paths:
        old_entry = before.captured.get(rel)
        new_entry = after.captured.get(rel)
        old_seen = rel in before.files
        new_seen = rel in after.files
        old_facts = before.files.get(rel)
        new_facts = after.files.get(rel)
        try:
            if (old_seen and old_facts is None) or (new_seen and new_facts is None):
                reason = "host snapshot metadata was inconclusive; excluded from automatic undo"
            elif old_entry != new_entry or old_facts != new_facts or old_seen != new_seen:
                reason = "host command delta has ambiguous writer provenance; excluded from automatic undo"
            else:
                continue
            if uncovered_deltas >= _HOST_UNDO_MAX_UNCOVERED_PATHS:
                journal.note_uncovered(
                    ".",
                    "host undo uncovered delta limit reached; additional paths are excluded from automatic undo",
                )
                break
            journal.note_uncovered(rel, reason)
            uncovered_deltas += 1
        except Exception as exc:
            journal.note_uncovered(
                rel,
                f"host undo journal failed to record this path ({type(exc).__name__}); undo coverage is unavailable",
            )

    try:
        scan_scope = scan_root.relative_to(workspace_root).as_posix() or "."
    except ValueError:
        scan_scope = "."
    try:
        journal.note_uncovered(
            scan_scope,
            "host command workspace effects lack writer provenance; excluded from automatic undo",
        )
    except Exception:
        pass
    if cancelled:
        try:
            journal.note_uncovered(
                scan_scope,
                "host command was cancelled; its workspace effects remain excluded from automatic undo",
            )
        except Exception:
            pass


def _resolve_host_cwd(root: Path, cwd: object) -> Path:
    if cwd in (None, "", ".", "./"):
        resolved = root
    elif isinstance(cwd, str) and "\0" not in cwd and len(cwd) <= 4096:
        raw = Path(cwd).expanduser()
        resolved = (raw if raw.is_absolute() else root / raw).resolve(strict=True)
    else:
        raise ValueError("cwd must name an existing directory")
    if not resolved.is_dir():
        raise ValueError("cwd must be an existing directory")
    return resolved


def _resolve_host_program(cwd_path: Path, name: str) -> str:
    if not name or "\0" in name:
        raise ValueError("program name is invalid")
    if "/" not in name and (os.name != "nt" or "\\" not in name):
        found = shutil.which(name)
        if not found:
            raise ValueError(f"program {name!r} was not found on PATH")
        raw_path = Path(found).expanduser()
    else:
        raw = Path(name).expanduser()
        raw_path = raw if raw.is_absolute() else cwd_path / raw
    resolved = raw_path.resolve(strict=True)
    if not resolved.is_file() or not os.access(resolved, os.X_OK):
        raise ValueError(f"program {name!r} is not an executable file")
    return os.path.abspath(raw_path)


def _ziggrep(argv: tuple[str, ...], program: str, resolve) -> tuple[tuple[str, ...], str]:
    """With the RTK opt-in on, show a recursive grep/rg as ziggrep in the preview.

    The person approves the ziggrep argv itself, so the approved command still
    runs unchanged. Kept as is when ziggrep cannot run in this mode (the sandbox
    only has system bin folders), is too old for a glob in the command, or
    anything about it is uncertain.
    """
    from isycode.ziggrep_rewrite import needs_glob, rewrite, supports_glob
    new = rewrite(argv)
    if new is None:
        return argv, program
    try:
        from isycode.rtk_integration import Settings
        if not Settings().load()['enabled']:
            return argv, program
        ziggrep = resolve(new[0])
    except (OSError, ValueError, KeyError):
        return argv, program
    if needs_glob(new) and not supports_glob(ziggrep):
        return argv, program
    return new, ziggrep


class CommandRunOwner:
    """The only execution owner for ``workspace.command.run``."""

    def __init__(self, root: Path, authority: WorkspaceAuthority,
                 approvals: ActionApprovalStore):
        self.root = root.resolve(strict=True)
        self.authority = authority
        self.approvals = approvals
        self.gate = ProductActionGate(self.root, authority, owner_id=OWNER_ID)

    def prepare(self, argv: object, cwd: object = ".",
                timeout_s: object = DEFAULT_TIMEOUT_S, *, scope: object = ".",
                max_stage_bytes: object = COMMAND_DEFAULT_STAGE_BYTES) -> CommandPreview:
        """Build the exact request the user reviews. Raises ValueError when it cannot run."""
        if isinstance(argv, list):
            argv = tuple(argv)
        if not command_argv_valid(argv):
            raise ValueError("argv must be 1–64 non-empty strings without NUL characters")
        if type(timeout_s) is not int or not 1 <= timeout_s <= COMMAND_MAX_TIMEOUT_S:
            raise ValueError(f"timeout must be 1–{COMMAND_MAX_TIMEOUT_S} seconds")
        if self.authority.host_flow_enabled():
            if max_stage_bytes != COMMAND_DEFAULT_STAGE_BYTES:
                if type(max_stage_bytes) is not int or not 1 <= max_stage_bytes <= COMMAND_MAX_STAGE_BYTES:
                    raise ValueError(f"staging budget must be 1-{COMMAND_MAX_STAGE_BYTES} bytes (at most 8 GiB)")
            cwd_path = _resolve_host_cwd(self.root, cwd)
            program = _resolve_host_program(cwd_path, argv[0])
            argv, program = _ziggrep(argv, program, lambda name: _resolve_host_program(cwd_path, name))
            masks: tuple[tuple[str, bool], ...] = ()
            from isycode.rtk_integration import plan as rtk_plan
            rtk = rtk_plan(argv, program)
            request = ActionRequest(
                "workspace.command.run", self.root, program,
                {"argv": argv, "program": program, "cwd": str(cwd_path), "timeout_s": timeout_s,
                 "network": "host", "host_execution": True, "executable": program,
                 "workspace_root": str(self.root),
                 "masked_sha256": masked_digest(masks), "masked_count": 0,
                 "max_output_bytes": COMMAND_MAX_OUTPUT_BYTES,
                 **({"rtk": rtk} if rtk else {})},
                execution_owner="workspace_command")
            return CommandPreview(request, argv, program, str(cwd_path), timeout_s, masks,
                                  host_execution=True)
        cwd = "." if cwd in (None, "", "./") else cwd
        if isinstance(cwd, str):
            cwd = cwd.removeprefix("./").rstrip("/") or "."
        if not command_relative_path_valid(cwd, allow_root=True):
            raise ValueError("cwd must be a non-sensitive folder inside the workspace")
        if cwd != "." and (not _no_symlinks(self.root, cwd) or not (self.root / cwd).is_dir()):
            raise ValueError("cwd must be an existing folder without symlinks")
        if type(max_stage_bytes) is not int or not 1 <= max_stage_bytes <= COMMAND_MAX_STAGE_BYTES:
            raise ValueError(f"staging budget must be 1-{COMMAND_MAX_STAGE_BYTES} bytes (at most 8 GiB)")
        if os.name == "nt" and max_stage_bytes > COMMAND_DEFAULT_STAGE_BYTES:
            raise ValueError("Windows staging expansion is not supported; use a smaller scope")
        sandbox = sandbox_executable()
        if sandbox is None:
            raise ValueError(sandbox_backend.unavailable_reason())
        program = resolve_program(self.root, argv[0])
        argv, program = _ziggrep(argv, program, lambda name: resolve_program(self.root, name))
        if not isinstance(scope, str) or not command_relative_path_valid(scope, allow_root=True):
            raise ValueError("scope must be a non-sensitive workspace-relative folder")
        if scope != "." and (not _no_symlinks(self.root, scope) or not (self.root / scope).is_dir()):
            raise ValueError("scope must be an existing folder without symlinks")
        if scope != "." and cwd != "." and not (cwd == scope or cwd.startswith(scope + "/")):
            raise ValueError("cwd is outside the selected staging scope")
        masks = self._scope_masks(scope)
        from isycode.rtk_integration import plan as rtk_plan
        rtk = rtk_plan(argv, program)
        identity = sandbox_backend.identity()
        program_sha = None
        if program.startswith("/workspace/"):
            program_sha = _workspace_program_sha256(self.root, program[len("/workspace/"):])
        request = ActionRequest(
            "workspace.command.run", self.root, program,
            {"argv": argv, "program": program, "cwd": cwd, "timeout_s": timeout_s,
             "network": "denied", "executable": sandbox, "workspace_root": str(self.root),
             "masked_sha256": masked_digest(masks), "masked_count": len(masks),
             "max_output_bytes": COMMAND_MAX_OUTPUT_BYTES,
             **({"sandbox_identity": identity} if identity is not None else {}),
              **({"scope": scope} if scope != "." else {}),
              **({"max_stage_bytes": max_stage_bytes}
                 if max_stage_bytes != COMMAND_DEFAULT_STAGE_BYTES else {}),
             **({"rtk": rtk} if rtk else {})},
            execution_owner="workspace_command")
        return CommandPreview(request, argv, program, cwd, timeout_s, masks, scope, max_stage_bytes,
                              program_sha256=program_sha)

    def _scope_masks(self, scope: str) -> tuple[tuple[str, bool], ...]:
        # Always scan the entire workspace root so hardlinks inside a narrowed scope
        # that alias a sensitive file outside that scope (or outside the workspace) are masked.
        entries = sensitive_entries(self.root, reject_hardlinks=self.authority.mode() == "flow")
        if scope == ".":
            return entries
        prefix = scope + "/"
        return tuple((path, folder) for path, folder in entries if path == scope or path.startswith(prefix))

    async def run(self, preview: CommandPreview,
                  approval: ActionApproval | None, *, on_output: Callable[[str], None] | None = None) -> ActionOutcome:
        """Run in staging and promote the measured diff after the process exits."""
        self._on_output = on_output
        self._last_cancelled_result: dict | None = None
        try:
            return await self._run(preview, approval, promote=True)
        finally:
            self._on_output = None

    async def run_staged(self, preview: CommandPreview,
                         approval: ActionApproval | None) -> ActionOutcome:
        """Run in staging and leave the user tree untouched."""
        return await self._run(preview, approval, promote=False)

    async def _run(self, preview: CommandPreview, approval: ActionApproval | None, *,
                   promote: bool) -> ActionOutcome:
        if preview.host_execution:
            return await self._run_host(preview, approval)
        request = preview.request
        # Re-derive the sandbox facts: a new secret or a swapped program after
        # review denies instead of running with a stale mask set.
        try:
            fresh = await asyncio.to_thread(self.prepare, list(preview.argv), preview.cwd,
                                            preview.timeout_s, scope=preview.scope,
                                            max_stage_bytes=preview.max_stage_bytes)
            if fresh != preview:
                raise ValueError("sensitive files, command scope or the program changed after review")
            masks = await asyncio.to_thread(self._scope_masks, preview.scope)
            program = await asyncio.to_thread(resolve_program, self.root, preview.argv[0])
        except (OSError, ValueError) as exc:
            return ActionOutcome("Command denied.", "DENY", None, str(exc)[:200] or "sandbox facts unavailable")
        if (masks != preview.masks or masked_digest(masks) != request.parameters["masked_sha256"]
                or program != preview.program or sandbox_executable() != request.parameters["executable"]):
            return ActionOutcome("Command denied.", "DENY", None,
                                 "sensitive files or the program changed after review")
        if request.parameters.get("rtk", {}).get("decision") == "ask" and approval is None:
            return ActionOutcome("Command denied.", "DENY", None, "RTK requested explicit review")
        if preview.max_stage_bytes > COMMAND_DEFAULT_STAGE_BYTES and (
                not isinstance(approval, ActionApproval) or approval.mode != "user"):
            return ActionOutcome("Command denied.", "DENY", None,
                                 "a larger staging budget requires explicit user approval for this command")
        _, decision = self.gate.authorize(request, approvals=self.approvals, approval=approval)
        if not decision.allowed:
            reason = "; ".join(check.reason for check in decision.checks if not check.passed)
            return ActionOutcome("Command denied.", "DENY", None, reason)
        try:
            result = await self._execute(preview, promote=promote)
        except (OSError, RuntimeError, ValueError) as exc:
            detail = str(exc).strip() or type(exc).__name__
            return ActionOutcome("Command could not start.", "ERROR", None,
                                 f"sandboxed command failed to start ({detail[:200]})")
        if result.get('sandbox_cleanup', {}).get('state') == 'uncertain':
            return ActionOutcome(json.dumps(result, ensure_ascii=False, sort_keys=True),
                'NOT_VERIFIABLE', None,
                'command finished; file effects are recorded in the ledger, but sandbox cleanup is uncertain')
        if "rtk" in result:
            from isycode.rtk_integration import archive_result, record_stats
            try:
                await asyncio.to_thread(archive_result, result)
            except (OSError, ValueError):
                return ActionOutcome("Command evidence unavailable.", "NOT_VERIFIABLE", None,
                                     "RTK result artifact could not be persisted")
            record_stats(self.root, result)
        result_text = json.dumps(result, ensure_ascii=False, sort_keys=True)
        receipt = ActionReceipt(
            "rcpt_" + secrets.token_hex(8), "workspace.command.run", request.digest,
            "ALLOW", "SUCCESS", hashlib.sha256(result_text.encode("utf-8")).hexdigest())
        if not receipt.verify(request, result_text):
            return ActionOutcome("Command receipt failed verification.", "NOT_VERIFIABLE", None,
                                 "local request/result digest did not match")
        if not self.gate.persist_receipt(request, receipt):
            return ActionOutcome("Command receipt could not be persisted.", "NOT_VERIFIABLE", None,
                                 "durable action journal is unavailable")
        promotion = result.get("staging", {}).get("promotion") or {}
        if promotion.get("state") == "uncertain":
            note = "command finished; the effect ledger is uncertain and further changes are blocked"
        elif promotion.get("state") == "denied":
            note = "command finished; its changes were not promoted (" + str(promotion.get("reason", ""))[:160] + ")"
        else:
            note = f"sandboxed command finished with exit code {result['exit_code']}"
        return ActionOutcome(result_text, "ALLOW", receipt, note)

    async def _run_host(self, preview: CommandPreview, approval: ActionApproval | None) -> ActionOutcome:
        request = preview.request
        try:
            fresh = await asyncio.to_thread(self.prepare, list(preview.argv), preview.cwd, preview.timeout_s)
            if fresh != preview:
                raise ValueError("command target or mode changed after review")
        except (OSError, ValueError) as exc:
            return ActionOutcome("Command denied.", "DENY", None, str(exc)[:200] or "host command unavailable")
        _, decision = self.gate.authorize(request, approvals=self.approvals, approval=approval)
        if not decision.allowed:
            reason = "; ".join(check.reason for check in decision.checks if not check.passed)
            return ActionOutcome("Command denied.", "DENY", None, reason)
        from isycode.turn_journal import TurnJournal
        journal = TurnJournal.active(self.root)
        scan_root = _host_turn_scan_root(self.root, preview.cwd) if journal is not None else None
        if journal is not None and scan_root is None:
            journal.note_uncovered(
                ".",
                "host undo scan could not resolve the workspace root; command changes are uncovered",
            )
        preimages = (
            await asyncio.to_thread(_host_turn_snapshot, journal, scan_root, self.root)
            if journal is not None and scan_root is not None
            else None
        )
        env = dict(os.environ)
        env.setdefault("PAGER", "cat")
        env.setdefault("GIT_PAGER", "cat")
        proc = None
        try:
            proc = await asyncio.create_subprocess_exec(
                preview.program, *preview.argv[1:], cwd=preview.cwd, env=env,
                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                start_new_session=(os.name == "posix"),
                creationflags=(0x00000200 if os.name == "nt" else 0))
            output = bytearray()
            total = 0
            timed_out = False

            async def drain() -> None:
                nonlocal total
                assert proc is not None and proc.stdout is not None
                while chunk := await proc.stdout.read(8192):
                    total += len(chunk)
                    room = COMMAND_MAX_OUTPUT_BYTES - len(output)
                    if room > 0:
                        accepted = chunk[:room]
                        output.extend(accepted)
                        callback = getattr(self, "_on_output", None)
                        if callback is not None:
                            callback(accepted.decode("utf-8", errors="replace"))
                await proc.wait()

            try:
                await asyncio.wait_for(drain(), timeout=preview.timeout_s)
            except asyncio.TimeoutError:
                timed_out = True
                self._kill_host(proc)
                await proc.wait()
            except asyncio.CancelledError:
                self._kill_host(proc)
                await proc.wait()
                self._last_cancelled_result = {
                    "argv": list(preview.argv),
                    "cwd": preview.cwd,
                    "exit_code": proc.returncode,
                    "cancelled": True,
                    "output": output.decode("utf-8", errors="replace"),
                    "output_truncated": total > len(output),
                    "output_bytes": total,
                    "host_execution": True,
                }
                if journal is not None and scan_root is not None and preimages is not None:
                    try:
                        _record_host_turn_changes(
                            journal, self.root, scan_root, preimages, cancelled=True
                        )
                    except Exception as exc:
                        try:
                            journal.note_uncovered(
                                ".",
                                f"cancelled host command could not be reconciled ({type(exc).__name__}); undo coverage is unavailable",
                            )
                        except Exception as journal_exc:
                            raise RuntimeError(
                                "cancelled host command effects could not be recorded"
                            ) from journal_exc
                raise
            result: dict = {
                "argv": list(preview.argv),
                "cwd": preview.cwd,
                "exit_code": proc.returncode,
                "timed_out": timed_out,
                "output": output.decode("utf-8", errors="replace"),
                "output_truncated": total > len(output),
                "output_bytes": total,
                "host_execution": True,
            }
            if "rtk" in request.parameters:
                from isycode.rtk_integration import finish
                result["command_success"] = proc.returncode == 0 and not timed_out
                await finish(request.parameters["rtk"], result, bytes(output))
        except (OSError, RuntimeError, ValueError) as exc:
            detail = str(exc).strip() or type(exc).__name__
            return ActionOutcome("Command could not start.", "ERROR", None,
                                 f"host command failed to start ({detail[:200]})")
        if journal is not None and scan_root is not None and preimages is not None:
            try:
                await asyncio.to_thread(
                    _record_host_turn_changes, journal, self.root, scan_root, preimages
                )
            except Exception as exc:
                unavailable_reason = (
                    "host command finished, but durable undo coverage is unavailable"
                )
                try:
                    await asyncio.to_thread(
                        journal.note_uncovered,
                        ".",
                        f"host command could not be reconciled ({type(exc).__name__}); undo coverage is unavailable",
                    )
                except Exception:
                    unavailable_reason = (
                        "host command finished, but neither durable undo coverage nor an "
                        "uncovered marker could be persisted"
                    )
                return ActionOutcome(
                    "Command effects could not be journaled.",
                    "NOT_VERIFIABLE",
                    None,
                    unavailable_reason,
                )
        if "rtk" in result:
            from isycode.rtk_integration import archive_result, record_stats
            try:
                await asyncio.to_thread(archive_result, result)
            except (OSError, ValueError):
                return ActionOutcome("Command evidence unavailable.", "NOT_VERIFIABLE", None,
                                     "RTK result artifact could not be persisted")
            record_stats(self.root, result)
        result_text = json.dumps(result, ensure_ascii=False, sort_keys=True)
        receipt = ActionReceipt(
            "rcpt_" + secrets.token_hex(8), "workspace.command.run", request.digest,
            "ALLOW", "SUCCESS", hashlib.sha256(result_text.encode("utf-8")).hexdigest())
        if not receipt.verify(request, result_text):
            return ActionOutcome("Command receipt failed verification.", "NOT_VERIFIABLE", None,
                                 "local request/result digest did not match")
        if not self.gate.persist_receipt(request, receipt):
            return ActionOutcome("Command receipt could not be persisted.", "NOT_VERIFIABLE", None,
                                 "durable action journal is unavailable")
        return ActionOutcome(result_text, "ALLOW", receipt,
                             f"host command finished with exit code {result['exit_code']}")

    @staticmethod
    def _kill_host(proc: asyncio.subprocess.Process) -> None:
        if proc.returncode is not None:
            return
        if os.name == "nt":  # pragma: no cover - native Windows CI
            # CREATE_NEW_PROCESS_GROUP is not a POSIX session and has no killpg.
            # taskkill /T terminates the complete tree, including grandchildren
            # that inherited our stdout pipe; /F avoids a prompt or a lingering job.
            import subprocess
            try:
                subprocess.run(
                    ["taskkill.exe", "/PID", str(proc.pid), "/T", "/F"],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, timeout=10, check=False)
            except (OSError, subprocess.TimeoutExpired):
                if proc.returncode is None:
                    try:
                        proc.kill()
                    except ProcessLookupError:
                        pass
            return
        import signal
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, AttributeError):
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass

    async def _execute(self, preview: CommandPreview, *, promote: bool) -> dict:
        params = preview.request.parameters
        try:
            stage_task = asyncio.create_task(asyncio.to_thread(
                prepare_staging, self.root, scope=preview.scope,
                max_stage_bytes=params.get("max_stage_bytes"),
                masked=(preview.masks if getattr(sandbox_backend, "stages_without_masked", False)
                        else None)))
            try:
                staging = await asyncio.shield(stage_task)
            except asyncio.CancelledError:
                # A copying worker cannot be killed: finish it before cleanup so
                # cancellation never leaves an orphan or deletes an active copy.
                try:
                    abandoned = await stage_task
                except (OSError, RuntimeError, ValueError):
                    pass
                else:
                    await asyncio.to_thread(cleanup_staging, abandoned)
                raise
        except StagingError as exc:
            raise OSError(str(exc)) from exc
        original_staging = staging
        proc = None
        result = None
        try:
            # acf_7d50fc58: the staged copy must match the approved bytes, or a
            # program swapped between approval and staging would execute.
            if preview.program_sha256 is not None:
                staged_program = staging.root / preview.program.removeprefix("/workspace/")
                flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
                fd = os.open(staged_program, flags)
                digest = hashlib.sha256()
                try:
                    if not stat.S_ISREG(os.fstat(fd).st_mode):
                        raise OSError("the staged program is not a regular file")
                    with os.fdopen(fd, "rb", closefd=False) as stream:
                        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                            digest.update(chunk)
                finally:
                    os.close(fd)
                if digest.hexdigest() != preview.program_sha256:
                    raise OSError("the workspace program changed after approval; command was not run")
            proc = await sandbox_backend.start(staging.root, preview.program, preview.argv,
                preview.cwd, preview.masks, preview.timeout_s, executable=params['executable'],
                identity=params.get('sandbox_identity'))
            if hasattr(proc, 'staged_root'):
                staging = replace(staging, root=proc.staged_root)
            output = bytearray()
            total = 0
            timed_out = False

            async def drain() -> None:
                nonlocal total
                while chunk := await proc.stdout.read(8192):
                    total += len(chunk)
                    room = COMMAND_MAX_OUTPUT_BYTES - len(output)
                    if room > 0:
                        accepted = chunk[:room]
                        output.extend(accepted)
                        callback = getattr(self, "_on_output", None)
                        if callback is not None:
                            callback(accepted.decode("utf-8", errors="replace"))
                await proc.wait()

            try:
                await asyncio.wait_for(drain(), timeout=preview.timeout_s)
            except asyncio.TimeoutError:
                timed_out = True
                self._kill(proc)
                await proc.wait()
            except asyncio.CancelledError:
                self._kill(proc)
                await proc.wait()
                self._last_cancelled_result = {
                    "argv": list(preview.argv),
                    "cwd": preview.cwd,
                    "exit_code": proc.returncode,
                    "cancelled": True,
                    "output": output.decode("utf-8", errors="replace"),
                    "output_truncated": total > len(output),
                    "output_bytes": total,
                }
                raise
            result = {"argv": list(preview.argv), "cwd": preview.cwd,
                      "exit_code": proc.returncode, "timed_out": timed_out,
                      "output": output.decode("utf-8", errors="replace"),
                      "output_truncated": total > len(output), "output_bytes": total}
            await sandbox_backend.finish(proc)
            if "rtk" in params:
                from isycode.rtk_integration import finish
                result["command_success"] = proc.returncode == 0 and not timed_out
                await finish(params["rtk"], result, bytes(output))
            changes = measure_changes(staging)
            if promote:
                from isycode.effect_ledger import EffectLedger, LedgerDenied
                revoked = self._revoked_effect(changes)
                try:
                    if revoked:
                        applied, refused, pending = [], [item["path"] for item in changes], []
                        promotion = {"state": "denied", "reason": revoked}
                    else:
                        applied, refused, promotion = promote_accounted(staging, changes)
                        pending = []
                except LedgerDenied as exc:
                    try:
                        recovered = EffectLedger(self.root).reconcile()
                    except LedgerDenied:
                        recovered = "UNCERTAIN"
                    applied, refused, pending = [], [], []
                    promotion = {"state": exc.effect_state if recovered != "UNCERTAIN" else "uncertain",
                                 "reason": str(exc)[:300]}
            else:
                applied, refused = [], []
                pending = [item["path"] for item in changes]
                promotion = {"state": "staged"}
            result["staging"] = {
                        "backend": "copy",
                        "promoted_count": len(applied),
                        "promoted": applied[:300],
                        "pending_count": len(pending),
                        "pending": pending[:300],
                        "refused_count": len(refused),
                        "refused": refused[:300],
                        "promotion": promotion,
                    }
            return result
        finally:
            try:
                if proc is not None:
                    await sandbox_backend.close(proc)
            except (OSError, RuntimeError) as exc:
                if result is None or 'staging' not in result:
                    raise
                result['sandbox_cleanup'] = {'state': 'uncertain', 'reason': str(exc)[:300]}
            finally:
                cleanup_staging(staging)
                if staging.root != original_staging.root:
                    cleanup_staging(original_staging)

    def _revoked_effect(self, changes: list[dict]) -> str | None:
        """Why the measured diff may not reach the user tree, or None.

        The command approval covers running the program; its file effects still
        answer to the file grants. An explicit denial (which Classic does not
        override), a path outside a grant's prefixes, or an L0 path in a GUS
        turn (ADR 0013) refuses the whole diff.
        """
        from isycode.gus_l0 import l0_change_refusal
        refusal = l0_change_refusal(self.root, changes)
        if refusal:
            return refusal
        for change in changes:
            relative = change.get("path")
            kind = change.get("kind")
            # The ledger always refuses protected entries and reports them
            # individually. Only promotable paths need a file grant.
            if isinstance(relative, str) and _protected(relative):
                continue
            if not command_relative_path_valid(relative) or kind not in {"add", "modify", "write", "delete"}:
                return "measured file effect is invalid"
            if kind == "delete":
                effect = ActionRequest(
                    "workspace.files.delete", self.root, relative, {"path": relative},
                    execution_owner="workspace_write",
                )
            else:
                effect = ActionRequest(
                    "workspace.files.write", self.root, relative, {"path": relative},
                    execution_owner="workspace_write",
                )
            # Match the effective file grant. The command's one-use approval
            # authorizes the subprocess and is never passed to file authority.
            decision = self.authority.evaluate(effect, preview=True)
            if not decision.allowed:
                if decision.reason == "action explicitly revoked":
                    return f"{effect.action_id} is revoked"
                return f"{effect.action_id} for {relative}: {decision.reason}"
        return None

    @staticmethod
    def _kill(proc: asyncio.subprocess.Process) -> None:
        sandbox_backend.terminate(proc)


__all__ = [
    "COMMAND_TOOL", "COMMAND_TOOL_NAME", "flow_command_description", "command_tool", "CommandPreview", "CommandRunOwner", "DEFAULT_TIMEOUT_S",
    "masked_digest", "resolve_program", "sandbox_command", "sandbox_executable",
    "sensitive_entries",
]
