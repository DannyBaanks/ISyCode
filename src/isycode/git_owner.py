"""Git status, diff and commit for the workspace repository behind Authority and IsySentinel.

Running git on a repository can start programs the repository itself
configures: fsmonitor, filters, pagers, textconv and external diff drivers,
credential helpers and hooks. This owner refuses any repository whose local
config defines one, disables hooks for commits, ignores the system config,
and hides the same sensitive paths the chat file tools refuse. The workspace
root or one unambiguous direct-child repository is supported. Git is pinned
to that exact root and never walks up past the workspace boundary.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import stat
import subprocess
import tempfile
from isycode.platform_git import git_platform
from dataclasses import dataclass
from pathlib import Path

from isycode.action_runtime import (
    COMMAND_SYSTEM_BIN_DIRS, GIT_MAX_COMMIT_PATHS, GIT_MAX_MESSAGE_CHARS, ActionOutcome,
    ActionReceipt, ProductActionGate, WorkspaceReadSystembility, command_relative_path_valid,
)
from isycode.approvals import ActionApproval, ActionApprovalStore
from isycode.security import ActionRequest
from isycode.workspace_authority import WorkspaceAuthority

OWNER_ID = "workspace_git"
MAX_GIT_OUTPUT = 256 * 1024
MAX_STATUS_BYTES = 16 * 1024 * 1024
STATUS_PAGE_BYTES = 8192
DIFF_PAGE_BYTES = 8192
STATUS_PAGE_SIZE = 80
GIT_TIMEOUT_S = 30
STATUS_TIMEOUT_S = 10
MAX_UNTRACKED_PREVIEW = 50

# Local config keys that make git run a program or reach elsewhere. Not listed:
# extensions.worktreeConfig, which only enables .git/config.worktree (git sets it
# for worktrees and sparse checkouts); that file is checked with this same list.
_DANGEROUS_KEYS = re.compile(
    r"^(core\.(fsmonitor|hookspath|pager|editor|sshcommand|askpass|gitproxy|worktree"
    r"|alternaterefscommand)"
    r"|sequence\.editor|diff\.external|gpg\..*|credential\..*|include\..*|includeif\..*"
    r"|filter\..*|pager\..*|diff\..+\.(command|textconv)|merge\..+\.driver"
    r"|remote\..+\.(uploadpack|receivepack|vcs)|uploadpack\..*|receive\..*)$")
_SAFE_OVERRIDES = (
    "-c", "core.fsmonitor=false", "-c", f"core.hooksPath={os.devnull}", "-c", "core.pager=cat",
    "-c", "diff.external=", "-c", "credential.helper=", "-c", "protocol.allow=never",
    "-c", "color.ui=false", "-c", "core.quotepath=false",
)

GIT_TOOLS = [
    {"type": "function", "function": {
        "name": "git_status",
        "description": "Show a page of local changes, grouping untracked directories. Use next_cursor as cursor only when more paths are needed.",
        "parameters": {"type": "object", "properties": {
            "cursor": {"type": "string", "description": "Exact next_cursor from the last page for this repository."},
            "repository": {"type": "string", "description": "Optional direct child repository folder name; defaults to the workspace root."},
        }, "additionalProperties": False},
    }},
    {"type": "function", "function": {
        "name": "git_diff",
        "description": "Show one local diff page. Reuse next_cursor with the same arguments for more. Strip prefix_chars from each page before concatenation. If source_truncated, narrow the path.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string", "description": "Repository-relative file or folder; defaults to everything."},
            "staged": {"type": "boolean", "description": "Show staged changes instead of unstaged ones."},
            "cursor": {"type": "string", "description": "Exact next_cursor from the previous git_diff page."},
            "repository": {"type": "string", "description": "Optional direct child repository folder name."},
        }, "additionalProperties": False},
    }},
]
GIT_COMMIT_TOOL = {"type": "function", "function": {
    "name": "git_commit",
    "description": ("Propose a local git commit in the selected repository. Include explicit paths. "
                    "ISyCode checks the approval policy. Hooks do not run and nothing is pushed."),
    "parameters": {"type": "object", "properties": {
        "message": {"type": "string", "description": "Commit message."},
        "paths": {"type": "array", "items": {"type": "string"},
                  "description": "Repository-relative files to commit; defaults to every changed file."},
        "repository": {"type": "string", "description": "Optional direct child repository folder name."},
    }, "required": ["message"], "additionalProperties": False},
}}
GIT_TOOL_NAMES = frozenset({"git_status", "git_diff", "git_commit"})


def git_executable() -> str | None:
    return git_platform.discover(COMMAND_SYSTEM_BIN_DIRS)


def _resolve_git_dirs(candidate: Path) -> tuple[Path, Path] | str:
    """Validate ``candidate/.git`` (real directory or linked worktree file).

    Returns ``(git_dir, common_dir)`` on success, or an error string on refusal.
    For linked worktrees (``.git`` regular file containing ``gitdir: ...``):
    - rejects symlinks, oversized or malformed files;
    - requires the target ``gitdir`` to be an existing directory with regular
      ``HEAD``, ``commondir``, and ``gitdir`` back-pointer files;
    - verifies the ``gitdir`` back-pointer resolves back to ``candidate/.git``;
    - verifies ``commondir`` is a real git common directory containing
      ``HEAD``, ``objects/``, and ``refs/``, and that ``git_dir`` lives under
      ``common_dir / "worktrees"``.
    """
    dot_git = candidate / ".git"
    try:
        info = dot_git.lstat()
    except FileNotFoundError:
        return "this workspace is not a git repository (no .git folder at its root)"
    except OSError:
        return "the repository metadata could not be inspected safely"
    if stat.S_ISLNK(info.st_mode):
        return "symlinked .git metadata is not supported"
    if stat.S_ISDIR(info.st_mode):
        try:
            resolved = dot_git.resolve(strict=True)
        except OSError:
            return "the repository metadata could not be inspected safely"
        return resolved, resolved
    if not stat.S_ISREG(info.st_mode):
        return "only repositories with a valid .git directory or linked worktree are supported"
    if info.st_size <= 0 or info.st_size > 4096:
        return "invalid .git worktree link metadata"
    try:
        raw = dot_git.read_bytes()
    except OSError:
        return "the .git worktree link could not be read safely"
    if b"\0" in raw:
        return "invalid .git worktree link metadata"
    lines = [line.strip() for line in raw.decode("utf-8", "strict").splitlines() if line.strip()]
    if len(lines) != 1 or not lines[0].startswith("gitdir:"):
        return "invalid .git worktree link format"
    target_text = lines[0].split(":", 1)[1].strip()
    if not target_text:
        return "invalid .git worktree link format"
    raw_target = Path(target_text)
    git_dir_candidate = raw_target if raw_target.is_absolute() else (candidate / raw_target)
    try:
        git_dir_info = git_dir_candidate.lstat()
        if stat.S_ISLNK(git_dir_info.st_mode) or not stat.S_ISDIR(git_dir_info.st_mode):
            return "invalid or untrusted .git worktree link target"
        git_dir = git_dir_candidate.resolve(strict=True)
    except OSError:
        return "invalid or untrusted .git worktree link target"

    # Linked worktrees created by Git always carry HEAD, commondir, and a gitdir back-pointer.
    for req_name in ("HEAD", "commondir", "gitdir"):
        req_path = git_dir / req_name
        try:
            req_info = req_path.lstat()
        except OSError:
            return "invalid .git worktree link: missing worktree metadata"
        if stat.S_ISLNK(req_info.st_mode) or not stat.S_ISREG(req_info.st_mode) or req_info.st_size > 4096:
            return "invalid .git worktree link: unsafe worktree metadata"

    try:
        back_raw = (git_dir / "gitdir").read_bytes()
        common_raw = (git_dir / "commondir").read_bytes()
        if b"\0" in back_raw or b"\0" in common_raw:
            return "invalid .git worktree link metadata"
        back_text = back_raw.decode("utf-8", "strict").strip()
        common_text = common_raw.decode("utf-8", "strict").strip()
        back_path = (Path(back_text) if Path(back_text).is_absolute() else (git_dir / back_text)).resolve(strict=True)
        expected_dot_git = dot_git.resolve(strict=True)
        if back_path != expected_dot_git:
            return "invalid .git worktree link: back-pointer does not match this workspace"
        common_dir = (Path(common_text) if Path(common_text).is_absolute() else (git_dir / common_text)).resolve(strict=True)
        worktrees_root = (common_dir / "worktrees").resolve(strict=True)
        if worktrees_root not in git_dir.parents:
            return "invalid .git worktree link: gitdir is outside repository worktrees directory"
        if (not (common_dir / "HEAD").is_file()
                or not (common_dir / "objects").is_dir()
                or not (common_dir / "refs").is_dir()):
            return "invalid .git worktree link: commondir is not a valid git repository"
    except (OSError, UnicodeError, RuntimeError):
        return "invalid or untrusted .git worktree link"
    return git_dir, common_dir


def _has_valid_git_marker(candidate: Path) -> bool:
    return isinstance(_resolve_git_dirs(candidate), tuple)


def git_repository_available(root: Path) -> bool:
    """Whether Git controls should be offered for a root or a direct child repo."""
    try:
        canonical = root.resolve(strict=True)
        if not canonical.is_dir():
            return False
        if _has_valid_git_marker(canonical):
            return True
        with os.scandir(canonical) as entries:
            for index, entry in enumerate(entries):
                if index >= 4096:
                    return False
                if (entry.name.startswith(".")
                        or not entry.is_dir(follow_symlinks=False)):
                    continue
                if _has_valid_git_marker(canonical / entry.name):
                    return True
    except (OSError, RuntimeError):
        return False
    return False


def _sensitive_excludes() -> list[str]:
    names = (".git", ".isycode", ".ssh", ".aws", ".gnupg", ".env", "id_rsa", "id_ed25519",
             "credentials", "secrets.json")
    patterns = [f":(exclude,glob){prefix}{name}{suffix}" for name in names
                for prefix in ("", "**/") for suffix in ("", "/**")]
    patterns += [f":(exclude,glob){prefix}{glob}" for glob in
                 (".env.*", "*.pem", "*.key", "*.p12", "*.pfx") for prefix in ("", "**/")]
    return patterns


def _sensitive(path: str) -> bool:
    return any(WorkspaceReadSystembility.is_sensitive_name(part) for part in path.split("/"))


# The only branches ISyCode creates are GUS's (ADR 0011 D1, ADR 0013 L2).
GUS_BRANCH_RE = re.compile(r"^gus/[a-z0-9][a-z0-9-]{0,47}$")


def gus_branch_name(topic: str) -> str:
    """``gus/<topic>`` from free text: lowercase letters, digits and dashes, at most 48."""
    if not isinstance(topic, str):
        raise ValueError("the branch topic must be text")
    slug = re.sub(r"[^a-z0-9]+", "-", topic.casefold()).strip("-")[:48].strip("-")
    if not slug:
        raise ValueError("the branch topic needs at least one letter or digit")
    return f"gus/{slug}"


@dataclass(frozen=True)
class BranchPreview:
    request: ActionRequest
    branch: str
    base: str
    current: str


@dataclass(frozen=True)
class CommitPreview:
    request: ActionRequest
    message: str
    paths: tuple[str, ...]
    diff: str
    tree: str = ""
    parent: str = ""
    ref: str = ""


_DIFF_BOUNDARY = re.compile(r"^(?:diff --git |@@ )", re.M)
_HUNK = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@[^\n]*\n", re.M)


def _diff_prefix(text: str, start: int) -> str:
    """Label continuations without counting synthetic characters in the cursor."""
    if not start or (text[start - 1] == "\n" and text.startswith("diff --git ", start)):
        return ""
    file_start = text.rfind("\ndiff --git ", 0, start) + 1
    header = text[file_start:file_start + 512].partition("\n")[0]
    if len(header) == 512:
        header = header[:240] + "…"
    if text[start - 1] == "\n" and text.startswith("@@ ", start):
        # Repeat the file metadata before a complete hunk, with bounded overhead.
        first = text.find("\n@@ ", file_start, start + 3)
        if first >= 0 and first - file_start < 768:
            return text[file_start:first + 1]
        return header + "\n"
    # Count complete lines only. A single line can span several pages.
    line_start = text.rfind("\n", 0, start) + 1
    column = start - line_start + 1
    hunk_start = text.rfind("\n@@ ", file_start, line_start) + 1
    hunk = _HUNK.match(text, hunk_start, line_start) if hunk_start else None
    if hunk:
        old, new = map(int, hunk.groups())
        for row in text[hunk.end():line_start].split("\n"):
            old += row.startswith((" ", "-"))
            new += row.startswith((" ", "+"))
        position = f"old={old} new={new}"
    else:
        position = f"diff_line={text.count(chr(10), file_start, line_start) + 1}"
    return f"{header}\n@@ continuation {position} column={column} @@\n"


def _diff_page_end(text: str, start: int, end: int) -> int:
    """Prefer a complete file or hunk. Keep a giant first hunk with its header."""
    if end == len(text):
        return end
    boundary = None
    after_file = False
    for match in _DIFF_BOUNDARY.finditer(text, start):
        if match.start() >= end:
            break
        is_file = match[0].startswith("diff ")
        if match.start() > start and (is_file or not after_file):
            boundary = match.start()
        after_file = is_file
    if boundary is not None:
        return boundary
    newline = text.rfind("\n", start, end)
    return newline + 1 if newline >= start else end


def _status_timeout() -> int:
    """Local preference for interactive status only. Commit checks have their own limits."""
    value = os.environ.get("ISYCODE_GIT_STATUS_TIMEOUT_S", "")
    if re.fullmatch(r"[0-9]{1,3}", value) and 1 <= int(value) <= 120:
        return int(value)
    return STATUS_TIMEOUT_S


class GitOwner:
    """The only execution owner for git.status, git.diff, git.commit and git.branch.create."""

    def __init__(self, root: Path, authority: WorkspaceAuthority,
                 approvals: ActionApprovalStore | None = None,
                 repository: str | None = None):
        self.root = root.resolve(strict=True)
        if isinstance(repository, str):
            cleaned = repository.strip().removeprefix("./").rstrip("/")
            repository = cleaned or "."
        self.repository = repository
        self.repo_root = self._resolve_repository(repository)
        self._git_dir: Path | None = None
        self.authority = authority
        self.approvals = approvals
        self.gate = ProductActionGate(self.root, authority, owner_id=OWNER_ID)

    # ── repository checks and process ────────────────────────────

    def _repository_problem(self) -> str | None:
        git = git_executable()
        if git is None:
            return "git is not installed in a system bin folder"
        if self.repository is not None and self.repository != ".":
            if (not isinstance(self.repository, str) or Path(self.repository).is_absolute()
                    or len(Path(self.repository).parts) != 1
                    or self.repository.startswith(".")
                    or not command_relative_path_valid(self.repository)):
                return "repository must be the workspace root or one visible direct child folder"
            candidate = self.root / self.repository
            if candidate.is_symlink() or not candidate.is_dir():
                return "the selected direct child repository is unavailable"
            candidates = [candidate]
        else:
            root_problem = self._check_repository_candidate(self.root, git)
            if root_problem is not None and self.repository == ".":
                return root_problem
            if root_problem is None:
                self.repo_root = self.root
                return None
            candidates = [self.root]
        try:
            with os.scandir(self.root) as entries:
                inspected = 0
                child_candidates: list[Path] = []
                for entry in entries:
                    if self.repository is not None and self.repository != ".":
                        break
                    inspected += 1
                    if inspected > 16384:
                        return ("the workspace has too many entries for safe repository discovery; "
                                "retry with the repository field set to one direct child folder")
                    if (entry.name.startswith(".")
                            or not entry.is_dir(follow_symlinks=False)):
                        continue
                    child = self.root / entry.name
                    if _has_valid_git_marker(child):
                        if len(child_candidates) >= 512:
                            return ("too many direct child repositories for automatic discovery; "
                                    "retry with the repository field set to one folder")
                        child_candidates.append(child)
                child_candidates.sort(key=lambda item: item.name.casefold())
                if len(child_candidates) > 1:
                    self.repo_root = self.root
                    names = [item.relative_to(self.root).as_posix() for item in child_candidates]
                    return ("multiple repositories found: " + ", ".join(names[:12])
                            + "; retry with the repository field set to one folder")
                candidates.extend(child_candidates)
        except OSError:
            return "the workspace entries could not be inspected safely"

        valid: list[Path] = []
        problems: list[str] = []
        for candidate in candidates:
            problem = self._check_repository_candidate(candidate, git)
            if problem is None:
                valid.append(candidate)
            else:
                problems.append(problem)
        if len(valid) > 1:
            if self.root in valid:
                self.repo_root = self.root
                return None
            self.repo_root = self.root
            names = [item.relative_to(self.root).as_posix() for item in valid if item != self.root]
            return ("multiple repositories found: " + ", ".join(names[:12])
                    + "; retry with the repository field set to one folder")
        if valid:
            self.repo_root = valid[0]
            return None
        self.repo_root = self.root
        if problems:
            return problems[0]
        return "this workspace has no supported Git repository at the selected root or direct child"

    def _resolve_repository(self, repository: str | None) -> Path:
        if not isinstance(repository, str) or repository in {"", "."}:
            return self.root
        relative = Path(repository)
        if (relative.is_absolute() or len(relative.parts) != 1 or repository.startswith(".")
                or not command_relative_path_valid(repository)):
            return self.root
        return self.root / repository

    def _check_repository_candidate(self, candidate: Path, git: str) -> str | None:
        """Check inert config keys before asking Git to inspect a repository."""
        self.repo_root = candidate
        self._git_dir = None
        resolved = _resolve_git_dirs(candidate)
        if isinstance(resolved, str):
            return resolved
        git_dir, common_dir = resolved
        self._git_dir = git_dir
        config_dirs = [common_dir] if common_dir == git_dir else [common_dir, git_dir]
        for cfg_dir in config_dirs:
            for name in ("config", "config.worktree"):
                config = cfg_dir / name
                try:
                    config_info = config.lstat()
                except FileNotFoundError:
                    continue
                except OSError:
                    return f".git/{name} could not be inspected safely"
                if stat.S_ISLNK(config_info.st_mode) or not stat.S_ISREG(config_info.st_mode):
                    return f".git/{name} is not a regular file"
                result = self._raw([git, "config", "--file", str(config), "--no-includes",
                                    "--list", "--name-only", "-z"])
                if result is None or result[0] != 0:
                    return f".git/{name} could not be read safely"
                keys = [key.casefold() for key in result[1].decode("utf-8", "replace").split("\0") if key]
                flagged = sorted({key for key in keys if _DANGEROUS_KEYS.match(key)})
                if flagged:
                    return ("the repository config defines programs git would run ("
                            + ", ".join(flagged[:5]) + "); ISyCode will not run git here")
        result = self._raw([git, "rev-parse", "--show-toplevel"])
        if result is None or result[0] != 0:
            return "git rejected this repository root"
        try:
            reported = Path(result[1].decode("utf-8", "strict").strip()).resolve(strict=True)
            selected = candidate.resolve(strict=True)
        except (UnicodeError, OSError, RuntimeError):
            return "git returned an invalid repository root"
        if reported != selected:
            return "git repository root does not match the selected folder"
        return None

    def _environment(self) -> dict[str, str]:
        repo_root = self.repo_root
        git_dir = self._git_dir if self._git_dir is not None else (repo_root / ".git")
        env = {**git_platform.environment(COMMAND_SYSTEM_BIN_DIRS), "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
               "GIT_DIR": str(git_dir), "GIT_WORK_TREE": str(repo_root),
               "GIT_CEILING_DIRECTORIES": str(repo_root.parent), "GIT_CONFIG_NOSYSTEM": "1",
               "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0", "GIT_PAGER": "cat",
               "GIT_EDITOR": "true", "GIT_NO_REPLACE_OBJECTS": "1"}
        # The user's own global config supplies the commit identity.
        if os.environ.get("HOME"):
            env["HOME"] = os.environ["HOME"]
        return env

    def _raw(self, argv: list[str], *, index_file: Path | None = None,
             limit: int = MAX_GIT_OUTPUT) -> tuple[int, bytes, bool] | None:
        environment = self._environment()
        if index_file is not None:
            environment["GIT_INDEX_FILE"] = str(index_file)
        command = argv[1 + len(_SAFE_OVERRIDES):]
        interactive_status = command[:1] == ["status"] and "--untracked-files=normal" in command
        try:
            done = subprocess.run(argv, cwd=self.repo_root, env=environment,
                                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT,
                                  timeout=_status_timeout() if interactive_status else GIT_TIMEOUT_S, check=False)
        except subprocess.TimeoutExpired:
            if interactive_status:
                raise
            return None
        except OSError:
            return None
        data = done.stdout
        return done.returncode, data[:limit], len(data) > limit

    def _git(self, *args: str, ok_codes: tuple[int, ...] = (0,),
             index_file: Path | None = None) -> tuple[str, bool]:
        git = git_executable()
        if git is None:
            raise ValueError("git is not installed in a system bin folder")
        result = self._raw([git, *_SAFE_OVERRIDES, *args], index_file=index_file,
                           limit=MAX_STATUS_BYTES if args[0] == "status" else MAX_GIT_OUTPUT)
        if result is None:
            raise ValueError("git did not finish in time")
        code, data, truncated = result
        text = data.decode("utf-8", "replace")
        if code not in ok_codes:
            raise ValueError(f"git {args[0]} failed: {text.strip()[:300]}")
        return text, truncated

    def _request(self, action_id: str, **extra) -> ActionRequest:
        return ActionRequest(action_id, self.root, str(self.root),
                             {"git": git_executable() or "", "workspace_root": str(self.root),
                              "repo_path": ("." if self.repo_root == self.root else
                                            self.repo_root.relative_to(self.root).as_posix()), **extra},
                             execution_owner="workspace_git")

    def _finish(self, request: ActionRequest, result: dict) -> ActionOutcome:
        text = json.dumps(result, ensure_ascii=False, sort_keys=True)
        receipt = ActionReceipt("rcpt_" + secrets.token_hex(8), request.action_id, request.digest,
                                "ALLOW", "SUCCESS", hashlib.sha256(text.encode("utf-8")).hexdigest())
        if not receipt.verify(request, text):
            return ActionOutcome("Git receipt failed verification.", "NOT_VERIFIABLE", None,
                                 "local request/result digest did not match")
        if not self.gate.persist_receipt(request, receipt):
            return ActionOutcome("Git receipt could not be persisted.", "NOT_VERIFIABLE", None,
                                 "durable action journal is unavailable")
        return ActionOutcome(text, "ALLOW", receipt, f"{request.action_id} completed")

    def _authorize(self, request: ActionRequest, approval: ActionApproval | None = None) -> str | None:
        problem = self._repository_problem()
        if problem:
            return problem
        _, decision = self.gate.authorize(request, approvals=self.approvals, approval=approval)
        if not decision.allowed:
            return "; ".join(check.reason for check in decision.checks if not check.passed)
        return None

    # ── read actions ─────────────────────────────────────────────

    def _status_entries(self, *, grouped: bool = False) -> tuple[str, list[dict[str, str]]]:
        untracked = "--untracked-files=normal" if grouped else "--untracked-files=all"
        text, truncated = self._git("status", "--porcelain=v1", "-z", "-b", untracked,
                                    "--", ".", *_sensitive_excludes())
        if truncated:
            raise ValueError("git status exceeded the inspection limit")
        fields = text.split("\0")
        branch = ""
        entries: list[dict[str, str]] = []
        index = 0
        while index < len(fields):
            field = fields[index]
            index += 1
            if not field:
                continue
            if field.startswith("## "):
                branch = field[3:]
                continue
            code, path = field[:2], field[3:]
            # stderr shares the pipe; a warning line must never be read as a change.
            if (len(field) < 4 or field[2] != " "
                    or any(char not in " MADRCU?!" for char in code)):
                continue
            entry = {"status": code, "path": path}
            if code[0] in "RC" and index < len(fields):
                entry["from"] = fields[index]
                index += 1
            if not _sensitive(path) and not ("from" in entry and _sensitive(entry["from"])):
                entries.append(entry)
        return branch, entries

    def _staged_status(self) -> tuple[str, list[dict[str, str]]]:
        branch, _ = self._git("symbolic-ref", "--quiet", "--short", "HEAD", ok_codes=(0, 1))
        text, truncated = self._git(
            "diff", "--cached", "--no-ext-diff", "--no-textconv", "--no-renames",
            "--name-status", "-z", "--", ".", *_sensitive_excludes())
        fields = text.removesuffix("\0").split("\0") if text else []
        if truncated or len(fields) % 2 or any(code not in {"A", "M", "D", "T", "U"}
                                               for code in fields[::2]):
            raise ValueError("git status timed out and staged changes could not be verified")
        entries = [{"status": code + " ", "path": path}
                   for code, path in zip(fields[::2], fields[1::2]) if not _sensitive(path)]
        return branch.strip() or "HEAD", entries

    def status(self, cursor: str | None = None) -> ActionOutcome:
        try:
            request = self._request("git.status")
        except (TypeError, ValueError):
            return ActionOutcome("Git status denied.", "DENY", None, "invalid git request")
        reason = self._authorize(request)
        if reason:
            return ActionOutcome("Git status denied.", "DENY", None, reason)
        partial = False
        try:
            try:
                branch, entries = self._status_entries(grouped=True)
            except subprocess.TimeoutExpired:
                # Inspect only the index. Never feed partial status to commit/undo.
                partial = True
                branch, entries = self._staged_status()
        except ValueError as exc:
            return ActionOutcome("Git status failed.", "ERROR", None, str(exc)[:300])
        # Page the inspected data only. Commit attribution still needs the complete list.
        snapshot = hashlib.sha256(json.dumps(
            [str(self.repo_root), branch, partial, entries], ensure_ascii=False).encode()).hexdigest()[:20]
        start = 0
        if cursor is not None:
            match = re.fullmatch(r"([0-9a-f]{20}):([1-9][0-9]{0,7})", cursor) if isinstance(cursor, str) else None
            if not match or match[1] != snapshot or int(match[2]) >= len(entries):
                return ActionOutcome("Git status failed.", "ERROR", None,
                                     "Invalid or stale git_status cursor. Restart without cursor.")
            start = int(match[2])
        result = {"repository": str(self.repo_root), "branch": branch, "changes": [],
                  "total_changes": len(entries), "clean": not entries, "next_cursor": None}
        if partial:
            result.update(clean=None, partial=True, scope="staged_only",
                          warning="git status timed out. Staged changes only. Unstaged and untracked files are unknown.")
        size = len(json.dumps(result, ensure_ascii=False).encode()) + 32
        for entry in entries[start:start + STATUS_PAGE_SIZE]:
            size += len(json.dumps(entry, ensure_ascii=False).encode()) + 2
            if size > STATUS_PAGE_BYTES:
                if not result["changes"]:
                    return ActionOutcome("Git status failed.", "ERROR", None, "Git path exceeds page size")
                break
            result["changes"].append(entry)
        end = start + len(result["changes"])
        if end < len(entries):
            result["next_cursor"] = f"{snapshot}:{end}"
        return self._finish(request, result)

    def worktree_state(self) -> tuple[str, str]:
        """``clean``, ``changed`` or ``unavailable``, plus the reason when not clean."""
        try:
            problem = self._repository_problem()
            if problem:
                return "unavailable", problem
            _, entries = self._status_entries()
        except (OSError, ValueError) as exc:
            return "unavailable", str(exc)[:300] or type(exc).__name__
        if entries:
            names = [entry["path"] for entry in entries[:5] if entry.get("path")]
            return "changed", ("changed: " + ", ".join(names)) if names else "changed"
        return "clean", ""

    def is_path_tracked(self, path: str) -> ActionOutcome:
        """Prove whether the reserved workspace config tree is present in the index."""
        if path != ".isycode":
            return ActionOutcome("Git path inspection denied.", "DENY", None,
                                 "only .isycode can be inspected")
        request = self._request("git.status", inspect_path=".isycode")
        reason = self._authorize(request)
        if reason:
            return ActionOutcome("Git path inspection denied.", "DENY", None, reason)
        try:
            output, truncated = self._git("ls-files", "--cached", "-z", "--", ".isycode")
        except ValueError as exc:
            return ActionOutcome("Git path inspection failed.", "ERROR", None, str(exc)[:300])
        if truncated:
            return ActionOutcome("Git path inspection failed.", "ERROR", None,
                                 "Git output exceeded the inspection limit")
        paths = sorted(item for item in output.split("\0") if item)
        return self._finish(request, {"path": ".isycode", "tracked": bool(paths),
                                      "tracked_paths": paths})

    def _head_blob_oid(self, path: str) -> str | None:
        """Git OID of ``path`` at HEAD, or None when HEAD does not track it."""
        try:
            text, truncated = self._git("rev-parse", "--verify", "--quiet",
                                        f"HEAD:{path}", ok_codes=(0, 1))
        except ValueError:
            return None
        oid = text.strip()
        return oid if (not truncated and len(oid) == 40 and all(c in "0123456789abcdef" for c in oid)) else None

    def _blob_oid_of(self, payload: bytes) -> str | None:
        """Git OID the given bytes would have, without writing to the object store."""
        git = git_executable()
        if git is None:
            return None
        try:
            done = subprocess.run([git, *_SAFE_OVERRIDES, "hash-object", "--stdin"],
                                  cwd=self.repo_root, env=self._environment(), input=payload,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  timeout=GIT_TIMEOUT_S, check=False)
        except (OSError, subprocess.TimeoutExpired):
            return None
        oid = done.stdout.decode("ascii", "replace").strip()
        return oid if done.returncode == 0 and len(oid) == 40 else None

    def turn_attributable(self, journal, paths: tuple[str, ...]) -> bool:
        """Flow (ADR 0010): are all commit paths changes of this turn with no prior human work?

        A path is attributable when the turn changed it, the file still holds the
        turn's result (nothing edited it after the turn), and the pre-turn content
        matched HEAD (created files must be absent in HEAD). Any uncertainty is
        not attributable, so the commit keeps its question. Read-only.
        """
        if journal is None or not paths or self._repository_problem():
            return False
        try:
            from isycode.turn_journal import VERIFIED_EFFECT_PROVENANCE
            staged, truncated = self._git("diff", "--cached", "--no-ext-diff", "--no-textconv",
                                          "--name-only", "--", *paths)
            if truncated or staged.strip():
                return False  # A human's staged version must keep its review.
            changes = {row["path"]: row for row in journal.changes()}
            uncovered_paths = {item.get("path") for item in journal.uncovered}
            for path in paths:
                row = changes.get(path)
                if row is None:
                    return False
                if (path in uncovered_paths
                        or row.get("provenance") != VERIFIED_EFFECT_PROVENANCE):
                    return False
                target = self.root / path
                current = target.read_bytes() if target.is_file() and not target.is_symlink() else None
                current_sha = None if current is None else hashlib.sha256(current).hexdigest()
                if current_sha != row["after_sha256"]:
                    return False
                head_oid = self._head_blob_oid(path)
                before = journal.read_before(path)
                if before is None:
                    if head_oid is not None:
                        return False          # created in the turn, yet HEAD has it
                elif head_oid is None or head_oid != self._blob_oid_of(before):
                    return False              # pre-turn content was not the committed one
            return True
        except (OSError, ValueError):
            return False

    def diff(self, path: str = ".", staged: bool = False, cursor: str | None = None,
             *, paginate: bool = True) -> ActionOutcome:
        path = (path or ".").removeprefix("./").rstrip("/") or "."
        try:
            request = self._request("git.diff", staged=bool(staged), path=path)
        except (TypeError, ValueError):
            return ActionOutcome("Git diff denied.", "DENY", None, "invalid git request")
        reason = self._authorize(request)
        if reason:
            return ActionOutcome("Git diff denied.", "DENY", None, reason)
        try:
            text, truncated = self._git(
                "diff", "--no-ext-diff", "--no-textconv", "--no-color",
                *(["--cached"] if staged else []), "--", path, *_sensitive_excludes())
        except ValueError as exc:
            return ActionOutcome("Git diff failed.", "ERROR", None, str(exc)[:300])
        result = {"path": path, "staged": bool(staged), "diff": text, "truncated": truncated}
        if not paginate:
            return self._finish(request, result)
        # Bind the cursor to the inspected bytes, repository and exact query. Each
        # page runs through the same authorization checks as the initial read.
        snapshot = hashlib.sha256(json.dumps(
            [str(self.repo_root), path, bool(staged), truncated, text],
            ensure_ascii=False).encode()).hexdigest()[:20]
        start = 0
        if cursor is not None:
            match = re.fullmatch(r"([0-9a-f]{20}):([1-9][0-9]{0,7})", cursor) if isinstance(cursor, str) else None
            if not match or match[1] != snapshot or int(match[2]) >= len(text):
                return ActionOutcome("Git diff failed.", "ERROR", None,
                                     "Invalid or stale git_diff cursor. Restart without cursor.")
            start = int(match[2])
        prefix = _diff_prefix(text, start)
        result.update(diff=prefix, prefix_chars=len(prefix), next_cursor=None, source_truncated=truncated)
        # Reserve the longest cursor and the receipt added by native agents.
        available = DIFF_PAGE_BYTES - len(json.dumps(result, ensure_ascii=False).encode()) - 72
        end, high = start, min(len(text), start + available)
        while end < high:
            mid = (end + high + 1) // 2
            if len(json.dumps(text[start:mid], ensure_ascii=False).encode()) - 2 <= available:
                end = mid
            else:
                high = mid - 1
        if available < 0 or (end == start and text):
            return ActionOutcome("Git diff failed.", "ERROR", None, "Git path exceeds page size")
        if end < len(text):
            end = _diff_page_end(text, start, end)
            result.update(next_cursor=f"{snapshot}:{end}", truncated=True)
        result["diff"] = prefix + text[start:end]
        return self._finish(request, result)

    # ── commit ───────────────────────────────────────────────────

    def _head_state(self) -> tuple[str, str]:
        """Return the current parent and exact ref; unborn repositories use ``absent``."""
        head, head_truncated = self._git(
            "rev-parse", "--verify", "--quiet", "HEAD", ok_codes=(0, 1))
        ref, ref_truncated = self._git("symbolic-ref", "--quiet", "HEAD", ok_codes=(0, 1))
        if head_truncated or ref_truncated:
            raise ValueError("the repository state is too large to inspect safely")
        parent = head.strip() or "absent"
        exact_ref = ref.strip() or "HEAD"
        if exact_ref != "HEAD":
            self._git("check-ref-format", exact_ref)
            if not exact_ref.startswith("refs/heads/"):
                raise ValueError("HEAD does not name a local branch")
        return parent, exact_ref

    def _stage_tree(self, paths: tuple[str, ...], parent: str) -> tuple[str, str]:
        """Stage selected worktree paths in an isolated index and return tree and base tree."""
        with tempfile.TemporaryDirectory(prefix="isycode-git-index-") as temporary:
            index_file = Path(temporary) / "index"
            if parent == "absent":
                self._git("read-tree", "--empty", index_file=index_file)
                base, base_truncated = self._git("write-tree", index_file=index_file)
            else:
                self._git("read-tree", parent, index_file=index_file)
                base, base_truncated = parent, False
            self._git("add", "-A", "--", *paths, index_file=index_file)
            tree, tree_truncated = self._git("write-tree", index_file=index_file)
        tree = tree.strip()
        base = base.strip()
        oid = r"[0-9a-f]{40}|[0-9a-f]{64}"
        if (base_truncated or tree_truncated or re.fullmatch(oid, base) is None
                or re.fullmatch(oid, tree) is None):
            raise ValueError("git did not produce a verifiable commit tree")
        return tree, base

    @staticmethod
    def _commit_digest(message: str, paths: tuple[str, ...], diff: str,
                       tree: str, parent: str, ref: str) -> str:
        material = [message, paths, diff, tree, parent, ref]
        return hashlib.sha256(json.dumps(material).encode("utf-8")).hexdigest()

    def preview_commit(self, message: str, paths: list[str] | tuple[str, ...] | None = None) -> CommitPreview:
        """Build the reviewed commit. Raises ValueError when there is nothing safe to commit."""
        if not isinstance(message, str) or not message.strip() or len(message) > GIT_MAX_MESSAGE_CHARS:
            raise ValueError(f"the commit message must have 1–{GIT_MAX_MESSAGE_CHARS} characters")
        problem = self._repository_problem()
        if problem:
            raise ValueError(problem)
        _, entries = self._status_entries()
        changed = set()
        for entry in entries:
            changed.add(entry["path"])
            if "from" in entry:
                changed.add(entry["from"])
        if paths is None:
            selected = tuple(sorted(changed))
        else:
            if not isinstance(paths, (list, tuple)) or not all(isinstance(p, str) for p in paths):
                raise ValueError("paths must be a list of workspace-relative files")
            selected = tuple(sorted({p.removeprefix("./") for p in paths}))
        if not selected:
            raise ValueError("there are no changes to commit")
        if len(selected) > GIT_MAX_COMMIT_PATHS:
            raise ValueError(f"at most {GIT_MAX_COMMIT_PATHS} files per commit")
        for path in selected:
            if not command_relative_path_valid(path):
                raise ValueError(f"{path} cannot be committed (sensitive or outside the workspace)")
            if path not in changed:
                raise ValueError(f"{path} has no changes to commit")
        untracked = {entry["path"] for entry in entries if entry["status"] == "??"}
        if len([path for path in selected if path in untracked]) > MAX_UNTRACKED_PREVIEW:
            raise ValueError(f"more than {MAX_UNTRACKED_PREVIEW} new files; commit them in smaller groups")
        parent, ref = self._head_state()
        tree, base = self._stage_tree(selected, parent)
        if tree == base:
            raise ValueError("there are no changes to commit")
        diff, truncated = self._git("diff", "--no-ext-diff", "--no-textconv", "--no-color",
                                    base, tree, "--", *selected)
        if truncated:
            raise ValueError("the change is too large to review in one commit")
        digest = self._commit_digest(message, selected, diff, tree, parent, ref)
        request = self._request("git.commit", message=message, paths=selected,
                                diff_sha256=digest, tree=tree, parent=parent, ref=ref)
        return CommitPreview(request, message, selected, diff, tree, parent, ref)

    def commit(self, preview: CommitPreview, approval: ActionApproval | None) -> ActionOutcome:
        request = preview.request
        params = request.parameters
        digest = self._commit_digest(preview.message, preview.paths, preview.diff,
                                     preview.tree, preview.parent, preview.ref)
        if (params.get("message") != preview.message or params.get("paths") != preview.paths
                or params.get("tree") != preview.tree or params.get("parent") != preview.parent
                or params.get("ref") != preview.ref or params.get("diff_sha256") != digest):
            return ActionOutcome("Commit denied.", "DENY", None,
                                 "the reviewed commit details are invalid; nothing was committed")
        reason = self._authorize(request, approval)
        if reason:
            return ActionOutcome("Commit denied.", "DENY", None, reason)
        try:
            parent, ref = self._head_state()
            current_tree, _ = self._stage_tree(preview.paths, preview.parent)
            if parent != preview.parent or ref != preview.ref or current_tree != preview.tree:
                return ActionOutcome("Commit denied.", "DENY", None,
                                     "the files or repository changed after review; nothing was committed")
            commit_args = ["commit-tree", preview.tree]
            if preview.parent != "absent":
                commit_args.extend(("-p", preview.parent))
            commit_args.extend(("-m", preview.message))
            commit_id, truncated = self._git(*commit_args)
            commit_id = commit_id.strip()
            if truncated or re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", commit_id) is None:
                raise ValueError("git did not produce a verifiable commit")
            # Match ordinary path-limited commit behavior without reading live worktree bytes.
            # Unselected index entries (including a person's staged work) remain untouched.
            self._git("reset", "--quiet", preview.tree, "--", *preview.paths)
            old = preview.parent if preview.parent != "absent" else "0" * len(commit_id)
            reflog = "commit: " + (preview.message.splitlines()[0] if preview.message.splitlines() else "")
            if preview.ref == "HEAD":
                self._git("update-ref", "--no-deref", "-m", reflog,
                          preview.ref, commit_id, old)
            else:
                self._git("update-ref", "-m", reflog, preview.ref, commit_id, old)
        except ValueError as exc:
            return ActionOutcome("Commit failed.", "ERROR", None, str(exc)[:300])
        return self._finish(request, {"commit": commit_id, "paths": list(preview.paths),
                                      "message": preview.message})

    # ── GUS branches ─────────────────────────────────────────────

    def generation_changes(self, base: str) -> ActionOutcome:
        """The committed range ``base..HEAD`` of a GUS branch, read as ``git.diff``.

        Returns the head, whether the working tree is clean, each changed path
        (with its rename source) and the diff. Sensitive files stay excluded.
        """
        try:
            request = self._request("git.diff", staged=False, path=".", since=base)
        except (TypeError, ValueError):
            return ActionOutcome("Git diff denied.", "DENY", None, "invalid git request")
        reason = self._authorize(request)
        if reason:
            return ActionOutcome("Git diff denied.", "DENY", None, reason)
        try:
            head, _ = self._head()
            _, dirty = self._status_entries()
            names, _ = self._git("diff", "--no-ext-diff", "--no-textconv", "--no-color",
                                 "--name-status", "-z", "-M", base, "HEAD", "--", ".",
                                 *_sensitive_excludes())
            text, truncated = self._git("diff", "--no-ext-diff", "--no-textconv", "--no-color",
                                        "-M", base, "HEAD", "--", ".", *_sensitive_excludes())
        except ValueError as exc:
            return ActionOutcome("Git diff failed.", "ERROR", None, str(exc)[:300])
        fields = [field for field in names.split("\0") if field]
        changes, index = [], 0
        while index < len(fields):
            status = fields[index][:1]
            width = 3 if status in {"R", "C"} else 2
            if index + width > len(fields):
                break                                  # a truncated listing ends here
            entry = {"status": status, "path": fields[index + width - 1]}
            if width == 3:
                entry["from"] = fields[index + 1]
            changes.append(entry)
            index += width
        return self._finish(request, {"base": base, "head": head, "clean": not dirty,
                                      "changes": changes, "diff": text, "truncated": truncated})

    def _branch_exists(self, branch: str) -> bool:
        _, _ = self._git("check-ref-format", "--branch", branch)
        text, _ = self._git("rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", ok_codes=(0, 1))
        return bool(text.strip())

    def _head(self) -> tuple[str, str]:
        commit, _ = self._git("rev-parse", "--verify", "HEAD")
        current, _ = self._git("rev-parse", "--abbrev-ref", "HEAD")
        return commit.strip(), current.strip()

    def preview_gus_branch(self, topic: str) -> BranchPreview:
        """The reviewed ``gus/<topic>`` branch at the current commit. Raises ValueError."""
        problem = self._repository_problem()
        if problem:
            raise ValueError(problem)
        branch = gus_branch_name(topic)
        if self._branch_exists(branch):
            raise ValueError(f"{branch} already exists")
        base, current = self._head()
        return BranchPreview(self._request("git.branch.create", branch=branch, base=base), branch, base, current)

    def create_gus_branch(self, preview: BranchPreview, approval: ActionApproval | None) -> ActionOutcome:
        """Create the reviewed branch and switch to it; the working tree is left as it is."""
        request = preview.request
        try:
            base, _ = self._head()
            exists = self._branch_exists(preview.branch)
        except ValueError as exc:
            return ActionOutcome("Branch denied.", "DENY", None, str(exc)[:300])
        if base != preview.base:
            return ActionOutcome("Branch denied.", "DENY", None,
                                 "HEAD moved after review; no branch was created")
        if exists:
            return ActionOutcome("Branch denied.", "DENY", None, f"{preview.branch} already exists")
        reason = self._authorize(request, approval)
        if reason:
            return ActionOutcome("Branch denied.", "DENY", None, reason)
        try:
            self._git("switch", "--no-guess", "-c", preview.branch)
            now, current = self._head()
        except ValueError as exc:
            return ActionOutcome("Branch failed.", "ERROR", None, str(exc)[:300])
        if current != preview.branch or now != preview.base:
            return ActionOutcome("Branch failed.", "ERROR", None, "git did not switch to the reviewed branch")
        return self._finish(request, {"branch": preview.branch, "base": preview.base,
                                      "from": preview.current})


__all__ = ["BranchPreview", "GIT_COMMIT_TOOL", "GUS_BRANCH_RE", "gus_branch_name", "GIT_TOOLS", "GIT_TOOL_NAMES", "CommitPreview", "GitOwner",
           "git_executable"]
