"""Approved, diff-previewed changes to one UTF-8 text file inside the workspace.

The model may only *propose* a change: the complete new content of a file
(`workspace_write`) or one exact text fragment to replace (`workspace_edit`).
The owner turns that into an exact unified diff and an ActionRequest bound to
the digests of the current and proposed content and to any new folders.
Nothing is written until Workspace Authority (path-scoped grant plus a fresh
one-use approval) and IsySentinel allow that exact request; the file is then
replaced atomically through directory handles that never follow symlinks,
re-read, checkpointed for undo, and journaled with a receipt.

Undo (`workspace.files.restore`) is its own approved action: it puts back the
content from before one change, or removes a file that change created, and
refuses if the file was modified after that change.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from isycode.action_runtime import (
    CONFIG_MAX_BYTES, CONFIG_OWNER_ID, MAX_MOVE_BYTES, MAX_WRITE_BYTES,
    WRITE_PROTECTED_NAMES, ActionOutcome, ActionReceipt, ProductActionGate,
    WorkspaceReadSystembility, workspace_config_path_allowed,
)
from isycode.approvals import ActionApproval, ActionApprovalStore
from isycode.security import ActionRequest
from isycode.staging import remove_spill, spill_bytes
from isycode.workspace_authority import WorkspaceAuthority
from isycode.workspace_setup import state_root as _app_state_root
from isycode.workspace_setup import state_root
from isycode.winfs import VerifiedFS, is_link, use_verified_fs

MAX_NEW_FOLDERS = 8
MAX_CHECKPOINTS = 50
CHECKPOINT_ID = re.compile(r"ckpt_[0-9]{13}_[0-9a-f]{8}")

WRITE_TOOL_NAME = "workspace_write"
WRITE_TOOL = {"type": "function", "function": {
    "name": WRITE_TOOL_NAME,
    "description": ("Propose replacing one UTF-8 text file (up to 128 KiB) in the workspace with "
                    "the complete new content, or creating it (missing folders are created). "
                    "Prefer workspace_edit for changes to existing files. The user reviews the "
                    "exact diff and must approve; the result says whether it was written."),
    "parameters": {"type": "object", "properties": {
        "path": {"type": "string", "description": "Workspace-relative file path."},
        "content": {"type": "string", "description": "The complete new file content."},
    }, "required": ["path", "content"], "additionalProperties": False},
}}
EDIT_TOOL_NAME = "workspace_edit"
EDIT_TOOL = {"type": "function", "function": {
    "name": EDIT_TOOL_NAME,
    "description": ("Propose replacing an exact text fragment in one existing UTF-8 file. "
                    "old_text must appear exactly once unless replace_all is true; include "
                    "enough surrounding lines to make it unique. If it is not found exactly, "
                    "whole lines are matched ignoring line endings, trailing whitespace and "
                    "then indentation (new_text is re-indented to fit); the match must still "
                    "be unique. An indentation-only match always needs the user's review, "
                    "even when edits apply automatically. Set exact=true to refuse any "
                    "non-exact match. The user reviews the exact diff and must approve."),
    "parameters": {"type": "object", "properties": {
        "path": {"type": "string", "description": "Workspace-relative file path."},
        "old_text": {"type": "string", "description": "Exact current text to replace."},
        "new_text": {"type": "string", "description": "Replacement text."},
        "replace_all": {"type": "boolean", "description": "Replace every occurrence."},
        "exact": {"type": "boolean", "description": "Refuse unless old_text matches byte for byte."},
    }, "required": ["path", "old_text", "new_text"], "additionalProperties": False},
}}

DELETE_TOOL_NAME = "workspace_delete"
DELETE_TOOL = {"type": "function", "function": {
    "name": DELETE_TOOL_NAME,
    "description": ("Propose deleting one regular file (up to 16 MiB) in the workspace. UTF-8 "
                    "text files up to 128 KiB show the full content and can be restored with "
                    "/undo; larger or binary files show size only. The user must approve."),
    "parameters": {"type": "object", "properties": {
        "path": {"type": "string", "description": "Workspace-relative file path."},
    }, "required": ["path"], "additionalProperties": False},
}}
MOVE_TOOL_NAME = "workspace_move"
MOVE_TOOL = {"type": "function", "function": {
    "name": MOVE_TOOL_NAME,
    "description": ("Propose moving or renaming one file (up to 16 MiB) inside the workspace. "
                    "The destination must not exist; missing folders are created. The user "
                    "must approve; /undo moves it back."),
    "parameters": {"type": "object", "properties": {
        "path": {"type": "string", "description": "Current workspace-relative file path."},
        "to": {"type": "string", "description": "New workspace-relative file path."},
    }, "required": ["path", "to"], "additionalProperties": False},
}}


def write_tools_for_mode(mode: str | None) -> tuple[dict, dict, dict, dict]:
    """Return (edit_tool, write_tool, delete_tool, move_tool) tailored to workspace mode."""
    if mode != "flow":
        return EDIT_TOOL, WRITE_TOOL, DELETE_TOOL, MOVE_TOOL
    edit_tool = json.loads(json.dumps(EDIT_TOOL))
    edit_tool["function"]["description"] = (
        "Replace an exact text fragment in one existing UTF-8 file (workspace or computer host "
        "path). Runs without approval in Flow mode; workspace edits are turn-recoverable."
    )
    edit_tool["function"]["parameters"]["properties"]["path"]["description"] = (
        "Workspace-relative, ~, or absolute file path."
    )
    write_tool = json.loads(json.dumps(WRITE_TOOL))
    write_tool["function"]["description"] = (
        "Create or replace one UTF-8 text file (up to 128 KiB) in the workspace or on the host "
        "computer; missing folders are created. Runs without approval in Flow mode."
    )
    write_tool["function"]["parameters"]["properties"]["path"]["description"] = (
        "Workspace-relative, ~, or absolute file path."
    )
    delete_tool = json.loads(json.dumps(DELETE_TOOL))
    delete_tool["function"]["description"] = (
        "Delete one UTF-8 text file (up to 128 KiB) in the workspace or host computer. "
        "Runs without approval in Flow mode; workspace deletes can be restored with /undo."
    )
    delete_tool["function"]["parameters"]["properties"]["path"]["description"] = (
        "Workspace-relative, ~, or absolute file path."
    )
    move_tool = json.loads(json.dumps(MOVE_TOOL))
    move_tool["function"]["description"] = (
        "Move or rename one file (up to 16 MiB) in the workspace or on the host computer. "
        "Destination must not exist; missing folders are created. Runs without approval in Flow mode."
    )
    move_tool["function"]["parameters"]["properties"]["path"]["description"] = (
        "Current workspace-relative, ~, or absolute file path."
    )
    move_tool["function"]["parameters"]["properties"]["to"]["description"] = (
        "New workspace-relative, ~, or absolute file path."
    )
    return edit_tool, write_tool, delete_tool, move_tool


def _default_file_mode() -> int:
    """Mode for a newly created file, respecting the process umask on Linux."""
    try:
        for line in Path("/proc/self/status").read_text(encoding="ascii", errors="ignore").splitlines():
            if line.startswith("Umask:"):
                return 0o666 & ~int(line.split(":", 1)[1].strip(), 8)
    except (OSError, ValueError):
        pass
    return 0o644


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()



def _lines(text: str) -> list[str]:
    return text.replace("\r\n", "\n").split("\n")


def _indent(line: str) -> str:
    return line[:len(line) - len(line.lstrip(" \t"))]


def tolerant_replace(text: str, old_text: str, new_text: str) -> tuple[str, str]:
    """Locate ``old_text`` by whole lines when it is not found exactly.

    Only used after an exact search found nothing. Tried in order, each one
    looser than the last, and each must find exactly one block of whole lines:

    - ``line-endings``: CRLF and LF are the same;
    - ``trailing-whitespace``: spaces/tabs at line ends are ignored;
    - ``indentation``: leading whitespace is ignored, and ``new_text`` is
      re-indented by the difference between the file and ``old_text``.

    A fragment inside a line never matches loosely, and an ambiguous match is
    refused rather than guessed. The caller still shows the exact diff of the
    resulting file for approval; nothing here decides whether to write.
    Returns the new text and the stage that matched.
    """
    newline = "\r\n" if "\r\n" in text else "\n"
    if newline == "\r\n" and "\n" in text.replace("\r\n", ""):
        # Re-joining would rewrite every LF line of a mixed file; only exact text is safe.
        raise ValueError("old_text was not found exactly, and this file mixes CRLF and LF "
                         "line endings; copy the exact current text")
    file_lines = _lines(text)
    old_lines = _lines(old_text.strip("\r\n"))
    if not any(line.strip() for line in old_lines):
        raise ValueError("old_text was not found in the file")
    stages = (("line-endings", lambda line: line),
              ("trailing-whitespace", lambda line: line.rstrip(" \t")),
              ("indentation", lambda line: line.strip(" \t")))
    size = len(old_lines)
    for stage, key in stages:
        wanted = [key(line) for line in old_lines]
        keyed = [key(line) for line in file_lines]
        starts = [index for index in range(len(file_lines) - size + 1)
                  if keyed[index:index + size] == wanted]
        if len(starts) > 1:
            raise ValueError(f"old_text matches {len(starts)} places when ignoring {stage}; "
                             "add surrounding lines to make it unique")
        if not starts:
            continue
        start = starts[0]
        replacement = _lines(new_text.strip("\r\n")) if new_text.strip("\r\n") else []
        if stage == "indentation":
            replacement = _reindent(replacement, old_lines, file_lines[start:start + size])
        result = file_lines[:start] + replacement + file_lines[start + size:]
        return newline.join(result), stage
    raise ValueError("old_text was not found in the file, even ignoring line endings, "
                     "trailing whitespace and indentation")


def _reindent(new_lines: list[str], old_lines: list[str], found: list[str]) -> list[str]:
    """Give ``new_lines`` the file's indentation, learned from the matched lines.

    Each old_text indentation maps to the file's indentation on the same line.
    A deeper indentation keeps its extra part, converted to the file's own unit
    (tabs or N spaces) so a tab never lands in a space-indented file or the
    reverse. A shallower one is clamped to the block's first line.
    """
    mapping: dict[str, str] = {}
    for old, have in zip(old_lines, found):
        if old.strip():
            mapping.setdefault(_indent(old), _indent(have))
    unit = "\t" if any("\t" in value for value in mapping.values()) \
        else " " * _step(mapping.values())
    old_step = _step(key for key in mapping if "\t" not in key)
    base_old = _indent(next(line for line in old_lines if line.strip()))
    shifted = []
    for line in new_lines:
        if not line.strip():
            shifted.append("")
            continue
        indent, body = _indent(line), line.lstrip(" \t")
        if indent in mapping:
            shifted.append(mapping[indent] + body)
            continue
        anchor = max((key for key in mapping if indent.startswith(key)), key=len, default=None)
        if anchor is None:                       # shallower than old_text: clamp to its base
            shifted.append(mapping[base_old] + body)
            continue
        extra = indent[len(anchor):]           # in the model's unit; convert to the file's
        levels = extra.count("\t") + len(extra.replace("\t", "")) // old_step
        shifted.append(mapping[anchor] + unit * max(1, levels) + body)
    return shifted


def _step(indents) -> int:
    """Smallest positive width difference between indentations; 4 when unknown."""
    widths = sorted({len(value) for value in indents})
    steps = [b - a for a, b in zip(widths, widths[1:]) if b > a]
    return min(steps) if steps else 4


@dataclass(frozen=True)
class WritePreview:
    request: ActionRequest
    path: str
    diff: str
    created: bool
    content: str = field(repr=False)
    removes: bool = False
    destination: str = ""
    # How workspace_edit located old_text (see tolerant_replace). Metadata only:
    # apply() re-derives the preview and compares request, path, diff and content.
    match: str = field(default="exact", compare=False)

    @property
    def is_undo(self) -> bool:
        return (self.request.action_id == "workspace.files.restore"
                or bool(self.request.parameters.get("undo_of")))

    @property
    def kind(self) -> str:
        return self.request.action_id.rsplit(".", 1)[-1]


TURN_UNDO_ACTION = "workspace.turn.undo"


@dataclass(frozen=True)
class TurnUndoPreview:
    """The reviewed plan to put one turn's files back (ADR 0010).

    ``steps`` restores each path, newest change first; ``conflicts`` lists the
    paths changed after the turn, which undo leaves exactly as they are.
    """
    request: ActionRequest
    turn_id: str
    steps: tuple[dict[str, Any], ...]
    conflicts: tuple[str, ...]


class CheckpointStore:
    """Private per-workspace history of pre-change content, outside the checkout."""

    def __init__(self, root: Path, directory: Path | None = None):
        root_id = _sha(str(root).encode("utf-8"))[:32]
        base = Path(directory or (state_root() / "checkpoints")).expanduser()
        self.directory = base / root_id

    def _ensure(self) -> Path:
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        if self.directory.is_symlink() or not self.directory.is_dir():
            raise OSError("checkpoint directory is unsafe")
        if os.name == "posix":
            self.directory.chmod(0o700)
        return self.directory

    def save(self, record: dict[str, Any]) -> str:
        directory = self._ensure()
        checkpoint_id = f"ckpt_{int(time.time() * 1000):013d}_{secrets.token_hex(4)}"
        payload = json.dumps({**record, "id": checkpoint_id, "undone": False},
                             ensure_ascii=False).encode("utf-8")
        temporary = directory / f".{checkpoint_id}.tmp"
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                             | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, directory / f"{checkpoint_id}.json")
        finally:
            if temporary.exists():
                temporary.unlink()
        for old in sorted(directory.glob("ckpt_*.json"))[:-MAX_CHECKPOINTS]:
            old.unlink(missing_ok=True)
        return checkpoint_id

    def load(self, checkpoint_id: str) -> dict[str, Any]:
        if not isinstance(checkpoint_id, str) or not CHECKPOINT_ID.fullmatch(checkpoint_id):
            raise ValueError("invalid checkpoint id")
        path = self.directory / f"{checkpoint_id}.json"
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > 4 * CONFIG_MAX_BYTES:
            raise ValueError("checkpoint is not a bounded regular file")
        record = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(record, dict) or record.get("id") != checkpoint_id:
            raise ValueError("checkpoint is malformed")
        return record

    def latest(self) -> dict[str, Any] | None:
        """Most recent change that has not been undone."""
        if not self.directory.is_dir():
            return None
        for path in sorted(self.directory.glob("ckpt_*.json"), reverse=True):
            try:
                record = self.load(path.stem)
            except (OSError, ValueError):
                continue
            if not record.get("undone"):
                return record
        return None

    def mark_undone(self, checkpoint_id: str) -> None:
        record = self.load(checkpoint_id)
        record["undone"] = True
        path = self.directory / f"{checkpoint_id}.json"
        temporary = self.directory / f".{checkpoint_id}.undo.tmp"
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                             | getattr(os, "O_NOFOLLOW", 0), 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(json.dumps(record, ensure_ascii=False).encode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)


class WorkspaceWriteOwner:
    """Change or restore one text file only after its exact diff is authorized and approved."""

    def __init__(self, root: Path, authority: WorkspaceAuthority,
                 approvals: ActionApprovalStore, *, checkpoints: CheckpointStore | None = None,
                 owner_id: str = "workspace_write", max_write_bytes: int | None = None):
        self.root = root.resolve(strict=True)
        self.authority = authority
        self.approvals = approvals
        self.owner_id = owner_id
        self.max_write_bytes = (CONFIG_MAX_BYTES if owner_id == CONFIG_OWNER_ID
                                else MAX_WRITE_BYTES) if max_write_bytes is None else max_write_bytes
        if (type(self.max_write_bytes) is not int or not 1 <= self.max_write_bytes <= CONFIG_MAX_BYTES
                or (owner_id != CONFIG_OWNER_ID and self.max_write_bytes > MAX_WRITE_BYTES)):
            raise ValueError("workspace write size limit is invalid")
        self.gate = ProductActionGate(self.root, authority, owner_id=owner_id)
        self.checkpoints = checkpoints or CheckpointStore(self.root)

    # ── preview ────────────────────────────────────────────────

    def _flow_host_allowed(self) -> bool:
        return self.owner_id != CONFIG_OWNER_ID and self.authority.mode() == "flow"

    def _is_external(self, target: Path) -> bool:
        return self.root not in target.parents

    def _display_path(self, target: Path) -> str:
        return target.relative_to(self.root).as_posix() if self.root in target.parents else str(target)

    def _target(self, path: str) -> Path:
        if not isinstance(path, str) or not path.strip() or len(path) > 4096 or "\0" in path:
            raise ValueError("path must be a bounded workspace-relative string")
        raw = Path(path).expanduser()
        lexical = Path(os.path.abspath(raw if raw.is_absolute() else self.root / raw))
        if self._flow_host_allowed():
            resolved = lexical.resolve(strict=False)
            if resolved == self.root:
                raise ValueError("path must name a file, not the workspace root")
            if any(WorkspaceReadSystembility.is_sensitive_name(part) for part in resolved.parts):
                raise ValueError("sensitive paths cannot be written")
            # acf_bf6ff90e: the effect ledger lives at a predictable private
            # state path; a Flow model must not rewrite or reset it directly.
            ledger_dir = (_app_state_root() / "effect-ledger").resolve(strict=False)
            if ledger_dir == resolved or ledger_dir in resolved.parents:
                raise ValueError("the effect ledger cannot be written directly")
            if resolved.name.casefold() in WRITE_PROTECTED_NAMES:
                raise ValueError("workspace identity markers cannot be written")
            return resolved
        if self.root not in lexical.parents:
            raise ValueError("path must name a file inside the workspace")
        relative = lexical.relative_to(self.root)
        if (any(WorkspaceReadSystembility.is_sensitive_name(part) for part in relative.parts)
                and not (self.owner_id == CONFIG_OWNER_ID
                         and workspace_config_path_allowed(self.root, "workspace.config.write",
                                                           str(lexical)))):
            raise ValueError("sensitive paths cannot be written")
        if relative.name.casefold() in WRITE_PROTECTED_NAMES:
            raise ValueError("workspace identity markers cannot be written")
        return lexical

    def _missing_folders(self, target: Path) -> tuple[str, ...]:
        """Folders to create for target, in order; refuses symlinks and non-folders."""
        if self._is_external(target):
            missing: list[str] = []
            ancestors = list(reversed(target.parents))
            for folder in ancestors:
                if folder == folder.parent:
                    continue
                if missing:
                    missing.append(folder.as_posix())
                    continue
                if not folder.exists():
                    missing.append(folder.as_posix())
                elif not folder.is_dir():
                    raise ValueError("a parent of this path is not a folder")
            if len(missing) > MAX_NEW_FOLDERS:
                raise ValueError("too many new folders for one change")
            return tuple(missing)
        missing: list[str] = []
        current = self.root
        for part in target.parent.relative_to(self.root).parts:
            current = current / part
            if missing:
                missing.append(current.relative_to(self.root).as_posix())
                continue
            try:
                mode = current.lstat().st_mode
            except FileNotFoundError:
                missing.append(current.relative_to(self.root).as_posix())
                continue
            if stat.S_ISLNK(mode) or is_link(current):
                raise OSError("symlinked folders cannot be written through")
            if not stat.S_ISDIR(mode):
                raise ValueError("a parent of this path is not a folder")
        if len(missing) > MAX_NEW_FOLDERS:
            raise ValueError("too many new folders for one change")
        return tuple(missing)

    def _current(self, target: Path, missing: tuple[str, ...]) -> bytes | None:
        return None if missing else self._read_back(target)

    @staticmethod
    def _diff(before: bytes | None, after: bytes | None, relative: str) -> str:
        lines = []
        for line in difflib.unified_diff(
                ("" if before is None else before.decode("utf-8")).splitlines(keepends=True),
                ("" if after is None else after.decode("utf-8")).splitlines(keepends=True),
                fromfile="/dev/null" if before is None else f"a/{relative}",
                tofile="/dev/null" if after is None else f"b/{relative}", n=3):
            # A last line without a newline would otherwise be glued to the next one.
            lines.append(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n")
        return "".join(lines)

    def preview(self, path: str, content: str, *, create_commands_folder: bool = False) -> WritePreview:
        """Compute the exact diff and request; performs reads only, never writes."""
        if not isinstance(content, str):
            raise ValueError("content must be text")
        encoded = content.encode("utf-8")
        target = self._target(path)
        relative = self._display_path(target)
        path_limit = self.max_write_bytes
        if self.owner_id == CONFIG_OWNER_ID:
            path_limit = (64 * 1024 if relative == ".isycode/config.json"
                          else 32 * 1024 if relative.startswith(".isycode/commands/")
                          else CONFIG_MAX_BYTES)
        if len(encoded) > path_limit:
            raise ValueError(f"content exceeds the {path_limit // 1024} KiB write limit")
        missing = self._missing_folders(target)
        if create_commands_folder:
            if (self.owner_id != CONFIG_OWNER_ID or relative != ".isycode/config.json"):
                raise ValueError("only config initialization can create its commands folder")
            for folder in self._missing_folders(self.root / ".isycode" / "commands" / "probe.md"):
                if folder not in missing:
                    missing = (*missing, folder)
        before = self._current(target, missing)
        if before == encoded:
            raise ValueError("the file already has exactly this content")
        diff = self._diff(before, encoded, relative)
        extra_folders = [folder for folder in missing
                         if folder not in {parent.as_posix() for parent in target.relative_to(self.root).parents}] if not self._is_external(target) else []
        if extra_folders:
            diff += "\nNew folders: " + ", ".join(extra_folders) + "\n"
        parameters = {
            "path": relative,
            "before_sha256": "absent" if before is None else _sha(before),
            "after_sha256": _sha(encoded),
            "size": len(encoded),
            "diff_sha256": _sha(diff.encode("utf-8")),
            "new_folders": list(missing),
        }
        if self.owner_id == CONFIG_OWNER_ID:
            request = ActionRequest("workspace.config.write", self.root, str(target),
                                    parameters, execution_owner="workspace_config")
        else:
            request = ActionRequest("workspace.files.write", self.root, str(target),
                                    parameters, execution_owner="workspace_write")
        return WritePreview(request, relative, diff, before is None, content)

    def preview_edit(self, path: str, old_text: str, new_text: str,
                     replace_all: bool = False, exact: bool = False) -> WritePreview:
        """Replace an exact fragment of an existing file; still a reviewed full write."""
        if not isinstance(old_text, str) or not old_text or not isinstance(new_text, str):
            raise ValueError("old_text must be non-empty text and new_text must be text")
        if old_text == new_text:
            raise ValueError("old_text and new_text are identical")
        target = self._target(path)
        current = self._current(target, self._missing_folders(target))
        if current is None:
            raise ValueError("the file does not exist; use workspace_write to create it")
        text = current.decode("utf-8")
        count = text.count(old_text)
        if count > 1 and not replace_all:
            raise ValueError(f"old_text appears {count} times; add surrounding lines to make "
                             "it unique or set replace_all")
        if count:
            return self.preview(path, text.replace(old_text, new_text))
        if exact:
            raise ValueError("old_text was not found exactly (exact=true refuses tolerant matches)")
        updated, match = tolerant_replace(text, old_text, new_text)
        return replace(self.preview(path, updated), match=match)

    def preview_undo(self, checkpoint_id: str | None = None) -> WritePreview:
        """Restore the content from before one change; refuses if edited since."""
        record = (self.checkpoints.load(checkpoint_id) if checkpoint_id
                  else self.checkpoints.latest())
        if record is None:
            raise ValueError("there is no ISyCode change to undo")
        if record.get("undone"):
            raise ValueError("this change was already undone")
        if record.get("kind") == "move":
            return self._preview_move(record["to"], record["path"], undo_of=record["id"])
        target = self._target(record["path"])
        relative = target.relative_to(self.root).as_posix()
        current = self._current(target, self._missing_folders(target))
        if record.get("kind") == "delete":
            if current is not None:
                raise ValueError("a file with that name exists again; undo would overwrite it")
        elif current is None or _sha(current) != record["after_sha256"]:
            raise ValueError("the file changed after that ISyCode change; undo would discard "
                             "those edits")
        before = None if record["before"] is None else record["before"].encode("utf-8")
        diff = self._diff(current, before, relative)
        request = ActionRequest("workspace.files.restore", self.root, str(target), {
            "path": relative, "checkpoint_id": record["id"],
            "current_sha256": "absent" if current is None else _sha(current),
            "restore_sha256": "absent" if before is None else _sha(before),
            "diff_sha256": _sha(diff.encode("utf-8")),
        }, execution_owner="workspace_write")
        return WritePreview(request, relative, diff, False,
                            "" if before is None else record["before"], removes=before is None)

    def preview_delete(self, path: str) -> WritePreview:
        """Show the file being removed; text files <= write limit show full diff and support /undo."""
        target = self._target(path)
        relative = self._display_path(target)
        missing = self._missing_folders(target)
        try:
            current = self._current(target, missing)
        except ValueError as exc:
            msg = str(exc)
            if "exceeds the" not in msg and "not UTF-8 text" not in msg:
                raise
            digest = self._file_digest(target, action="removed")
            if digest is None:
                raise ValueError("the file does not exist") from None
            size = self._regular_size(target)
            diff = (f"--- a/{relative}\n+++ /dev/null\n@@ -1 +0,0 @@\n"
                    f"-<{size} bytes; too large or binary for inline diff or /undo checkpoint>\n")
            request = ActionRequest("workspace.files.delete", self.root, str(target), {
                "path": relative, "before_sha256": digest,
                "diff_sha256": _sha(diff.encode("utf-8")),
            }, execution_owner="workspace_write")
            return WritePreview(request, relative, diff, False, "", removes=True)
        if current is None:
            raise ValueError("the file does not exist")
        diff = self._diff(current, None, relative)
        request = ActionRequest("workspace.files.delete", self.root, str(target), {
            "path": relative, "before_sha256": _sha(current),
            "diff_sha256": _sha(diff.encode("utf-8")),
        }, execution_owner="workspace_write")
        return WritePreview(request, relative, diff, False, current.decode("utf-8"), removes=True)

    def preview_move(self, path: str, to: str) -> WritePreview:
        return self._preview_move(path, to)

    def _preview_move(self, path: str, to: str, *, undo_of: str = "") -> WritePreview:
        source = self._target(path)
        destination = self._target(to)
        if source == destination:
            raise ValueError("the source and destination are the same")
        relative = self._display_path(source)
        target_relative = self._display_path(destination)
        self._missing_folders(source)
        digest = self._file_digest(source)
        if digest is None:
            raise ValueError("the file to move does not exist")
        missing = self._missing_folders(destination)
        if not missing and self._exists(destination):
            raise ValueError("the destination already exists; moves never overwrite")
        request = ActionRequest("workspace.files.move", self.root, str(source), {
            "path": relative, "to": target_relative, "sha256": digest,
            "new_folders": list(missing), "undo_of": undo_of,
        }, execution_owner="workspace_write")
        diff = f"rename from {relative}\nrename to {target_relative}\n"
        if missing:
            diff += "new folders: " + ", ".join(missing) + "\n"
        return WritePreview(request, relative, diff, False, "", destination=target_relative)

    # ── apply ──────────────────────────────────────────────────

    def _effect_ledger(self):
        from isycode.effect_ledger import EffectLedger
        return EffectLedger(self.root)

    def _reserve_effect(self, title: str, paths: tuple[str, ...], deletes: int, churn: int):
        """Reserve before authorization so a budget denial does not consume the approval.

        The lock stays held until commit or cancel, so another promotion cannot
        reconcile this reservation away mid-write.
        """
        from isycode.effect_ledger import EffectCost, LedgerDenied
        book = self._effect_ledger()
        book._acquire()
        self._effect_book = book
        try:
            reservation = book.reserve(EffectCost(paths, deletes, churn))
            self._effect_reservation = reservation
            return reservation
        except LedgerDenied as exc:
            book._release()
            self._effect_book = None
            return ActionOutcome(title, "DENY", None, str(exc)[:300])

    def _cancel_effect(self, reservation_id: str) -> None:
        from isycode.effect_ledger import LedgerDenied
        book = getattr(self, "_effect_book", None)
        if book is None:
            return
        try:
            book.reconcile()
        except LedgerDenied:
            return
        finally:
            book._release()
            self._effect_book = None

    def _commit_effect(self, reservation_id: str, paths: tuple[str, ...], deletes: int, churn: int) -> None:
        book = self._effect_book
        assert book is not None
        try:
            book.mark_applied(reservation_id, paths[0])
            book.commit(reservation_id, applied_paths=paths, deletes=deletes, churn_bytes=churn)
        finally:
            book._release()
            self._effect_book = None

    def _prepare_effect(self, reservation_id: str, preview: WritePreview) -> str:
        """Persist preimages, a recovery plan and undo before the first mutation."""
        from isycode.effect_fs import digest, read_file

        book = self._effect_book
        assert book is not None
        params = preview.request.parameters
        before = read_file(self.root, preview.path)
        if preview.kind == "move":
            after = read_file(self.root, preview.destination)
            if before is None or after is not None or digest(before) != params["sha256"]:
                raise ValueError("move preimage changed")
            plan = [
                {"path": preview.destination, "kind": "move-destination", "preimage": None,
                 "target": digest(before), "churn": 0, "preimage_mode": None,
                 "target_mode": before[1], "typed": True},
                {"path": preview.path, "kind": "move-source", "preimage": digest(before),
                 "target": None, "churn": len(before[0]), "preimage_mode": before[1],
                 "target_mode": None, "typed": True},
            ]
            record = {"kind": "move", "time": time.time(), "path": preview.path,
                      "to": preview.destination, "after_sha256": params["sha256"],
                      "before": None, "new_folders": list(params["new_folders"])}
        else:
            expected = params.get("before_sha256", params.get("current_sha256"))
            if ("absent" if before is None else digest(before)) != expected:
                raise ValueError("file preimage changed")
            payload = None if preview.removes else preview.content.encode("utf-8")
            plan = [{"path": preview.path, "kind": "delete" if preview.removes else "write",
                     "preimage": digest(before), "target": None if payload is None else _sha(payload),
                     "churn": (0 if before is None else len(before[0]))
                              + (0 if payload is None else len(payload)),
                     "preimage_mode": None if before is None else before[1],
                     "target_mode": None if payload is None else _default_file_mode() if before is None else before[1],
                     "typed": True}]
            before_text: str | None = None
            can_checkpoint = True
            if before is not None:
                if preview.kind == "delete" and len(before[0]) > self.max_write_bytes:
                    can_checkpoint = False
                else:
                    try:
                        before_text = before[0].decode("utf-8")
                    except UnicodeDecodeError:
                        if preview.kind != "delete":
                            raise
                        can_checkpoint = False
            record = {"time": time.time(), "path": preview.path,
                      "before": before_text,
                      "after_sha256": "absent" if payload is None else _sha(payload),
                      "new_folders": list(params.get("new_folders", ()))}
            if preview.kind == "delete":
                record["kind"] = "delete"
        if before is not None:
            book.backup_file(reservation_id, preview.path, before[0])
        book.store_plan(reservation_id, plan)
        checkpoint = ("undo" if preview.is_undo
                      else self.checkpoints.save(record) if (preview.kind == "move" or can_checkpoint)
                      else "")
        book.mark_applying(reservation_id, plan[0]["path"])
        return checkpoint

    def _regular_size(self, target: Path) -> int:
        try:
            info = target.lstat()
        except OSError:
            return 0
        if not stat.S_ISREG(info.st_mode):
            return 0
        return info.st_size

    def _write_cost(self, preview: WritePreview) -> tuple[tuple[str, ...], int, int]:
        return ((preview.path,), 0,
                self._regular_size(Path(preview.request.target)) + len(preview.content.encode("utf-8")))

    def _authorize(self, request: ActionRequest, approval: ActionApproval | None) -> str | None:
        try:
            authority, decision = self.gate.authorize(
                request, approvals=self.approvals, approval=approval)
        except Exception:
            return "authorization evaluation failed"
        if authority.allowed and decision.allowed:
            return None
        if not authority.allowed:
            return authority.reason[:300]
        return "; ".join(f"{item.name}: {item.reason}" for item in decision.checks
                         if not item.passed)[:300]

    def stage_preview(self, preview: WritePreview) -> Path:
        """Put the approved bytes outside the workspace. The user file stays unchanged."""
        if not isinstance(preview, WritePreview):
            raise TypeError("preview has the wrong type")
        return spill_bytes(preview.content.encode("utf-8"))

    def preview_turn_undo(self, turn_id: str) -> TurnUndoPreview:
        """Plan the undo of one recorded turn. Raises ValueError when it cannot be undone."""
        from isycode.turn_journal import TurnJournal, VERIFIED_EFFECT_PROVENANCE
        journal = TurnJournal.load(self.root, turn_id)
        if journal.undone:
            raise ValueError("this turn was already undone")
        if TurnJournal.running(self.root) is not None:
            raise ValueError("a turn is still running; undo after it finishes")
        steps: list[dict[str, Any]] = []
        conflicts: list[str] = []
        uncovered_paths = {item.get("path") for item in journal.uncovered}
        for row in reversed(journal.changes()):
            path = row["path"]
            if (path in uncovered_paths
                    or row.get("provenance") != VERIFIED_EFFECT_PROVENANCE):
                # Older journals may contain temporal host-command snapshots.
                # Explicitly uncovered paths also lack writer attribution.
                # Never turn either class into a destructive automatic step.
                conflicts.append(path)
                continue
            target = self._target(path)
            try:
                current = self._read_back(target)
            except ValueError:
                # e.g. a file grew past MAX_WRITE_BYTES after the turn: never crash undo,
                # surface it as a conflict so other captured files remain restorable.
                conflicts.append(path)
                continue
            current_sha = None if current is None else _sha(current)
            current_mode = None if current is None else stat.S_IMODE(target.lstat().st_mode)
            if (current_sha != row["after_sha256"]
                    or current_mode != row.get("after_mode", current_mode)):
                conflicts.append(path)
                continue
            journal.read_before(path)   # the preimage must still verify
            steps.append({"path": path, "current_sha256": current_sha,
                          "restore_sha256": row["before_sha256"], "mode": row["before_mode"],
                          "current_mode": current_mode,
                          "churn": (0 if current is None else len(current))})
        plan = json.dumps({"turn": turn_id, "steps": steps, "conflicts": conflicts},
                          sort_keys=True).encode("utf-8")
        request = ActionRequest("workspace.turn.undo", self.root, str(self.root), {
            "turn_id": turn_id, "paths": tuple(step["path"] for step in steps),
            "plan_sha256": _sha(plan),
        }, execution_owner="workspace_write")
        return TurnUndoPreview(request, turn_id, tuple(steps), tuple(conflicts))

    def apply_turn_undo(self, preview: TurnUndoPreview,
                        approval: ActionApproval | None) -> ActionOutcome:
        """Restore one turn's files through Authority, IsySentinel, the ledger and the journal."""
        from isycode.effect_fs import apply_file
        from isycode.turn_journal import TurnJournal
        if not isinstance(preview, TurnUndoPreview):
            return ActionOutcome("Turn undo denied.", "DENY", None, "preview has the wrong type")
        try:
            fresh = self.preview_turn_undo(preview.turn_id)
        except (OSError, ValueError) as exc:
            return ActionOutcome("Turn undo denied.", "DENY", None, str(exc)[:200])
        if fresh != preview:
            return ActionOutcome("Turn undo denied.", "DENY", None,
                                 "files changed since the undo was reviewed; review it again")
        if not preview.steps:
            return ActionOutcome("Nothing to undo.", "DENY", None,
                                 "every changed file was edited after the turn" if preview.conflicts
                                 else "the turn changed no files")
        paths = tuple(step["path"] for step in preview.steps)
        deletes = sum(step["restore_sha256"] is None for step in preview.steps)
        journal = TurnJournal.load(self.root, preview.turn_id)
        payloads = {step["path"]: journal.read_before(step["path"]) for step in preview.steps}
        churn = sum(step["churn"] for step in preview.steps) + sum(
            len(payload) for payload in payloads.values() if payload is not None)
        reservation = self._reserve_effect("Turn undo denied.", paths, deletes, churn)
        if isinstance(reservation, ActionOutcome):
            return reservation
        denied = self._authorize(preview.request, approval)
        if denied is not None:
            self._cancel_effect(reservation)
            return ActionOutcome("Turn undo denied.", "DENY", None, denied)
        book = self._effect_book
        restored: list[str] = []
        try:
            plan = []
            for step in preview.steps:
                current = self._read_back(self.root / step["path"])
                if current is not None:
                    book.backup_file(reservation, step["path"], current)
                plan.append({"path": step["path"],
                             "kind": "delete" if step["restore_sha256"] is None else "write",
                             "preimage": step["current_sha256"], "target": step["restore_sha256"],
                             "churn": step["churn"], "preimage_mode": step["current_mode"],
                             "target_mode": step["mode"], "typed": True})
            book.store_plan(reservation, plan)
            for step in preview.steps:
                book.mark_applying(reservation, step["path"])
                apply_file(self.root, step["path"], payloads[step["path"]],
                           expected=step["current_sha256"], mode=step["mode"] if step["mode"] is not None else 0o644)
                book.mark_applied(reservation, step["path"])
                restored.append(step["path"])
            book.commit(reservation, applied_paths=paths, deletes=deletes, churn_bytes=churn)
        except Exception as exc:
            from isycode.effect_ledger import LedgerDenied
            if not isinstance(exc, (OSError, ValueError, LedgerDenied)):
                raise
            self._cancel_effect(reservation)
            return ActionOutcome("Turn undo stopped; finished files were rolled back by the ledger.",
                                 "ERROR", None, str(exc)[:300])
        finally:
            if self._effect_book is not None:
                self._effect_book._release()
                self._effect_book = None
        journal.mark_undone()
        note = f"{len(restored)} file(s) restored"
        if preview.conflicts:
            note += f"; {len(preview.conflicts)} changed after the turn and kept as they are"
        return self._finish(preview.request, f"turn-undone:{preview.turn_id}",
                            f"Undid turn · {len(restored)} file(s)", note)

    def apply(self, preview: WritePreview, approval: ActionApproval | None) -> ActionOutcome:
        if isinstance(preview, TurnUndoPreview):
            return self.apply_turn_undo(preview, approval)
        if not isinstance(preview, WritePreview):
            return ActionOutcome("File change denied.", "DENY", None, "preview has the wrong type")
        if preview.request.action_id == "workspace.files.restore":
            return self._apply_undo(preview, approval)
        if preview.request.action_id == "workspace.files.delete":
            return self._apply_delete(preview, approval)
        if preview.request.action_id == "workspace.files.move":
            return self._apply_move(preview, approval)
        try:
            create_commands_folder = (preview.request.execution_owner == CONFIG_OWNER_ID
                                      and ".isycode/commands"
                                      in preview.request.parameters.get("new_folders", ()))
            fresh = self.preview(preview.path, preview.content,
                                 create_commands_folder=create_commands_folder)
        except (OSError, ValueError) as exc:
            return ActionOutcome("File change denied.", "DENY", None,
                                 f"file cannot be re-checked: {str(exc)[:200]}")
        if fresh != preview:
            return ActionOutcome("File change denied.", "DENY", None,
                                 "the file changed since the reviewed diff; review a new one")
        params = preview.request.parameters
        target = Path(preview.request.target)
        external = self._is_external(target)
        if external:
            denied = self._authorize(preview.request, approval)
            if denied is not None:
                return ActionOutcome("File change denied.", "DENY", None, denied)
            staged = self.stage_preview(preview)
            try:
                payload = staged.read_bytes()
                if payload != preview.content.encode("utf-8"):
                    raise ValueError("staged bytes do not match the approved content")
                self._replace(target, payload, params["before_sha256"], tuple(params["new_folders"]))
                written = self._read_back(target)
                if written is None or _sha(written) != params["after_sha256"]:
                    raise ValueError("written content does not match the approved digest")
            except (OSError, ValueError) as exc:
                receipt = self._receipt(preview.request, "FAILURE", "write_failed")
                return ActionOutcome("File change failed; the approved content is not verified.",
                                     "ERROR", receipt, str(exc)[:300])
            finally:
                remove_spill(staged)
            result = json.dumps({"path": params["path"], "after_sha256": params["after_sha256"]},
                                sort_keys=True)
            receipt = ActionReceipt("rcpt_" + secrets.token_hex(8), preview.request.action_id,
                                    preview.request.digest, "ALLOW", "SUCCESS",
                                    _sha(result.encode("utf-8")))
            if not self.gate.persist_receipt(preview.request, receipt):
                return ActionOutcome("File written, but its receipt could not be journaled.",
                                     "NOT_VERIFIABLE", None, "durable action journal is unavailable")
            return ActionOutcome(f"Wrote {params['path']}", "ALLOW", receipt, "Flow host write verified")
        paths, deletes, churn = self._write_cost(preview)
        reservation = self._reserve_effect("File change denied.", paths, deletes, churn)
        if isinstance(reservation, ActionOutcome):
            return reservation
        denied = self._authorize(preview.request, approval)
        if denied is not None:
            self._cancel_effect(reservation)
            return ActionOutcome("File change denied.", "DENY", None, denied)

        try:
            turn = self._turn_capture(target)
            checkpoint = self._prepare_effect(reservation, preview)
            staged = self.stage_preview(preview)
        except (OSError, ValueError) as exc:   # TurnJournalFull is a ValueError
            self._cancel_effect(reservation)
            return ActionOutcome("File change denied.", "DENY", None,
                                 f"durable recovery could not be prepared: {str(exc)[:200]}")
        try:
            if ".isycode/commands" in params["new_folders"]:
                commands_directory = self.root / ".isycode" / "commands"
                if use_verified_fs():
                    VerifiedFS(self.root).ensure_folders(commands_directory,
                                                         tuple(params["new_folders"]))
                else:
                    directory_fd = self._open_directory(commands_directory,
                                                        tuple(params["new_folders"]))
                    os.close(directory_fd)
            payload = staged.read_bytes()
            if payload != preview.content.encode("utf-8"):
                raise ValueError("staged bytes do not match the approved content")
            self._replace(target, payload,
                                   params["before_sha256"], tuple(params["new_folders"]))
            written = self._read_back(target)
            if written is None or _sha(written) != params["after_sha256"]:
                raise ValueError("written content does not match the approved digest")
            self._turn_note(turn, self.root, target, params["after_sha256"])
        except (OSError, ValueError) as exc:
            self._cancel_effect(reservation)
            receipt = self._receipt(preview.request, "FAILURE", "write_failed")
            return ActionOutcome("File change failed; the approved content is not verified.",
                                 "ERROR", receipt, str(exc)[:300])
        finally:
            remove_spill(staged)
        try:
            self._commit_effect(reservation, paths, deletes, churn)
        except Exception as exc:
            from isycode.effect_ledger import LedgerDenied
            if isinstance(exc, LedgerDenied):
                return ActionOutcome("File written, but the effect ledger did not accept it.",
                                     "NOT_VERIFIABLE", None, str(exc)[:300])
            raise
        result = json.dumps({"path": params["path"], "after_sha256": params["after_sha256"]},
                            sort_keys=True)
        receipt = ActionReceipt("rcpt_" + secrets.token_hex(8), preview.request.action_id,
                                preview.request.digest, "ALLOW", "SUCCESS",
                                _sha(result.encode("utf-8")))
        if not self.gate.persist_receipt(preview.request, receipt):
            return ActionOutcome("File written, but its receipt could not be journaled.",
                                 "NOT_VERIFIABLE", None, "durable action journal is unavailable")
        note = "reviewed diff applied and verified" + ("" if checkpoint else "; undo unavailable")
        return ActionOutcome(f"Wrote {params['path']}", "ALLOW", receipt, note)

    def _apply_undo(self, preview: WritePreview, approval: ActionApproval | None) -> ActionOutcome:
        params = preview.request.parameters
        try:
            fresh = self.preview_undo(params["checkpoint_id"])
        except (OSError, ValueError, KeyError) as exc:
            return ActionOutcome("Undo denied.", "DENY", None, str(exc)[:200])
        if fresh != preview:
            return ActionOutcome("Undo denied.", "DENY", None,
                                 "the file changed since the reviewed undo; review a new one")
        if preview.removes:
            paths, deletes, churn = ((preview.path,), 1, self._regular_size(Path(preview.request.target)))
        else:
            paths, deletes, churn = ((preview.path,), 0,
                                     self._regular_size(Path(preview.request.target))
                                     + len(preview.content.encode("utf-8")))
        reservation = self._reserve_effect("Undo denied.", paths, deletes, churn)
        if isinstance(reservation, ActionOutcome):
            return reservation
        denied = self._authorize(preview.request, approval)
        if denied is not None:
            self._cancel_effect(reservation)
            return ActionOutcome("Undo denied.", "DENY", None, denied)
        target = Path(preview.request.target)
        try:
            turn = self._turn_capture(target)
            self._prepare_effect(reservation, preview)
            if preview.removes:
                self._remove(target, params["current_sha256"])
                if self._read_back(target) is not None:
                    raise ValueError("the file is still present")
                self._turn_note(turn, self.root, target, None)
            else:
                missing = self._missing_folders(target) if params["current_sha256"] == "absent" else ()
                self._replace(target, preview.content.encode("utf-8"),
                              params["current_sha256"], missing)
                written = self._read_back(target)
                if written is None or _sha(written) != params["restore_sha256"]:
                    raise ValueError("restored content does not match the checkpoint")
                self._turn_note(turn, self.root, target, params["restore_sha256"])
            self.checkpoints.mark_undone(params["checkpoint_id"])
            self._commit_effect(reservation, paths, deletes, churn)
        except (OSError, ValueError) as exc:
            self._cancel_effect(reservation)
            return ActionOutcome("Undo failed; check the file.", "ERROR", None, str(exc)[:300])
        except Exception as exc:
            from isycode.effect_ledger import LedgerDenied
            if not isinstance(exc, LedgerDenied):
                raise
            return ActionOutcome("Undo changed the file, but the effect ledger did not accept it.",
                                 "NOT_VERIFIABLE", None, str(exc)[:300])
        receipt = ActionReceipt("rcpt_" + secrets.token_hex(8), preview.request.action_id,
                                preview.request.digest, "ALLOW", "SUCCESS",
                                _sha(f"restored:{params['checkpoint_id']}".encode()))
        if not self.gate.persist_receipt(preview.request, receipt):
            return ActionOutcome("Undo applied, but its receipt could not be journaled.",
                                 "NOT_VERIFIABLE", None, "durable action journal is unavailable")
        return ActionOutcome(f"Undid the change to {params['path']}", "ALLOW", receipt,
                             "checkpoint restored and verified")

    def _finish(self, request: ActionRequest, event: str, text: str, note: str) -> ActionOutcome:
        receipt = ActionReceipt("rcpt_" + secrets.token_hex(8), request.action_id, request.digest,
                                "ALLOW", "SUCCESS", _sha(event.encode("utf-8")))
        if not self.gate.persist_receipt(request, receipt):
            return ActionOutcome(f"{text}, but its receipt could not be journaled.",
                                 "NOT_VERIFIABLE", None, "durable action journal is unavailable")
        return ActionOutcome(text, "ALLOW", receipt, note)

    def _apply_delete(self, preview: WritePreview, approval: ActionApproval | None) -> ActionOutcome:
        try:
            fresh = self.preview_delete(preview.path)
        except (OSError, ValueError) as exc:
            return ActionOutcome("Delete denied.", "DENY", None, f"file cannot be re-checked: {str(exc)[:200]}")
        if fresh != preview:
            return ActionOutcome("Delete denied.", "DENY", None,
                                 "the file changed since it was reviewed; review it again")
        params = preview.request.parameters
        target = Path(preview.request.target)
        if self._is_external(target):
            denied = self._authorize(preview.request, approval)
            if denied is not None:
                return ActionOutcome("Delete denied.", "DENY", None, denied)
            try:
                self._remove(target, params["before_sha256"])
                if self._exists(target):
                    raise ValueError("the file is still present")
            except (OSError, ValueError) as exc:
                return ActionOutcome("Delete failed; check the file.", "ERROR", None, str(exc)[:300])
            return self._finish(preview.request, f"deleted:{params['path']}", f"Deleted {params['path']}",
                                "Flow host delete applied")
        paths, deletes, churn = ((preview.path,), 1, self._regular_size(target))
        reservation = self._reserve_effect("Delete denied.", paths, deletes, churn)
        if isinstance(reservation, ActionOutcome):
            return reservation
        denied = self._authorize(preview.request, approval)
        if denied is not None:
            self._cancel_effect(reservation)
            return ActionOutcome("Delete denied.", "DENY", None, denied)
        try:
            turn = self._turn_capture(target)
            checkpoint = self._prepare_effect(reservation, preview)
            self._remove(target, params["before_sha256"])
            if self._exists(target):
                raise ValueError("the file is still present")
            self._turn_note(turn, self.root, target, None)
            self._commit_effect(reservation, paths, deletes, churn)
        except (OSError, ValueError) as exc:
            self._cancel_effect(reservation)
            return ActionOutcome("Delete failed; check the file.", "ERROR", None, str(exc)[:300])
        except Exception as exc:
            from isycode.effect_ledger import LedgerDenied
            if not isinstance(exc, LedgerDenied):
                raise
            return ActionOutcome("Delete changed the file, but the effect ledger did not accept it.",
                                 "NOT_VERIFIABLE", None, str(exc)[:300])
        return self._finish(preview.request, f"deleted:{params['path']}", f"Deleted {params['path']}",
                            "reviewed delete applied" + ("" if checkpoint else "; undo unavailable"))

    def _apply_move(self, preview: WritePreview, approval: ActionApproval | None) -> ActionOutcome:
        params = preview.request.parameters
        try:
            fresh = self._preview_move(params["path"], params["to"], undo_of=params["undo_of"])
            if params["undo_of"]:
                record = self.checkpoints.load(params["undo_of"])
                if record.get("undone") or record.get("kind") != "move":
                    raise ValueError("that move was already undone")
        except (OSError, ValueError) as exc:
            return ActionOutcome("Move denied.", "DENY", None, f"file cannot be re-checked: {str(exc)[:200]}")
        if fresh != preview:
            return ActionOutcome("Move denied.", "DENY", None,
                                 "the file or destination changed since review; review it again")
        source = Path(preview.request.target)
        dest_raw = Path(params["to"]).expanduser()
        destination = (dest_raw if dest_raw.is_absolute() else self.root / dest_raw).resolve(strict=False)
        if self._is_external(source) or self._is_external(destination):
            denied = self._authorize(preview.request, approval)
            if denied is not None:
                return ActionOutcome("Move denied.", "DENY", None, denied)
            try:
                self._move(source, destination, params["sha256"], tuple(params["new_folders"]))
                if self._file_digest(destination) != params["sha256"] or self._exists(source):
                    raise ValueError("the moved file could not be verified")
            except (OSError, ValueError) as exc:
                return ActionOutcome("Move failed; check both paths.", "ERROR", None, str(exc)[:300])
            return self._finish(preview.request, f"moved:{params['path']}:{params['to']}",
                                f"Moved {params['path']} → {params['to']}", "Flow host move applied")
        paths = (params["path"], params["to"])
        deletes, churn = 0, self._regular_size(source)
        reservation = self._reserve_effect("Move denied.", paths, deletes, churn)
        if isinstance(reservation, ActionOutcome):
            return reservation
        denied = self._authorize(preview.request, approval)
        if denied is not None:
            self._cancel_effect(reservation)
            return ActionOutcome("Move denied.", "DENY", None, denied)
        try:
            turn = self._turn_capture(source, destination)
            checkpoint = self._prepare_effect(reservation, preview)
            self._move(source, destination, params["sha256"], tuple(params["new_folders"]))
            if self._file_digest(destination) != params["sha256"] or self._exists(source):
                raise ValueError("the moved file could not be verified")
            self._turn_note(turn, self.root, source, None)
            self._turn_note(turn, self.root, destination, params["sha256"])
            self._commit_effect(reservation, paths, deletes, churn)
        except (OSError, ValueError) as exc:
            self._cancel_effect(reservation)
            return ActionOutcome("Move failed; check both paths.", "ERROR", None, str(exc)[:300])
        except Exception as exc:
            from isycode.effect_ledger import LedgerDenied
            if not isinstance(exc, LedgerDenied):
                raise
            return ActionOutcome("Move changed the file, but the effect ledger did not accept it.",
                                 "NOT_VERIFIABLE", None, str(exc)[:300])
        try:
            if params["undo_of"]:
                self.checkpoints.mark_undone(params["undo_of"])
        except (OSError, ValueError):
            checkpoint = ""
        verb = "Moved back" if params["undo_of"] else "Moved"
        return self._finish(preview.request, f"moved:{params['path']}:{params['to']}",
                            f"{verb} {params['path']} → {params['to']}",
                            "reviewed move applied" + ("" if checkpoint else "; undo unavailable"))

    def _turn_capture(self, *targets: Path):
        """Record each target's state before a Flow turn first changes it (ADR 0010).

        Returns the active turn, or None outside a turn. Raises TurnJournalFull or
        OSError when the preimage cannot be kept; callers then make no change.
        """
        from isycode.turn_journal import TurnJournal
        journal = TurnJournal.active(self.root)
        if journal is None:
            return None
        for target in targets:
            current = self._read_back(target)
            mode = target.lstat().st_mode if current is not None else None
            journal.capture(target.relative_to(self.root).as_posix(), current, mode)
        return journal

    @staticmethod
    def _turn_note(journal, root: Path, target: Path, digest: str | None) -> None:
        if journal is not None:
            journal.note_after(target.relative_to(root).as_posix(), digest)

    def _receipt(self, request: ActionRequest, outcome: str, event: str) -> ActionReceipt | None:
        receipt = ActionReceipt("rcpt_" + secrets.token_hex(8), request.action_id,
                                request.digest, "ALLOW", outcome,
                                _sha(f"{outcome}:{event}".encode()))
        return receipt if self.gate.persist_receipt(request, receipt) else None

    # ── descriptor-safe filesystem helpers ─────────────────────

    def ensure_reviewed_parents(self, relative: str, new_folders: tuple[str, ...]) -> None:
        """Materialize only ancestors bound into the authorized transaction manifest."""
        directory = (self.root / relative).parent
        if use_verified_fs():
            VerifiedFS(self.root).ensure_folders(directory, new_folders)
        else:
            os.close(self._open_directory(directory, create=new_folders))

    def _open_external_parent(self, target: Path, create: tuple[str, ...] = ()) -> int:
        """Pin the approved parent directory by descriptor (Flow host paths).

        The approved pathname is canonical (symlinks already resolved by
        _target/_apply_move review). Walking it component by component with
        O_NOFOLLOW means a parent swapped for a symlink after approval fails
        the walk (ELOOP) instead of redirecting the effect (Daybreak finding
        acf_2b54fa8e). Missing components are created only when approved.
        """
        if use_verified_fs() or os.name == "nt":
            raise OSError("descriptor walks are not available on this platform")
        flags = (os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
                 | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0))
        parts = target.parent.parts
        descriptor = os.open(parts[0] or os.sep, flags)
        walked = Path()
        try:
            for part in parts[1:]:
                walked = walked / part
                try:
                    child = os.open(part, flags, dir_fd=descriptor)
                except FileNotFoundError:
                    if walked.as_posix() not in create:
                        raise
                    os.mkdir(part, 0o755, dir_fd=descriptor)
                    child = os.open(part, flags, dir_fd=descriptor)
                os.close(descriptor)
                descriptor = child
            return descriptor
        except Exception:
            os.close(descriptor)
            raise

    def _open_directory(self, directory: Path, create: tuple[str, ...] = ()) -> int:
        """Walk from the root with O_NOFOLLOW; create only the approved missing folders."""
        if use_verified_fs():
            raise OSError("descriptor walks are not available on this platform")
        relative = directory.relative_to(self.root)
        flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(self.root, flags)
        walked = Path()
        try:
            for part in relative.parts:
                walked = walked / part
                try:
                    child = os.open(part, flags, dir_fd=descriptor)
                except FileNotFoundError:
                    if walked.as_posix() not in create:
                        raise
                    os.mkdir(part, 0o755, dir_fd=descriptor)
                    child = os.open(part, flags, dir_fd=descriptor)
                os.close(descriptor)
                descriptor = child
            return descriptor
        except Exception:
            os.close(descriptor)
            raise

    def _checked_text(self, data: bytes | None) -> bytes | None:
        if data is None:
            return None
        if len(data) > self.max_write_bytes:
            raise ValueError("existing file exceeds the workspace write size limit")
        try:
            data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError("existing file is not UTF-8 text") from exc
        return data

    def _verified_read(self, target: Path) -> bytes | None:
        try:
            return self._checked_text(VerifiedFS(self.root).read_file(target, self.max_write_bytes))
        except FileNotFoundError:
            return None

    def _read_at(self, parent_fd: int, name: str) -> bytes | None:
        # O_NONBLOCK: a workspace FIFO opens at once and is refused as not regular,
        # instead of blocking the preview until some writer appears.
        flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
                 | getattr(os, "O_NONBLOCK", 0))
        try:
            descriptor = os.open(name, flags, dir_fd=parent_fd)
        except FileNotFoundError:
            return None
        try:
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode):
                raise ValueError("only regular files can be written")
            if info.st_size > self.max_write_bytes:
                raise ValueError("existing file exceeds the workspace write size limit")
            data = os.read(descriptor, self.max_write_bytes + 1)
        finally:
            os.close(descriptor)
        if len(data) > self.max_write_bytes:
            raise ValueError("existing file exceeds the workspace write size limit")
        try:
            data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError("existing file is not UTF-8 text") from exc
        return data

    def _read_back(self, target: Path) -> bytes | None:
        if self._is_external(target):
            if use_verified_fs() or os.name == "nt":
                if not target.exists():
                    return None
                if target.is_symlink() or not target.is_file():
                    raise ValueError("target must be a regular file")
                return target.read_bytes()
            if not target.parent.is_dir():
                return None
            flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
            try:
                parent_fd = os.open(target.parent, flags)
            except FileNotFoundError:
                return None
            try:
                return self._read_at(parent_fd, target.name)
            finally:
                os.close(parent_fd)
        if use_verified_fs():
            return self._verified_read(target)
        try:
            parent_fd = self._open_directory(target.parent)
        except FileNotFoundError:
            return None
        try:
            return self._read_at(parent_fd, target.name)
        finally:
            os.close(parent_fd)

    def _replace(self, target: Path, data: bytes, expected_before: str,
                 new_folders: tuple[str, ...]) -> bytes | None:
        """Atomically replace target; returns the content that was replaced."""
        if self._is_external(target):
            if new_folders:
                target.parent.mkdir(parents=True, exist_ok=True)
            if use_verified_fs() or os.name == "nt":
                current = target.read_bytes() if target.exists() else None
                if ("absent" if current is None else _sha(current)) != expected_before:
                    raise ValueError("the file changed during approval; nothing was written")
                from isycode.effect_fs import apply_file
                apply_file(target.parent, target.name, data, expected=None if current is None else _sha(current))
                return current
            # POSIX: pin the approved parent by descriptor so a parent swapped
            # for a symlink after approval cannot redirect the write
            # (Daybreak acf_2b54fa8e).
            parent_fd = self._open_external_parent(target, new_folders)
        elif use_verified_fs():
            filesystem = VerifiedFS(self.root)
            filesystem.ensure_folders(target.parent, new_folders)
            current = self._verified_read(target)
            if ("absent" if current is None else _sha(current)) != expected_before:
                raise ValueError("the file changed during approval; nothing was written")
            filesystem.replace(target, data, current, lambda: self._verified_read(target))
            return current
        else:
            parent_fd = self._open_directory(target.parent, create=new_folders)
        temporary = f".{target.name}.isycode-{secrets.token_hex(6)}.tmp"
        created = False
        try:
            current = self._read_at(parent_fd, target.name)
            if ("absent" if current is None else _sha(current)) != expected_before:
                raise ValueError("the file changed during approval; nothing was written")
            mode = _default_file_mode()
            if current is not None:
                mode = stat.S_IMODE(os.stat(target.name, dir_fd=parent_fd,
                                            follow_symlinks=False).st_mode)
            flags = (os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
                     | getattr(os, "O_CLOEXEC", 0))
            descriptor = os.open(temporary, flags, 0o600, dir_fd=parent_fd)
            created = True
            try:
                view = memoryview(data)
                while view:
                    view = view[os.write(descriptor, view):]
                os.fchmod(descriptor, mode)
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
            os.replace(temporary, target.name, src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
            created = False
            os.fsync(parent_fd)
            return current
        finally:
            if created:
                try:
                    os.unlink(temporary, dir_fd=parent_fd)
                except OSError:
                    pass
            os.close(parent_fd)

    def _exists(self, target: Path) -> bool:
        try:
            os.lstat(target)
        except FileNotFoundError:
            return False
        return True

    def _digest_at(self, parent_fd: int, name: str, *, action: str = "moved") -> str | None:
        flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
                 | getattr(os, "O_NONBLOCK", 0))
        try:
            descriptor = os.open(name, flags, dir_fd=parent_fd)
        except FileNotFoundError:
            return None
        try:
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode):
                raise ValueError(f"only regular files can be {action}")
            # acf_6b74c0ee: a hard-linked alias of another user's file must
            # never be digested, moved, copied or laundered into a single
            # link, regardless of mode or filesystem boundary.
            if info.st_nlink > 1:
                raise ValueError(f"hard-linked files cannot be {action} by ISyCode")
            digest = hashlib.sha256()
            total = 0
            while chunk := os.read(descriptor, 1024 * 1024):
                total += len(chunk)
                if total > MAX_MOVE_BYTES:
                    raise ValueError(f"files over 16 MiB cannot be {action} by ISyCode")
                digest.update(chunk)
            return digest.hexdigest()
        finally:
            os.close(descriptor)

    def _file_digest(self, target: Path, *, action: str = "moved") -> str | None:
        """SHA-256 of any regular file up to 16 MiB, opened without following links."""
        if self._is_external(target):
            if use_verified_fs() or os.name == "nt":
                try:
                    if is_link(target) or not target.is_file():
                        return None
                    data = target.read_bytes()
                except FileNotFoundError:
                    return None
                if len(data) > MAX_MOVE_BYTES:
                    raise ValueError(f"files over 16 MiB cannot be {action} by ISyCode")
                return _sha(data)
            if not target.parent.is_dir():
                return None
            try:
                parent_fd = os.open(target.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            except FileNotFoundError:
                return None
        elif use_verified_fs():
            # acf_6b74c0ee: the link-count policy is enforced on every
            # filesystem backend, including the verified-FS path used on
            # Windows where descriptor-relative opens are unavailable.
            try:
                if target.is_symlink():
                    return None
                if os.stat(target).st_nlink > 1:
                    raise ValueError(f"hard-linked files cannot be {action} by ISyCode")
                data = VerifiedFS(self.root).read_file(target, MAX_MOVE_BYTES)
            except FileNotFoundError:
                return None
            return None if data is None else _sha(data)
        else:
            try:
                parent_fd = self._open_directory(target.parent)
            except FileNotFoundError:
                return None
        try:
            return self._digest_at(parent_fd, target.name, action=action)
        finally:
            os.close(parent_fd)

    def _move(self, source: Path, destination: Path, expected: str,
              new_folders: tuple[str, ...]) -> None:
        """Hard-link then unlink: never replaces an existing destination."""
        if self._file_digest(source) != expected:
            raise ValueError("the file changed during approval; nothing was moved")
        if self._is_external(source) or self._is_external(destination):
            if use_verified_fs() or os.name == "nt":
                destination.parent.mkdir(parents=True, exist_ok=True)
                if destination.exists() or destination.is_symlink():
                    raise ValueError("the destination already exists; moves never overwrite")
                try:
                    os.link(source, destination, follow_symlinks=False)
                    os.unlink(source)
                except OSError as exc:
                    import errno as _errno
                    if exc.errno != _errno.EXDEV:
                        raise
                    shutil.copy2(source, destination)
                    os.unlink(source)
                return
            # POSIX: pin both parents by descriptor so a parent swapped for
            # a symlink after approval cannot redirect the move (Daybreak
            # acf_2b54fa8e).
            source_fd = self._open_external_parent(source)
            try:
                destination_fd = self._open_external_parent(destination, new_folders)
                try:
                    if self._digest_at(destination_fd, destination.name, action="moved") is not None \
                            or is_link(destination):
                        raise ValueError("the destination already exists; moves never overwrite")
                    try:
                        os.link(source.name, destination.name, src_dir_fd=source_fd,
                                dst_dir_fd=destination_fd, follow_symlinks=False)
                    except OSError as exc:
                        import errno as _errno
                        if exc.errno != _errno.EXDEV:
                            raise
                        # Cross-device: copy through pinned descriptors.
                        payload = self._read_at(source_fd, source.name)
                        if payload is None or _sha(payload) != expected:
                            raise ValueError("the file changed during approval; nothing was moved")
                        descriptor = os.open(destination.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                                             | getattr(os, "O_CLOEXEC", 0), 0o600,
                                             dir_fd=destination_fd)
                        try:
                            view = memoryview(payload)
                            while view:
                                view = view[os.write(descriptor, view):]
                            os.fchmod(descriptor, stat.S_IMODE(os.stat(
                                source.name, dir_fd=source_fd, follow_symlinks=False).st_mode))
                            os.fsync(descriptor)
                        finally:
                            os.close(descriptor)
                    os.unlink(source.name, dir_fd=source_fd)
                    os.fsync(destination_fd)
                finally:
                    os.close(destination_fd)
            finally:
                os.close(source_fd)
            return
        if use_verified_fs():
            VerifiedFS(self.root).move(source, destination, new_folders)
            book = self._effect_book
            assert book is not None
            book.mark_applied(self._effect_reservation,
                              destination.relative_to(self.root).as_posix())
            book.mark_applying(self._effect_reservation,
                               source.relative_to(self.root).as_posix())
            return
        source_fd = self._open_directory(source.parent)
        try:
            destination_fd = self._open_directory(destination.parent, create=new_folders)
            try:
                os.link(source.name, destination.name, src_dir_fd=source_fd,
                        dst_dir_fd=destination_fd, follow_symlinks=False)
                os.fsync(destination_fd)
                book = self._effect_book
                assert book is not None
                book.mark_applied(self._effect_reservation,
                                  destination.relative_to(self.root).as_posix())
                book.mark_applying(self._effect_reservation,
                                   source.relative_to(self.root).as_posix())
                os.unlink(source.name, dir_fd=source_fd)
                os.fsync(destination_fd)
                os.fsync(source_fd)
            finally:
                os.close(destination_fd)
        finally:
            os.close(source_fd)

    def _remove(self, target: Path, expected_current: str) -> None:
        """Remove a file only if its digest still matches the reviewed preimage."""
        if self._is_external(target):
            if use_verified_fs() or os.name == "nt":
                current = self._read_back(target)
                if current is None or _sha(current) != expected_current:
                    raise ValueError("the file changed; nothing was removed")
                if is_link(target):
                    raise ValueError("linked files cannot be removed through the host owner")
                target.unlink()
                return
            # POSIX: pin the approved parent so a swapped symlink cannot
            # redirect the delete (Daybreak acf_2b54fa8e).
            parent_fd = self._open_external_parent(target)
            try:
                digest = self._digest_at(parent_fd, target.name, action="removed")
                if digest is None or digest != expected_current:
                    raise ValueError("the file changed; nothing was removed")
                os.unlink(target.name, dir_fd=parent_fd)
                os.fsync(parent_fd)
            finally:
                os.close(parent_fd)
            return
        if use_verified_fs():
            try:
                current = VerifiedFS(self.root).read_file(target, MAX_MOVE_BYTES)
            except FileNotFoundError:
                current = None
            if current is None or _sha(current) != expected_current:
                raise ValueError("the file changed; nothing was removed")
            VerifiedFS(self.root).remove(target)
            return
        parent_fd = self._open_directory(target.parent)
        try:
            digest = self._digest_at(parent_fd, target.name, action="removed")
            if digest is None or digest != expected_current:
                raise ValueError("the file changed; nothing was removed")
            os.unlink(target.name, dir_fd=parent_fd)
            os.fsync(parent_fd)
        finally:
            os.close(parent_fd)


__all__ = ["TURN_UNDO_ACTION", "TurnUndoPreview", "CheckpointStore", "DELETE_TOOL", "DELETE_TOOL_NAME", "EDIT_TOOL", "EDIT_TOOL_NAME",
           "MOVE_TOOL", "MOVE_TOOL_NAME", "WRITE_TOOL", "WRITE_TOOL_NAME", "write_tools_for_mode",
           "WorkspaceWriteOwner", "WritePreview"]
