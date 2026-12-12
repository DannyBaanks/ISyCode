"""Explicit host directories for a top-level Flow chat, scoped to one tool call."""

from __future__ import annotations

from pathlib import Path

from isycode.workspace_authority import WorkspaceAuthority, WorkspaceAuthorityError
from isycode.workspace_folders import WorkspaceFolders

GIT = frozenset({"git.status", "git.diff", "git.commit"})
PACK = frozenset({"workspace.files.read", "workspace.files.list"})
EDITS = frozenset({"workspace.files.read", "workspace.files.write", "workspace.files.transaction"})
FILES = frozenset(
    {
        "workspace_list",
        "workspace_read",
        "workspace_read_image",
        "workspace_search",
        "workspace_grep",
        "workspace_edit",
        "workspace_write",
        "workspace_move",
        "workspace_delete",
        "workspace_run",
        "workspace_pack",
        "workspace_edit_pack",
    }
)


def describe_folders(tools):
    """Called on the per-turn schema copy only."""
    selector = {
        "type": "string",
        "description": (
            "Folder alias, absolute directory, ~/ path or path relative to the launch "
            "workspace (including sibling folders). Use relative paths inside it."
        ),
    }
    for tool in tools:
        function = tool["function"]
        name = function["name"]
        if name in FILES:
            function["parameters"]["properties"]["folder"] = dict(selector)
        elif name in {"git_status", "git_diff", "git_commit"}:
            function["parameters"]["properties"]["repository"] = {
                **selector,
                "description": selector["description"] + " Select the exact Git root.",
            }


def host_directory(main: Path, selector: str, *, write: bool = False) -> Path:
    if not isinstance(selector, str) or not selector.strip() or "\0" in selector:
        raise ValueError("Select one existing directory by alias or path")
    if selector in {"main", "."}:
        return main
    if "/" not in selector and "\\" not in selector:
        folders = WorkspaceFolders(main)
        if any(f["alias"] == selector for f in folders.list()):
            return folders.resolve(selector, write=write)
    try:
        target = (main / Path(selector).expanduser()).resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ValueError("Folder or alias unavailable. Use an existing directory.") from exc
    if not target.is_dir():
        raise ValueError("The selected path is not a directory")
    return target


class FlowFolderAuthority(WorkspaceAuthority):
    """Bind Git and pack owners to the selected root without saving any grant there."""

    def __init__(
        self, origin: WorkspaceAuthority, selector: str, actions: frozenset[str], *, write=False
    ):
        if not origin.host_flow_enabled():
            raise ValueError("Selecting a host directory requires Flow")
        if actions not in (GIT, PACK, EDITS):
            raise ValueError("Unsupported folder operation")
        self.origin = origin
        self.selector = selector
        self.write = write
        self.actions = actions
        target = host_directory(origin.root, selector, write=write)
        super().__init__(target, state_directory=origin.state_directory.parent)
        self.identity = self._identity(target)

    @staticmethod
    def _identity(target):
        info = target.stat()
        return target, info.st_dev, info.st_ino

    def effective_policy(self):
        source = self.origin.effective_policy()
        if source.get("mode") != "flow" or self.origin.ishyp_role is not None:
            raise WorkspaceAuthorityError("Host Flow is no longer enabled")
        try:
            current = host_directory(self.origin.root, self.selector, write=self.write)
            if self._identity(current) != self.identity:
                raise ValueError("Folder identity changed")
        except (OSError, ValueError) as exc:
            raise WorkspaceAuthorityError("The selected directory changed") from exc
        local = self.policy()["grants"]
        grants = {
            action: source["grants"][action]
            for action in self.actions
            if action in source["grants"] and local.get(action, {}).get("enabled") is not False
        }
        return {**source, "workspace_root": str(self.root), "grants": grants}

    def mode(self):
        return self.effective_policy()["mode"]


def resolve_file_arguments(main, name, arguments):
    """Ordinary host tools retain the launch policy and their standard path checks."""
    selector = arguments.pop("folder")
    base = host_directory(
        main,
        selector,
        write=name
        in {
            "workspace_write",
            "workspace_edit",
            "workspace_move",
            "workspace_delete",
        },
    )
    keys = ("path", "to") if name == "workspace_move" else ("path",)
    if name == "workspace_run":
        keys = ("cwd",)
    for key in keys:
        if key not in arguments and name not in {
            "workspace_run",
            "workspace_list",
            "workspace_search",
            "workspace_grep",
        }:
            continue
        value = arguments.get(key, ".")
        if (
            not isinstance(value, str)
            or not value
            or Path(value).is_absolute()
            or ".." in Path(value).parts
        ):
            raise ValueError("Use paths relative to the selected folder")
        arguments[key] = str(base / value)
