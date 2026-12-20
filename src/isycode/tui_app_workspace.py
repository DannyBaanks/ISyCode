"""Git, shell commands, file writes, and workspace read requests.

Moved verbatim from tui.py. TUIApp inherits this mixin.
"""
from __future__ import annotations

from isycode.agent_tools import prepare_write, prepare_command

import asyncio
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from isycode.tui import TUIApp
import json
import shlex
import time as _time
from pathlib import Path
from textual.app import ScreenStackError
from textual.css.query import NoMatches
from textual.dom import NoScreen
from isycode.crash_log import write_crash_log
from isycode.workspace_authority import OneShotActionAuthority, WorkspaceAuthority, WorkspaceAuthorityError
from isycode.file_picker import ContextFilePickerOwner, FilePickerUnavailable
from isycode.action_runtime import LocalWorkspaceReadOwner, LPSSymbolOwner
from isycode.prompt_expansion import read_result_text
from isycode.git_owner import GitOwner, git_executable
from isycode.command_runner import COMMAND_DEFAULT_STAGE_BYTES, CommandRunOwner, sandbox_executable
from isycode.workspace_write import DELETE_TOOL_NAME, MOVE_TOOL_NAME, WorkspaceWriteOwner
from isycode.workspace_transaction import WorkspaceTransactionOwner
from isycode.authority_view import displayed_on
from isycode.localization import tr
from isycode.security import ActionRequest
from isycode.diff_view import change_counts
from isycode.tui_diff import applied_diff_card
from rich.text import Text
from textual.widgets import Button, Static
from isycode.tui_widgets import Collapsible
from isycode.tui_theme import MUTED, GREEN, YELLOW, RED, CYAN, SECURITY
from isycode.tui_widgets import ChatArea, CommandOutputCard
from isycode.tui_composer import IdeaBox, ShellBox
from isycode.tui_screens_approval import (
    BatchApprovalScreen, ContextAccessScreen, WriteApprovalScreen,
    CommandApprovalScreen, CommitApprovalScreen,
)
from isycode.tui_screens_sessions import ShellProcessesScreen, shell_job_active
from isycode.catalog import ISYCODE_AGENTS, ISYCODE_SUBAGENTS, ISYCO_MOTORS
from isycode.file_picker import SiblingFolderPickerOwner
from isycode.folder_screens import AddWorkspaceFolderScreen, AutomaticEditsWarningScreen
from isycode.providers import resolved_chat_model, selected_provider_name
from isycode.user_defaults import UserDefaultsStore
from isycode.workspace_config_owner import WorkspaceConfigOwner
from isycode.workspace_setup import shared_root_warning
from typing import Any


def ishyp_lane_kind(lane) -> str | None:
    """'fix' / 'audit' for a conversation lane owned by ISHYP, else None.

    The orchestrator lane deliberately clears ishyp_role (it keeps the window's
    mode for access requests), so the lane key is what identifies it: an ISHYP
    lane must NEVER pop an approval screen on the user.
    """
    if lane is None:
        return None
    role = getattr(lane, "ishyp_role", None)
    if role == "audit":
        return "audit"
    if role in {"fix", "any"}:
        return "fix"
    key = str(getattr(lane, "key", "") or "")
    if key.startswith("ishyp:"):
        return "audit" if "orq" in key else "fix"
    return None


_READONLY_PROGRAMS = frozenset({
    "grep", "rg", "ls", "cat", "head", "tail", "wc", "find", "file", "stat",
    "diff", "sort", "uniq", "cut", "tr",
})
_GIT_READONLY = frozenset({"log", "status", "diff", "show", "rev-parse", "ls-files",
                           "blame", "describe", "show-ref", "cat-file"})


def _git_subcommand(argv: list[str]) -> str | None:
    index = 1
    while index < len(argv):
        argument = argv[index]
        if argument in {"-C", "-c", "--git-dir", "--work-tree"}:
            index += 2
            continue
        if argument.startswith("-"):
            index += 1
            continue
        return argument
    return None


def readonly_argv(argv) -> bool:
    """True for an inspection command that cannot modify anything.

    This is the deterministic half of the ISHYP permission policy: a grep, a
    `git log` or a `cat` is decided by code, never by a model turn.
    """
    try:
        argv = [str(item) for item in (argv or ())]
        if not argv:
            return False
        from pathlib import PurePath
        program = PurePath(argv[0]).name
        if program in _READONLY_PROGRAMS:
            if program == "find" and any(a in {"-delete", "-exec", "-execdir", "-ok"} for a in argv):
                return False
            return True
        if program == "git":
            if _git_subcommand(argv) not in _GIT_READONLY:
                return False
            return not any(a in {"-o", "--output", "--ext-diff"} for a in argv)
    except (TypeError, ValueError, OSError):
        return False
    return False


def ishyp_sandbox_command_is_quiet(lane, request) -> bool:
    """An ISHYP lane's sandboxed command never stops production with a modal.

    Sandboxed worktree commands and read-only inspections run quietly.
    Unsandboxed host execution is never quiet on a worker lane (even when worker
    Flow is toggled on); host commands must go through the orchestrator.
    """
    try:
        if ishyp_lane_kind(lane) is None or request.action_id != "workspace.command.run":
            return False
        parameters = request.parameters or {}
        if readonly_argv(parameters.get("argv")):
            return True        # inspection never waits for a model decision
        if not parameters.get("host_execution"):
            return True
        return False
    except AttributeError:
        return False


class WorkspaceMixin:
    def _workspace_authority(self, root: Path | None = None) -> WorkspaceAuthority:
        """Build authority with the active ISHYP lane's ephemeral grants, if any."""
        lane = self._active_lane()
        role = getattr(lane, "ishyp_role", None)
        ishyp_flow = bool(getattr(lane, "ishyp_flow", False)) and role in {"fix", "any"}
        mode_fn = getattr(self, "_workspace_mode", None)
        ishyp_quiet = ishyp_flow or (
            role in {"fix", "any"}
            and self._workspace_root is not None
            and callable(mode_fn)
            and mode_fn(self._workspace_root) == "flow"
        )
        return WorkspaceAuthority(
            root or getattr(lane, "workspace_root_override", None) or self._workspace_root,
            ishyp_role=role,
            ishyp_quiet=ishyp_quiet,
            ishyp_flow=ishyp_flow,
        )

    def _open_context_menu(self) -> None:
        entries = [self._entry("Load workspace AGENTS.md", "context_project", "",
                               "Reads only this workspace's AGENTS.md through its read permission."),
                   self._entry("Choose context file (.md / .txt)", "context_inject", "",
                               "Choose a document here or in a sibling project; external files ask for explicit permission."),
                   self._entry("Workspace overview · AGENTS.md, ISyMem & permissions",
                               "workspace_onboarding_open", "",
                               "Inspect real state of AGENTS.md, ISyMem, .isyroot, IsySentinel and the action ledger."),
                   self._entry("Workspace memory policy…", "workspace_memory_policy", "",
                               "Configure shared ISyMem context policy for this workspace without granting permissions.")]
        try:
            agents_absent = not (self._workspace_root / "AGENTS.md").exists()
        except OSError:
            agents_absent = False
        if agents_absent:
            entries.insert(1, self._entry(
                "Create workspace AGENTS.md…", "workspace_create_agents", "",
                "Prepare a starter AGENTS.md with diff review; never overwrites an existing file or grants permissions."))
        if self._agent_context:
            entries.insert(0, self._entry(
                tr("Injected · {path}", path=self._agent_context['path']), "context_info", "",
                tr("ISyCode local receipt {value} verified PASS. Content stays in this process memory.", value=self._agent_context['receipt_id'][:12])))
            entries.append(self._entry("Remove injected context", "context_clear", ""))
        self._menu_stack = []
        self._render_menu("context_menu", tr("Context · workspace documents"), entries)

    def _inspect_workspace_onboarding(self, *, verify_ledger: bool = False):
        from isycode.workspace_onboarding import inspect_workspace_onboarding
        journal_summary = "" if verify_ledger else getattr(getattr(self, "_sentinel_feed", None), "journal", "")
        return inspect_workspace_onboarding(
            self._workspace_root,
            launch_dir=self._launch_dir,
            root_source=self._workspace_identity.workspace_root_source,
            agent_context=self._agent_context,
            ledger_summary=journal_summary,
            verify_ledger=verify_ledger,
        )

    def _paint_workspace_onboarding_rail(self, state=None):
        if not self.is_mounted or not self.screen_stack:
            return state
        from isycode.workspace_onboarding import format_rail_summary
        try:
            current = state if state is not None else self._inspect_workspace_onboarding(verify_ledger=False)
        except (OSError, ValueError):
            return None
        agents_line, mem_line, ledger_line = format_rail_summary(current)
        root_screen = self.screen_stack[0]
        for widget_id, text_line in (
            ("#workspace-agents-label", agents_line),
            ("#workspace-memory-label", mem_line),
            ("#workspace-ledger-label", ledger_line),
        ):
            try:
                root_screen.query_one(widget_id, Static).update(text_line)
            except (NoMatches, NoScreen, ScreenStackError):
                continue
        return current

    async def _open_workspace_onboarding(self) -> None:
        from isycode.tui_screens_onboarding import WorkspaceOnboardingDialog
        try:
            state = await asyncio.to_thread(self._inspect_workspace_onboarding, verify_ledger=True)
        except (OSError, ValueError) as exc:
            self._append("  " + tr("Workspace state could not be inspected ({name}).", name=type(exc).__name__), YELLOW)
            return
        self._paint_workspace_onboarding_rail(state)
        action = await self._await_screen(WorkspaceOnboardingDialog(state))
        if action == "create_agents":
            await self._create_workspace_agents_md()
        elif action == "load_agents":
            if state.instructions.loaded and self._agent_context and self._agent_context.get("text"):
                from isycode.file_preview import FilePreviewScreen
                self.push_screen(FilePreviewScreen("AGENTS.md", self._agent_context["text"]))
            else:
                await self._load_project_context()
                self._paint_workspace_onboarding_rail()
        elif action == "memory_policy":
            await self._configure_workspace_memory_policy()
        elif action == "permissions":
            self._open_authority_menu()

    async def _create_workspace_agents_md(self) -> bool:
        from isycode.workspace_onboarding import prepare_agents_md_creation
        try:
            owner, preview = await asyncio.to_thread(
                prepare_agents_md_creation,
                self._workspace_root,
                WorkspaceAuthority(self._workspace_root),
                self._action_approvals,
            )
        except FileExistsError:
            self._append("  " + tr("AGENTS.md already exists; it was left untouched."), YELLOW)
            return False
        except (OSError, ValueError, WorkspaceAuthorityError) as exc:
            self._append("  " + tr("AGENTS.md could not be prepared · {value}", value=str(exc)[:180]), YELLOW)
            return False
        if not await self._await_screen(WriteApprovalScreen(preview)):
            self._append("  " + tr("AGENTS.md was not created."), MUTED)
            return False
        approval = self._action_approvals.issue(preview.request, ttl_seconds=60)
        outcome = await self._settled_file_effect(owner.apply, preview, approval)
        if outcome.decision == "ALLOW" and outcome.receipt is not None:
            self._append(
                "  " + tr(
                    "AGENTS.md created · receipt {receipt} · guidance only; no permissions changed.",
                    receipt=outcome.receipt.receipt_id,
                ),
                GREEN,
            )
            self._paint_workspace_onboarding_rail()
            return True
        self._append(
            "  " + tr(
                "AGENTS.md was not created ({reason}) · enable file edits in Settings → Authority & Security first.",
                reason=outcome.reason[:180],
            ),
            YELLOW,
        )
        return False

    async def _configure_workspace_memory_policy(self) -> str | None:
        from isycode.tui_screens_onboarding import MemoryPolicyDialog
        from isycode.workspace_onboarding import MemoryPolicyStore, memory_policy_label
        try:
            state = await asyncio.to_thread(self._inspect_workspace_onboarding, verify_ledger=False)
        except (OSError, ValueError) as exc:
            self._append("  " + tr("Memory policy could not be inspected ({name}).", name=type(exc).__name__), YELLOW)
            return None
        chosen = await self._await_screen(MemoryPolicyDialog(state))
        if not chosen:
            return None
        try:
            await asyncio.to_thread(MemoryPolicyStore().set, self._workspace_root, chosen)
        except (OSError, ValueError) as exc:
            self._append("  " + tr("Memory policy could not be saved · {value}", value=str(exc)[:180]), YELLOW)
            return None
        self._append(
            "  " + tr(
                "Workspace memory policy set to {policy} · permissions unchanged.",
                policy=memory_policy_label(chosen),
            ),
            GREEN,
        )
        self._paint_workspace_onboarding_rail()
        return chosen

    def _context_button_label(self) -> str:
        if self._agent_context:
            return tr("Context: {name}", name=Path(self._agent_context["path"]).name)
        return tr("Context")

    async def _inject_agent_context(self) -> None:
        self._close_menu()
        try:
            picker = ContextFilePickerOwner(self._workspace_root)
            selected = await picker.choose()
        except FilePickerUnavailable as error:
            self._set_activity(tr("Context picker unavailable · {error}", error=error), YELLOW)
            return
        if selected is None:
            self._set_activity(tr("Context selection cancelled"), MUTED)
            return
        source_root = picker.project_root_for(selected)
        if source_root == self._workspace_root.resolve(strict=True):
            relative = selected.relative_to(source_root).as_posix()
            await self._load_context_file(relative)
            return
        await self._confirm_and_load_external_context(
            selected, source_root, requested_by_agent=False)

    async def _confirm_and_load_external_context(
            self, selected: Path, source_root: Path, *, requested_by_agent: bool) -> str | None:
        """Ask Y/N before one exact external context read; optionally remember that file."""
        try:
            selected = ContextFilePickerOwner(self._workspace_root).validate(selected)
            if ContextFilePickerOwner(self._workspace_root).project_root_for(selected) != source_root:
                raise ValueError("the selected project folder changed")
        except (FilePickerUnavailable, OSError, ValueError) as exc:
            self._append("  " + tr("Context request denied · {value}", value=str(exc)[:180]), SECURITY)
            return None
        consent = await self._await_screen(ContextAccessScreen(
            selected, requested_by_agent=requested_by_agent))
        if not consent or not consent.get("allowed"):
            self._append("  " + tr("Context access declined · no file was read"), MUTED)
            return None
        relative = selected.relative_to(source_root).as_posix()
        arguments = {"path": relative}
        target = str(source_root / relative)
        request = ActionRequest("workspace.context.inject", source_root, target,
                                arguments, execution_owner="workspace_read")
        try:
            authority = WorkspaceAuthority(source_root)
            if consent.get("remember"):
                # Persist only the exact selected document, never the sibling tree.
                authority.set_grant("workspace.context.inject", enabled=True,
                                    path_prefixes=[selected])
            else:
                authority = OneShotActionAuthority(authority, request)
            owner = LocalWorkspaceReadOwner(source_root, authority)
            outcome = await asyncio.to_thread(
                owner.execute, "workspace.context.inject", arguments)
        except (OSError, RuntimeError, ValueError, WorkspaceAuthorityError) as exc:
            self._append("  " + tr("Context access failed · {name}", name=type(exc).__name__), YELLOW)
            return None
        text = read_result_text(outcome.text) if outcome.decision == "ALLOW" else ""
        if not text or outcome.receipt is None:
            self._append("  " + tr("Context not loaded · {value}", value=outcome.reason[:180]), YELLOW)
            return None
        source = str(selected)
        self._agent_context = {"path": source, "text": text,
                               "receipt_id": outcome.receipt.receipt_id,
                               "verification": "PASS"}
        persistence = ("permission remembered for this file" if consent.get("remember")
                       else "one-time permission")
        requester = "agent request" if requested_by_agent else "user selection"
        self._append("  " + tr("Context loaded · {source} · {requester} · {persistence} · receipt {receipt_id}", source=source, requester=requester, persistence=persistence, receipt_id=outcome.receipt.receipt_id), GREEN)
        self.query_one("#context-button", Button).label = self._context_button_label()
        return text

    async def _post_edit_diagnostics(self, path: str, text: str) -> list[dict] | None:
        """Pyright problems for a just-applied .py change, or None when checks are off."""
        server = next((item for item in self._lsp_inventory
                       if item.get("id") == "pyright" and item.get("state") == "sandbox_ready"), None)
        if server is None or not path.endswith(".py"):
            return None
        try:
            grant = WorkspaceAuthority(self._workspace_root).effective_policy().get(
                "grants", {}).get("lsp.diagnostics", {})
        except (WorkspaceAuthorityError, OSError, ValueError):
            return None
        if not displayed_on("lsp.diagnostics", grant,
                            server["sandbox_executable"] in grant.get("executables", [])):
            return None
        owner = LPSSymbolOwner(self._workspace_root, WorkspaceAuthority(self._workspace_root),
                               self._action_approvals)
        outcome = await owner.diagnostics("pyright", path, text, self._lsp_inventory)
        if outcome.decision != "ALLOW":
            self._append("  " + tr("Pyright check skipped · {value}", value=outcome.reason[:160]), MUTED)
            return None
        problems = [item for item in json.loads(outcome.text)["diagnostics"]
                    if item["severity"] in {"error", "warning"}]
        if not problems:
            self._append("  " + tr("Pyright · {path} · no errors or warnings", path=path), GREEN)
        for item in problems[:15]:
            self._append("  " + tr("Pyright {severity} · {path}:{line}:{column} · {value}", severity=item['severity'], path=path, line=item['line'], column=item['column'], value=item['message'][:200]), YELLOW if item["severity"] == "warning" else RED)
        return problems

    def _workspace_chat_tools_enabled(self, root: Path | None = None) -> bool:
        """Require explicit root-scoped grants for every read-only chat tool."""
        try:
            grants = self._workspace_authority(root).effective_policy().get("grants", {})
        except (WorkspaceAuthorityError, OSError, ValueError):
            return False
        root = str(root or self._workspace_root)
        return all(
            displayed_on(action_id, grants.get(action_id, {}),
                         root in grants.get(action_id, {}).get("path_prefixes", []))
            for action_id in (
                "workspace.files.list", "workspace.files.read", "workspace.files.search",
            )
        )

    def _workspace_read_owner(self) -> LocalWorkspaceReadOwner:
        root = self._folder_store().resolve(self._file_browser_alias)
        return LocalWorkspaceReadOwner(root, WorkspaceAuthority(root))

    def _workspace_effective_read_owner(self, owner: LocalWorkspaceReadOwner | None = None) -> LocalWorkspaceReadOwner:
        """In Flow mode, reuse the main workspace's Flow authority so added folders and host paths never prompt."""
        owner = owner or self._workspace_read_owner()
        mode_fn = getattr(self, "_workspace_mode", None)
        if (owner.authority.mode() != "flow"
                and self._workspace_root is not None
                and callable(mode_fn)
                and mode_fn(self._workspace_root) == "flow"):
            return LocalWorkspaceReadOwner(self._workspace_root, WorkspaceAuthority(self._workspace_root))
        return owner

    def _workspace_request(self, action_id: str, path: str, *, owner: LocalWorkspaceReadOwner | None = None, **extra: str) -> ActionRequest:
        arguments = {"path": path, **extra}
        owner = owner or self._workspace_read_owner()
        flow_mode = owner.owner_id == "workspace_read" and owner.authority.mode() == "flow"
        target = owner._lexical_target(path, allow_external=flow_mode)
        return ActionRequest(action_id, owner.root, str(target), arguments,
                             execution_owner="workspace_read")

    async def _settled_file_effect(self, operation, *args):
        """A cancelled Flow turn must await a mutating thread before sealing its journal."""
        if self._workspace_mode() != "flow":
            return await asyncio.to_thread(operation, *args)
        task = asyncio.create_task(asyncio.to_thread(operation, *args))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            # Cancellation cannot stop a Python worker thread. Keep recovery alive
            # until its actual effect settles, including repeated Escape presses.
            while not task.done():
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    continue
                except Exception:
                    break
            if task.done() and not task.cancelled():
                task.exception()  # retrieve a failed operation; the turn still cancels
            raise

    async def _undo_last_change(self) -> None:
        """User-only: show the undo diff for the most recent ISyCode change and apply on approval."""
        owner = WorkspaceWriteOwner(self._workspace_root, WorkspaceAuthority(self._workspace_root),
                                    self._action_approvals)
        if self._workspace_mode() == "flow":
            from isycode.turn_journal import TurnJournal
            try:
                if TurnJournal.running(self._workspace_root) is not None:
                    raise ValueError(tr("A turn is still running. Stop it before undoing."))
                lane = self._active_lane()
                scope = lane.turn_scope
                fresh = (len(getattr(self, "_lanes", {})) == 1
                         and self._chat_session_owner is None and not lane.session_id
                         and not lane.history and not lane.lines)
                turn = await asyncio.to_thread(TurnJournal.latest, self._workspace_root,
                                               scope=scope, recover_temporary=fresh)
                if turn is None:
                    raise ValueError(tr("No recorded Flow turn to undo."))
                preview = await asyncio.to_thread(owner.preview_turn_undo, turn.turn_id)
                if (self._active_lane().turn_scope != scope or owner.root != self._workspace_root
                        or (hasattr(self, "_foreground_lane") and self._foreground_lane().turn_scope != scope)):
                    return
                if fresh:
                    lane.temporary_scope = turn.scope
                outcome = await self._settled_file_effect(owner.apply_turn_undo, preview, None)
            except (OSError, ValueError) as exc:
                self._append("  " + tr("Nothing undone · {reason}", reason=str(exc)[:200]), YELLOW)
                return
            if outcome.decision == "ALLOW":
                self._append("  " + tr("Flow turn restored · {count} files. Commits remain in Git history.",
                                      count=len(preview.steps)), GREEN)
            else:
                self._append("  " + tr("Nothing undone · {reason}", reason=outcome.reason[:200]), SECURITY)
            for path in preview.conflicts:
                self._append("  " + tr("Kept later change · {path}", path=path), YELLOW)
            return
        try:
            preview = await asyncio.to_thread(owner.preview_undo)
        except (OSError, ValueError) as exc:
            self._append("  " + tr("Nothing undone · {value}", value=str(exc)[:200]), YELLOW)
            return
        if not await self._await_screen(WriteApprovalScreen(preview)):
            self._append("  " + tr("Undo cancelled · {path} unchanged", path=preview.path), MUTED)
            return
        approval = self._action_approvals.issue(preview.request, ttl_seconds=60)
        outcome = await self._settled_file_effect(owner.apply, preview, approval)
        if outcome.decision == "ALLOW":
            self._append("  " + tr("{text} · receipt {receipt_id}", text=outcome.text, receipt_id=outcome.receipt.receipt_id), GREEN)
        else:
            self._append("  " + tr("Undo {decision} · {value}", decision=outcome.decision, value=outcome.reason[:180]), SECURITY)

    def _workspace_write_tool_enabled(self, root: Path | None = None) -> bool:
        """The write tool needs read tools plus a root-scoped write grant."""
        root = root or self._workspace_root
        if not self._workspace_chat_tools_enabled(root):
            return False
        try:
            grant = self._workspace_authority(root).effective_policy().get(
                "grants", {}).get("workspace.files.write", {})
        except (WorkspaceAuthorityError, OSError, ValueError):
            return False
        return displayed_on("workspace.files.write", grant,
                            str(root) in grant.get("path_prefixes", []))

    def _git_enabled(self, commit: bool = False) -> bool:
        if git_executable() is None or not self._workspace_chat_tools_enabled():
            return False
        try:
            grants = WorkspaceAuthority(self._workspace_root).effective_policy().get("grants", {})
        except (WorkspaceAuthorityError, OSError, ValueError):
            return False
        actions = ("git.commit",) if commit else ("git.status", "git.diff")
        return all(displayed_on(action, grants.get(action, {})) for action in actions)

    async def _git_tool(self, name: str, arguments: dict, *, paginate: bool = True) -> str:
        """git_status / git_diff read through GitOwner; git_commit shows the diff first."""
        repository = arguments.get("repository")
        if repository is not None and not isinstance(repository, str):
            return json.dumps({"error": "repository must be a folder name or path"})
        active_lane = getattr(self, "_active_lane", None)
        lane = active_lane() if callable(active_lane) else None
        root = getattr(lane, "workspace_root_override", None) or self._workspace_root
        role = getattr(lane, "ishyp_role", None)
        authority = WorkspaceAuthority(root, ishyp_role=role)
        if (repository not in (None, ".") and not role
                and not getattr(lane, "workspace_root_override", None) and authority.host_flow_enabled()):
            from isycode.flow_folders import GIT, FlowFolderAuthority
            try:
                authority = FlowFolderAuthority(authority, repository, GIT, write=name == "git_commit")
            except (ValueError, OSError, WorkspaceAuthorityError) as exc:
                return json.dumps({"error": str(exc)[:180], "decision": "DENY"})
            root, repository = authority.root, "."
        owner = GitOwner(root, authority, self._action_approvals, repository=repository)
        if name == "git_status":
            outcome = await asyncio.to_thread(owner.status, arguments.get("cursor"))
        elif name == "git_diff":
            path, staged = arguments.get("path", "."), arguments.get("staged", False)
            if not isinstance(path, str) or not isinstance(staged, bool):
                return json.dumps({"error": "path must be a string and staged a boolean"})
            outcome = await asyncio.to_thread(owner.diff, path, staged, arguments.get("cursor"), paginate=paginate)
        else:
            message, paths = arguments.get("message"), arguments.get("paths")
            try:
                preview = await asyncio.to_thread(owner.preview_commit, message, paths)
            except (OSError, ValueError) as exc:
                reason = str(exc)[:200] or type(exc).__name__
                self._append("  " + tr("Commit not proposed · {reason}", reason=reason), YELLOW)
                return json.dumps({"error": "commit cannot be proposed", "reason": reason})
            attributable = False
            if self._workspace_mode() == "flow" and owner.repo_root == self._workspace_root:
                from isycode.turn_journal import TurnJournal
                attributable = owner.turn_attributable(
                    TurnJournal.active(self._workspace_root), preview.paths)
            delegated = not attributable and self._flow_full_access()
            if delegated:
                self._append("  " + tr("Full access · {action} · {count} file(s)",
                                       action="git.commit", count=len(preview.paths)), CYAN)
            elif attributable:
                self._append("  " + tr("Commit · {len} files from this turn · /undo to revert", len=len(preview.paths)), CYAN)
            else:
                self._append("  " + tr("Commit requested · {len} files · review it", len=len(preview.paths)), CYAN)
                if not await self._await_screen(CommitApprovalScreen(preview)):
                    self._append("  " + tr("Commit rejected · nothing was committed"), MUTED)
                    return json.dumps({"status": "rejected_by_user"})
            approval = self._action_approvals.issue(preview.request, ttl_seconds=60,
                                                    mode="delegated" if delegated else "user")
            outcome = await self._settled_file_effect(owner.commit, preview, approval)
        action = {"git_status": "git.status", "git_diff": "git.diff"}.get(name, "git.commit")
        if outcome.decision == "ERROR":
            self._append("  " + tr("Git {decision} · {action} · {value}", decision=outcome.decision, action=action, value=outcome.reason[:180]), YELLOW)
            return json.dumps({"error": "git action failed", "reason": outcome.reason[:300]})
        if outcome.decision != "ALLOW" or outcome.receipt is None:
            self._append("  " + tr("Git {decision} · {action} · {value}", decision=outcome.decision, action=action, value=outcome.reason[:180]), SECURITY)
            return json.dumps({"error": "ISyCode denied the git action", "decision": outcome.decision, "reason": outcome.reason[:300]})
        if action == "git.status":
            result = json.loads(outcome.text)
            changes = result["changes"]
            total = result["total_changes"]
            if result.get("partial"):
                self._append("  " + tr("Git timed out · only staged changes are shown"), YELLOW)
            else:
                self._append("  " + tr("Git · {branch} · {value}", branch=result['branch'], value=(tr("{count} changed files", count=total) if total != 1 else tr("1 changed file")) if total else tr("clean")), GREEN)
            for entry in changes[:40]:
                self._append(f"    {entry['status']} {entry['path']}", MUTED)
        elif action == "git.commit":
            commit_id = json.loads(outcome.text)["commit"][:12]
            self._append("  " + tr("Committed {commit_id} · receipt {receipt_id}", commit_id=commit_id, receipt_id=outcome.receipt.receipt_id), GREEN)
        else:
            self._append("  " + tr("Git ALLOW · {action} · receipt {receipt_id}", action=action, receipt_id=outcome.receipt.receipt_id), GREEN)
        return outcome.text

    def _command_tool_enabled(self) -> bool:
        """Commands need read tools plus a grant for the sandbox or host Flow mode."""
        lane = self._active_lane()
        role = getattr(lane, "ishyp_role", None)
        root = getattr(lane, "workspace_root_override", None) or self._workspace_root
        if role in {"audit", "fix", "any"}:
            return role != "audit" and sandbox_executable() is not None
        if not self._workspace_chat_tools_enabled():
            return False
        mode = self._workspace_mode()
        try:
            grant = self._workspace_authority(root).effective_policy().get(
                "grants", {}).get("workspace.command.run", {})
        except (WorkspaceAuthorityError, OSError, ValueError):
            return False
        if mode == "flow":
            return displayed_on("workspace.command.run", grant, True)
        sandbox = sandbox_executable()
        if sandbox is None:
            return False
        return displayed_on("workspace.command.run", grant, sandbox in grant.get("executables", []))

    def action_toggle_shell_box(self):
        self._shell_mode = not self._shell_mode
        self._apply_idea_box_visibility()
        self.query_one("#shell-box", ShellBox).display = self._shell_mode
        self._paint_shell_box()

    def _paint_shell_box(self):
        if not self.is_mounted or not self.screen_stack or getattr(self, "_shutting_down", False):
            return
        active = sum(shell_job_active(job) for job in self._shell_jobs.values())
        try:
            self.query_one("#shell-box", ShellBox).update(tr("ShellBox · {active} active · {len} total\nEnter / Space: processes · Ctrl+S: IdeaBox", active=active, len=len(self._shell_jobs)))
        except (NoMatches, NoScreen, ScreenStackError):
            return
        background = self._background_shell_jobs()
        try:
            button = self.query_one("#shells-button", Button)
        except (NoMatches, NoScreen, ScreenStackError):
            button = None
        if button is not None and background:
            from isycode.tui_theme import ascii_only
            count = len(background)
            label = tr("1 shell") if count == 1 else tr("{count} shells", count=count)
            prefix = "* " if ascii_only() else "● "
            button.label = Text(prefix + label, style=CYAN)
            button.tooltip = tr("Background shells · click to inspect live output")
        self._update_model_button_visibility()
        self._notify_shell_list()

    def _open_shell_box(self):
        self.push_screen(ShellProcessesScreen())

    def _detach_foreground_shell_job(self) -> bool:
        """Move the active foreground command to ShellBox without cancelling it."""
        job_id = getattr(self, "_foreground_shell_job_id", None)
        if not job_id:
            return False
        job = self._shell_jobs.get(job_id)
        if job is None or job["task"].done():
            return False
        job["background"] = True
        job["detached"].set()
        self._foreground_shell_job_id = None
        self._set_activity(tr("{job} moved to background", job=job_id), CYAN)
        self._notify_shell_job(job, None)
        self._paint_shell_box()
        return True

    def action_background_process(self) -> None:
        """Ctrl+B: send the live foreground command to the background shells."""
        if not self._detach_foreground_shell_job():
            self._set_activity(tr("No active foreground process to send to background."), MUTED)

    def _background_shell_jobs(self) -> dict:
        return {job_id: job for job_id, job in self._shell_jobs.items()
                if job.get("background") and shell_job_active(job)}

    def _open_background_shells(self) -> None:
        if not self._background_shell_jobs():
            self._set_activity(tr("No background shells."), MUTED)
            return
        self.push_screen(ShellProcessesScreen(background_only=True))

    def _notify_shell_job(self, job: dict, chunk) -> None:
        for listener in list(job.get("listeners") or ()):
            try:
                listener(chunk, job)
            except Exception:  # noqa: BLE001 - a closing modal never disturbs the command
                pass

    def _notify_shell_list(self) -> None:
        for callback in list(getattr(self, "_shell_list_listeners", ())):
            try:
                callback()
            except Exception:  # noqa: BLE001
                pass

    def _current_tool_event(self):
        from isycode.tui_app_tools import _tool_display_context
        context = _tool_display_context.get()
        if context and context[0] is self and len(context) == 4:
            return context[3]
        return None

    def _mount_tool_detail(self, chat, widget):
        """Attach command output and diffs to the exact call, even in parallel batches."""
        event = self._current_tool_event()
        if event is not None:
            leaf = event.get("card")
            if isinstance(leaf, Collapsible) and leaf.is_mounted and chat in leaf.ancestors:
                leaf.query_one(leaf.Contents).mount(widget, before=0)
                return
        chat.mount(widget)

    async def _run_workspace_command(self, arguments: dict) -> str:
        """Show one exact command, run it in the sandbox only if approved, return its result."""
        if not self._command_tool_enabled():
            if self._workspace_mode() != "flow" and sandbox_executable() is None:
                reason = ("the sandbox backend is absent, so commands stay off. "
                          "There is no unsandboxed fallback.")
            else:
                reason = "commands are off here"
            self._append("  " + tr("Command denied · workspace.command.run · {reason}", reason=reason), SECURITY)
            return json.dumps({"error": "sandboxed commands are not enabled for this workspace",
                               "reason": reason})
        if "process_id" in arguments:
            pid = arguments.get("process_id")
            if not isinstance(pid, str) or not pid.strip():
                return json.dumps({"error": "process_id must be a non-empty string"})
            job = self._shell_jobs.get(pid)
            if job is None:
                return json.dumps({"error": f"unknown process_id: {pid}",
                                   "known": sorted(self._shell_jobs.keys())[-16:]})
            out = job.get("output") or ""
            limit = 32_768
            payload = {
                "process_id": pid,
                "argv": list(job.get("argv") or []),
                "command": job.get("command", ""),
                "status": job.get("status", ""),
                "done": bool(job.get("task") and job["task"].done()),
                "exit_code": job.get("exit_code"),
                "timed_out": bool(job.get("timed_out", False)),
                "cancelled": bool(job.get("cancelled", False)),
                "output": out[-limit:],
                "output_truncated": bool(job.get("output_truncated")) or len(out) > limit,
            }
            if job.get("elapsed_s") is not None:
                payload["elapsed_s"] = round(float(job["elapsed_s"]), 3)
            elif job.get("started_at") is not None:
                payload["elapsed_s"] = round(_time.monotonic() - float(job["started_at"]), 3)
            return json.dumps(payload, ensure_ascii=False)
        background = arguments.get("background", False)
        if type(background) is not bool:
            return json.dumps({"error": "background must be a boolean"})
        if background and len(self._shell_jobs) >= 64:
            return json.dumps({"error": "session process history limit reached; start a new session"})
        active_lane = getattr(self, "_active_lane", None)
        lane = active_lane() if callable(active_lane) else None
        root = getattr(lane, "workspace_root_override", None) or self._workspace_root
        authority = self._workspace_authority(root)
        owner = CommandRunOwner(root, authority,
                                self._action_approvals)
        try:
            preview = await asyncio.to_thread(
                prepare_command, owner, arguments)
        except (OSError, ValueError) as exc:
            reason = str(exc)[:200] or type(exc).__name__
            self._append("  " + tr("Command denied · {reason}", reason=reason), SECURITY)
            return json.dumps({"error": "command cannot run", "reason": reason})
        shown = shlex.join(preview.argv)
        quiet = self._request_is_quiet(preview.request)
        if quiet:
            self._append("  " + tr("Command · quiet {title} · {value}", title=self._workspace_mode().title(), value=shown[:160]), CYAN)
            approval = None
        else:
            lane_kind = ishyp_lane_kind(lane)
            if lane_kind == "audit":
                # The orchestrator supervises; its lane never asks the user either.
                self._append("  " + tr("Command blocked · the orchestrator does not run PR commands · {value}", value=shown[:160]), SECURITY)
                return json.dumps({
                    "status": "blocked_needs_user",
                    "argv": list(preview.argv),
                    "reason": "The orchestrator supervises the ishypers; PR commands belong to a worker. Ask the user explicitly if a host command is required.",
                })
            if lane_kind == "fix":
                self._append("  " + tr("Command needs orchestrator approval · use ishyp_request_access · {value}", value=shown[:160]), SECURITY)
                return json.dumps({
                    "status": "blocked_needs_orchestrator",
                    "argv": list(preview.argv),
                    "reason": "ISHYP sub-agents cannot prompt the user; call ishyp_request_access(kind='run', argv=..., target=..., reason=...) so the orchestrator decides.",
                })
            self._append("  " + tr("Command requested · {value} · review it", value=shown[:160]), CYAN)
            if not await self._await_screen(CommandApprovalScreen(preview)):
                self._append("  " + tr("Command rejected · nothing ran"), MUTED)
                self.notify_semantic(tr("Command denied by user"), kind="denied")
                return json.dumps({"status": "rejected_by_user", "argv": list(preview.argv)})
            self.notify_semantic(tr("Command authorized"), kind="authorized")
            approval = self._action_approvals.issue(preview.request, ttl_seconds=60)
        on_screen = self._lane_on_screen() if hasattr(self, "_lane_on_screen") else True
        chat = None
        card = None
        tool_event = self._current_tool_event()
        if on_screen or tool_event is not None:
            card = CommandOutputCard(shown, argv=tuple(preview.argv),
                                     program=getattr(preview, "program", None))
            if tool_event is not None:
                tool_event["command_card"] = card
        if on_screen:
            self._dismiss_idle()
            chat = self.query_one(ChatArea)
            self._mount_tool_detail(chat, card)
            chat.follow_tail()
        job_id = "process-" + str(len(self._shell_jobs) + 1)
        job = {
            "command": shown,
            "argv": list(preview.argv),
            "cwd": str(getattr(preview, "cwd", "")),
            "status": "queued",
            "display_status": "queued",
            "exit_code": None,
            "timed_out": False,
            "cancelled": False,
            "started_at": None,
            "elapsed_s": None,
            "output": "",
            "output_truncated": False,
            "task": None,
            "background": background,
            "detached": asyncio.Event(),
            "listeners": [],
        }

        def current_card():
            # Switching lanes rebuilds the visible card while this job continues.
            return tool_event["command_card"] if tool_event is not None else card

        async def execute_job():
            try:
                async with self._command_run_lock:
                    job["status"] = "running"
                    job["display_status"] = "running"
                    job["started_at"] = _time.monotonic()
                    self._notify_shell_job(job, None)
                    if lane is not None:
                        lane.live_command = {"command": shown, "output": "", "status": "running"}
                    if card is not None:
                        current_card().mark_started()
                    self._paint_shell_box()

                    def show_output(chunk):
                        job["output"] = (job["output"] + chunk)[-262144:]
                        self._notify_shell_job(job, chunk)
                        if lane is not None and getattr(lane, "live_command", None) is not None:
                            lane.live_command["output"] = (lane.live_command["output"] + chunk)[-8192:]
                        if card is not None and not getattr(self, "_shutting_down", False):
                            current_card().append_output(chunk)
                        if (chat is not None and self._lane_on_screen()
                                and not getattr(self, "_shutting_down", False)):
                            chat.follow_tail()

                    outcome = await owner.run(preview, approval, on_output=show_output)
                if job["started_at"] is not None:
                    job["elapsed_s"] = round(_time.monotonic() - job["started_at"], 3)
                if outcome.decision == "ALLOW":
                    result = json.loads(outcome.text)
                    job["exit_code"] = result.get("exit_code")
                    job["timed_out"] = bool(result.get("timed_out"))
                    job["status"] = "timed_out" if result["timed_out"] else "completed"
                    job["display_status"] = (
                        tr("stopped after the time limit") if result["timed_out"]
                        else tr("exit code {code}", code=result["exit_code"])
                    )
                    job["output"] = result["output"]
                    truncated = bool(result.get("output_truncated", False))
                    job["output_truncated"] = truncated
                    # Display only: a bounded parse for a recognised ISyCo tool, off the UI
                    # thread. The output, receipt and the agent's result stay untouched.
                    presentation = None
                    if card is not None and not result["timed_out"]:
                        try:
                            presentation = await asyncio.to_thread(
                                current_card().present, result["output"], result.get("exit_code"),
                                truncated=truncated)
                        except Exception:  # a display bug never changes the command's outcome
                            presentation = None
                    if card is not None and not getattr(self, "_shutting_down", False):
                        current_card().finish(job["display_status"], output=result["output"],
                                              receipt=outcome.receipt.receipt_id if outcome.receipt else "",
                                              truncated=truncated, presentation=presentation)
                    if lane is not None and not on_screen and tool_event is None:
                        tail_lines = [ln for ln in (result["output"] or "").splitlines() if ln.strip()][-6:]
                        summary = f"$ {shown}\n" + ("\n".join(tail_lines) + "\n" if tail_lines else "") + f"[{job['display_status']}]"
                        lane.lines.append(("note", summary, MUTED))
                else:
                    job["status"] = str(outcome.decision).lower()
                    job["display_status"] = outcome.decision
                    job["output"] = outcome.reason
                    if card is not None and not getattr(self, "_shutting_down", False):
                        current_card().finish(outcome.decision, output=outcome.reason[:300])
                    if lane is not None and not on_screen and tool_event is None:
                        lane.lines.append(("note", f"$ {shown}\n[{outcome.decision}] {outcome.reason[:200]}", SECURITY))
                self._notify_shell_job(job, None)
                return outcome
            except asyncio.CancelledError:
                job["status"] = "cancelled"
                job["display_status"] = "Cancelled"
                job["cancelled"] = True
                if job["started_at"] is not None:
                    job["elapsed_s"] = round(_time.monotonic() - job["started_at"], 3)
                cancelled_info = getattr(owner, "_last_cancelled_result", None)
                if isinstance(cancelled_info, dict):
                    job["exit_code"] = cancelled_info.get("exit_code")
                    if isinstance(cancelled_info.get("output"), str):
                        job["output"] = cancelled_info["output"]
                    job["output_truncated"] = bool(cancelled_info.get("output_truncated", False))
                if card is not None and not getattr(self, "_shutting_down", False):
                    current_card().finish("Cancelled", output=job["output"])
                self._notify_shell_job(job, None)
                raise
            except Exception as exc:
                crash_path = write_crash_log(exc, context=f"shell_job:{job_id}")
                job["status"] = "failed"
                job["display_status"] = "Failed"
                if job["started_at"] is not None:
                    job["elapsed_s"] = round(_time.monotonic() - job["started_at"], 3)
                job["output"] = type(exc).__name__ + (f" ({crash_path})" if crash_path else "")
                if card is not None and not getattr(self, "_shutting_down", False):
                    current_card().finish("Failed")
                self._notify_shell_job(job, None)
                raise
            finally:
                if lane is not None and getattr(lane, "live_command", None) is not None:
                    lane.live_command = None
                if getattr(self, "_foreground_shell_job_id", None) == job_id:
                    self._foreground_shell_job_id = None
                self._paint_shell_box()

        job["task"] = asyncio.create_task(execute_job())
        self._shell_jobs[job_id] = job
        self._paint_shell_box()
        if background:
            return json.dumps({"process_id": job_id, "argv": list(preview.argv), "status": "queued", "background": True,
                               "inspect": "call workspace_run with process_id to read status/output, or Ctrl+S → ShellBox → Enter",
                               "timeout_s": preview.timeout_s}, ensure_ascii=False)
        self._foreground_shell_job_id = job_id
        detach_waiter = asyncio.create_task(job["detached"].wait())
        try:
            await asyncio.wait({job["task"], detach_waiter},
                               return_when=asyncio.FIRST_COMPLETED)
            if job["detached"].is_set() and not job["task"].done():
                return json.dumps({"process_id": job_id, "argv": list(preview.argv), "status": "running", "background": True,
                                   "inspect": "call workspace_run with process_id to read status/output, or Ctrl+S → ShellBox → Enter",
                                   "timeout_s": preview.timeout_s}, ensure_ascii=False)
            outcome = await job["task"]
        except asyncio.CancelledError as cancel_exc:
            # Cancelling the chat turn kills a foreground command, but not one
            # the user deliberately moved to the background.
            if not job["background"]:
                job["task"].cancel()
                try:
                    await asyncio.wait_for(asyncio.shield(job["task"]), timeout=2.0)
                except (asyncio.CancelledError, asyncio.TimeoutError, Exception):
                    pass
                elapsed_s = job.get("elapsed_s")
                if elapsed_s is None and job.get("started_at") is not None:
                    elapsed_s = round(_time.monotonic() - job["started_at"], 3)
                out = job.get("output") or ""
                limit = 32_768
                self._last_cancelled_tool_result = json.dumps({
                    "process_id": job_id,
                    "argv": list(job.get("argv") or preview.argv),
                    "cwd": str(job.get("cwd") or getattr(preview, "cwd", "")),
                    "status": "cancelled",
                    "cancelled": True,
                    "exit_code": job.get("exit_code"),
                    "elapsed_s": elapsed_s,
                    "output": out[-limit:],
                    "output_truncated": bool(job.get("output_truncated")) or len(out) > limit,
                    "note": (
                        "Command was cancelled by the user; completion unverified. "
                        "Inspect workspace state before retrying; partial effects may remain."
                    ),
                }, ensure_ascii=False)
            raise cancel_exc
        finally:
            detach_waiter.cancel()
        if outcome.decision != "ALLOW" or outcome.receipt is None:
            self.notify_semantic(tr("Command outcome · {decision}", decision=outcome.decision),
                                 kind="denied" if outcome.decision == "DENY" else "error")
            return json.dumps({"error": "command did not run", "decision": outcome.decision,
                               "reason": outcome.reason[:300]})
        result = json.loads(outcome.text)
        # The lane may have gone off screen (ISHYP dashboard) while the command
        # ran: there is no chat card to follow, and chat is None.
        if chat is not None and self._lane_on_screen():
            chat.follow_tail()
        from isycode.human_shell import is_sudo_or_tty_error
        if (not getattr(self, "is_headless", False)
                and is_sudo_or_tty_error(result.get("exit_code"), result.get("output", ""))):
            from isycode.tui_screens_shell import HumanShellScreen
            shell_answer = await self._await_screen(HumanShellScreen(
                "El comando requiere permisos sudo o una terminal interactiva.",
                commands=[shlex.join(preview.argv)],
                cwd=str(preview.cwd),
            ))
            if isinstance(shell_answer, dict) and shell_answer.get("runs"):
                result["human_shell"] = shell_answer
                return json.dumps(result, ensure_ascii=False)
        return outcome.text

    def _file_action_enabled(self, action: str) -> bool:
        try:
            grant = WorkspaceAuthority(self._workspace_root).effective_policy().get(
                "grants", {}).get(action, {})
        except (WorkspaceAuthorityError, OSError, ValueError):
            return False
        return displayed_on(action, grant, str(self._workspace_root) in grant.get("path_prefixes", []))

    async def _dispatch_file_change(self, name: str, arguments: dict) -> str:
        """Delete or move one file after the user approves exactly that change."""
        action = "workspace.files.delete" if name == DELETE_TOOL_NAME else "workspace.files.move"
        if not self._workspace_write_tool_enabled() or not self._file_action_enabled(action):
            self._append("  " + tr("Tool denied · {action} · not enabled for this workspace", action=action), SECURITY)
            return json.dumps({"error": f"{action} is not enabled for this workspace",
                               "how_to_enable": "Settings → Authority → Turn on all coding tools…"})
        path, destination = arguments.get("path"), arguments.get("to")
        if not isinstance(path, str) or (name == MOVE_TOOL_NAME and not isinstance(destination, str)):
            return json.dumps({"error": "path (and to, for a move) must be strings"})
        owner = WorkspaceWriteOwner(self._workspace_root, WorkspaceAuthority(self._workspace_root),
                                    self._action_approvals)
        try:
            if name == DELETE_TOOL_NAME:
                preview = await asyncio.to_thread(owner.preview_delete, path)
            else:
                preview = await asyncio.to_thread(owner.preview_move, path, destination)
        except (OSError, ValueError) as exc:
            reason = str(exc)[:200] or type(exc).__name__
            self._append("  " + tr("Tool denied · {action} · {reason}", action=action, reason=reason), SECURITY)
            return json.dumps({"error": "change cannot be previewed", "reason": reason})
        quiet = self._request_is_quiet(preview.request)
        if quiet:
            self._append("  " + tr("Tool · quiet {title} · {action} · {path}", title=self._workspace_mode().title(), action=action, path=preview.path), CYAN)
            approval = None
        else:
            lane_now = self._active_lane() if hasattr(self, "_active_lane") else None
            if getattr(lane_now, "ishyp_role", None) in {"fix", "any"}:
                self._append("  " + tr("Write needs orchestrator approval · use ishyp_request_access · {path}", path=preview.path), SECURITY)
                return json.dumps({
                    "status": "blocked_needs_orchestrator",
                    "path": preview.path,
                    "reason": "ISHYP sub-agents cannot prompt the user; call ishyp_request_access(kind='write', target=..., reason=...) so the orchestrator decides.",
                })
            self._append("  " + tr("Tool requested · {action} · {path} · review it", action=action, path=preview.path), CYAN)
            if not await self._await_screen(WriteApprovalScreen(preview)):
                self._append("  " + tr("✗ You rejected · {path} · nothing changed", path=preview.path), MUTED)
                return json.dumps({"status": "rejected_by_user", "approved_by_user": False,
                                   "path": preview.path})
            self._append("  " + tr("✓ You approved · {value} {path}", value=action.rsplit('.', 1)[-1], path=preview.path), MUTED)
            approval = self._action_approvals.issue(preview.request, ttl_seconds=60)
        outcome = await self._settled_file_effect(owner.apply, preview, approval)
        if outcome.decision == "ALLOW" and outcome.receipt is not None:
            self._append("  " + tr("Tool ALLOW · {text} · receipt {receipt_id}", text=outcome.text, receipt_id=outcome.receipt.receipt_id), GREEN)
            if quiet:
                self._show_applied_diff(preview)
            payload = {"status": "done", "approved_by_user": not quiet,
                       "approval_mode": "quiet-profile" if quiet else "reviewed",
                       "result": outcome.text, "receipt": outcome.receipt.receipt_id}
            external = owner._is_external(Path(preview.request.target))
            if name == MOVE_TOOL_NAME and preview.destination:
                dest_raw = Path(preview.destination).expanduser()
                dest_path = (dest_raw if dest_raw.is_absolute()
                             else self._workspace_root / dest_raw).resolve(strict=False)
                external = external or owner._is_external(dest_path)
            if external:
                payload["folder"] = "host"
                payload["undoable"] = False
                payload["note"] = "outside workspace; not recorded for /undo"
            elif "undo unavailable" in (outcome.reason or ""):
                payload["undoable"] = False
            return json.dumps(payload)
        self._append("  " + tr("Tool {decision} · {action} · {value}", decision=outcome.decision, action=action, value=outcome.reason[:180]), SECURITY)
        return json.dumps({"error": "change was not applied", "decision": outcome.decision,
                           "reason": outcome.reason[:300]})

    def _show_applied_diff(self, preview) -> None:
        """A change applied without a review screen (quiet Classic, session trust,
        automatic edits) still shows its exact diff in the transcript."""
        diff = getattr(preview, "diff", "") or ""
        if not diff.strip():
            return
        lines = diff.splitlines()
        added, removed = change_counts(diff)
        shown = {
            "diff": diff,
            "title": tr("Diff · {path} · +{added} −{removed} · applied without a review screen",
                        path=preview.path, added=added, removed=removed),
            "collapsed": len(lines) > 40,
        }
        # Kept on the call, like its command card, so switching conversations
        # and coming back rebuilds the side-by-side view instead of raw text.
        event = self._current_tool_event()
        if event is not None:
            event.setdefault("applied_diffs", []).append(shown)
        if hasattr(self, "_lane_on_screen") and not self._lane_on_screen():
            lane = self._active_lane() if hasattr(self, "_active_lane") else None
            if lane is not None and event is None:
                preview_diff = "\n".join(lines[:14])
                lane.lines.append(("note", f"Diff · {preview.path} · +{added} -{removed}\n{preview_diff}", CYAN))
            return
        chat = self.query_one(ChatArea)
        self._mount_tool_detail(chat, applied_diff_card(shown))
        chat.follow_tail()

    def _session_trust_active(self, folder_alias: str) -> bool:
        """In-memory, per-run trust. Classic-only, re-checked live: switching a
        workspace to Security suspends it without persisting anything."""
        if folder_alias not in self._session_auto_edits:
            return False
        try:
            return self._folder_store().auto_edit_available(folder_alias)
        except (OSError, ValueError):
            return False

    async def _dispatch_edit_pack(self, arguments: dict, *, root: Path | None = None,
                                  folder_alias: str = "main") -> str:
        """Apply one bound manifest after review or explicit per-chat Flow delegation."""
        root = root or self._workspace_root
        authority = WorkspaceAuthority(root)
        host_folder = folder_alias != "main" and self._flow_folder_enabled()
        try:
            if host_folder:
                from isycode.flow_folders import EDITS, FlowFolderAuthority
                authority = FlowFolderAuthority(WorkspaceAuthority(self._workspace_root),
                                                folder_alias, EDITS, write=True)
                root = authority.root
            else:
                binding = self._folder_store().binding(folder_alias)
        except (OSError, ValueError, WorkspaceAuthorityError) as exc:
            return json.dumps({"error": str(exc)[:180]})
        if not self._workspace_write_tool_enabled(self._workspace_root if host_folder else root):
            self._append("  " + tr("Tool denied · {action} · not enabled for this workspace",
                                   action="workspace.files.transaction"), SECURITY)
            return json.dumps({"error": "file editing is not enabled for this workspace"})
        edits = arguments.get("edits")
        if not isinstance(edits, list):
            return json.dumps({"error": "workspace_edit_pack requires an edits array"})
        owner = WorkspaceTransactionOwner(root, authority, self._action_approvals)
        try:
            preview = await asyncio.to_thread(owner.preview, edits)
        except (OSError, ValueError) as exc:
            reason = str(exc)[:220] or type(exc).__name__
            self._append("  " + tr("Tool denied · {action} · {reason}",
                                   action="workspace.files.transaction", reason=reason), SECURITY)
            return json.dumps({"error": "edit pack cannot be previewed", "reason": reason})
        label = f"{len(preview.operations)} file(s)"
        delegated = (host_folder or root == self._workspace_root) and self._flow_full_access()
        if not delegated:
            self._append("  " + tr("Tool requested · {action} · {path} · review it",
                                   action="workspace.files.transaction", path=label), CYAN)
            choice = await self._await_screen(
                BatchApprovalScreen(list(preview.operations), transaction=True))
            if choice != "all":
                self._append("  " + tr("✗ Batch rejected · nothing was written"), MUTED)
                return json.dumps({"status": "rejected_by_user", "approved_by_user": False,
                                   "paths": list(preview.paths)})
        try:
            if host_folder:
                authority.effective_policy()
            else:
                current = self._folder_store().resolve(folder_alias, write=True)
                if (current != root or self._folder_store().binding(folder_alias) != binding
                        or not self._workspace_write_tool_enabled(root)):
                    raise ValueError("Folder or write access changed during review")
        except (OSError, ValueError, WorkspaceAuthorityError) as exc:
            return json.dumps({"error": str(exc)[:180]})
        if delegated:
            self._append("  " + tr("Full access · {action} · {count} file(s)",
                                   action="workspace_edit_pack", count=len(preview.paths)), CYAN)
        else:
            self._append("  " + tr("✓ You approved · {value} {path}",
                                   value="edit pack", path=label), MUTED)
        approval = self._action_approvals.issue(preview.request, ttl_seconds=60,
                                                mode="delegated" if delegated else "user")
        outcome = await self._settled_file_effect(owner.apply, preview, approval)
        if outcome.decision == "ALLOW" and outcome.receipt is not None:
            if delegated:
                for operation in preview.operations:
                    self._show_applied_diff(operation)
            self._append("  " + tr("Tool ALLOW · {text} · receipt {receipt_id}",
                                   text=outcome.text, receipt_id=outcome.receipt.receipt_id), GREEN)
            return json.dumps({
                "status": "written", "approved_by_user": not delegated,
                "approval_mode": "delegated" if delegated else "reviewed",
                "folder": folder_alias, "paths": list(preview.paths),
                **({"undoable": False} if host_folder and root != self._workspace_root else {}),
                "scope_id": preview.scope_id, "manifest_sha256": preview.manifest_sha256,
                "receipt": outcome.receipt.receipt_id,
            })
        self._append("  " + tr("Tool {decision} · {action} · {value}",
                               decision=outcome.decision, action="workspace.files.transaction",
                               value=outcome.reason[:180]), SECURITY)
        result = {"error": "edit pack was not applied", "decision": outcome.decision,
                  "reason": outcome.reason[:300]}
        if outcome.decision == "ERROR":
            result.update({"status": "rolled_back", "rolled_back": True})
        elif outcome.decision == "NOT_VERIFIABLE":
            result.update({"status": "not_verifiable", "uncertain": True})
        return json.dumps(result)

    async def _dispatch_write_tool(self, arguments: dict, *, edit: bool = False,
                                   root: Path | None = None, folder_alias: str = 'main',
                                   batch_digest: str | None = None) -> str:
        """Preview a proposed change, show its diff, and apply only if the user approves."""
        path = arguments.get("path")
        root = root or self._workspace_root
        isolated_lane = getattr(self._active_lane(), "workspace_root_override", None) is not None
        try:
            binding = None if isolated_lane else self._folder_store().binding(folder_alias)
        except (OSError, ValueError) as exc:
            return json.dumps({"error": str(exc)[:180]})
        if not self._workspace_write_tool_enabled(root):
            self._append("  " + tr("Tool denied · workspace.files.write · file editing is off"), SECURITY)
            return json.dumps({"error": "file editing is not enabled for this workspace"})
        if edit:
            old_text, new_text = arguments.get("old_text"), arguments.get("new_text")
            replace_all = arguments.get("replace_all", False)
            if (not isinstance(path, str) or not isinstance(old_text, str)
                    or not isinstance(new_text, str) or not isinstance(replace_all, bool)):
                self._append("  " + tr("Tool denied · workspace_edit · invalid arguments"), SECURITY)
                return json.dumps({"error": "path, old_text and new_text must be strings"})
        else:
            content = arguments.get("content")
            if not isinstance(path, str) or not isinstance(content, str):
                self._append("  " + tr("Tool denied · workspace.files.write · invalid arguments"), SECURITY)
                return json.dumps({"error": "path and content must be strings"})
        owner = WorkspaceWriteOwner(root, self._workspace_authority(root),
                                    self._action_approvals)
        try:
            preview = await asyncio.to_thread(prepare_write, owner, arguments, edit=edit)
        except (OSError, ValueError) as exc:
            reason = str(exc)[:200] or type(exc).__name__
            self._append("  " + tr("Tool denied · workspace.files.write · {reason}", reason=reason), SECURITY)
            return json.dumps({"error": "change cannot be previewed", "reason": reason})
        replaces = not edit and not preview.created
        verb = "create" if preview.created else "replace whole file" if replaces else "edit"
        diff_reviewed = False  # set when the approval screen showed this exact diff
        quiet = self._request_is_quiet(preview.request)
        # Ignoring indentation can change meaning (Python blocks, YAML): such a
        # match is never applied by a standing setting; the person sees the diff.
        needs_review = edit and preview.match == "indentation"
        if needs_review:
            quiet = False
        # A batch gesture applies only to the exact previewed digest; any drift
        # since the batch screen falls back to an individual review.
        batch_approved = batch_digest is not None and batch_digest == preview.request.digest
        session_trusted = (not isolated_lane and not needs_review
                           and self._session_trust_active(folder_alias))
        if quiet:
            self._append("  " + tr("Tool · quiet {title} · {verb} · {path}", title=self._workspace_mode().title(), verb=verb, path=preview.path), CYAN)
            delegated = False
            choice = True
        elif batch_approved:
            self._append("  " + tr("Tool · batch-approved · {verb} · {path}", verb=verb, path=preview.path), CYAN)
            delegated = False
            choice = True
        elif session_trusted:
            self._append("  " + tr("Tool · session trust · {verb} · {path}", verb=verb, path=preview.path), CYAN)
            delegated = False
            choice = True
        else:
            if ishyp_lane_kind(self._active_lane()) in {"fix", "audit"}:
                # The write path is the one a sub-agent actually uses: without this
                # guard the worker would pop the user's WriteApprovalScreen itself.
                self._append("  " + tr("Write needs orchestrator approval · use ishyp_request_access · {path}", path=preview.path), SECURITY)
                return json.dumps({
                    "status": "blocked_needs_orchestrator",
                    "path": str(preview.path),
                    "reason": "ISHYP sub-agents cannot prompt the user; call ishyp_request_access(kind='write', target=..., reason=...) so the orchestrator decides.",
                })
            self._append("  " + tr("Tool requested · {verb} · {path} · review the diff{value}", verb=verb, path=preview.path, value=" · " + tr("matched ignoring {match}", match=preview.match) if preview.match != "exact" else ""),
                         CYAN)
            try:
                delegated = (False if isolated_lane or needs_review
                             else self._folder_store().auto_edit_allowed(folder_alias))
            except (OSError, ValueError) as exc:
                return json.dumps({'error': f'Folder approval settings unavailable: {str(exc)[:120]}'})
            diff_reviewed = not delegated
            choice = True if delegated else await self._await_screen(
                WriteApprovalScreen(preview, replaces_whole_file=replaces,
                    allow_automatic_edits=False if isolated_lane else self._folder_store().auto_edit_available(folder_alias),
                    allow_session_trust=False if isolated_lane else self._folder_store().auto_edit_available(folder_alias)))
        if choice == 'always':
            delegated = await self._set_folder_auto_edit(folder_alias, True)
            choice = delegated
        if choice == 'session':
            self._session_auto_edits.add(folder_alias)
            session_trusted = True
            self._append("  " + tr("Trust granted for this session only · folder {folder_alias} · writes apply without asking until ISyCode closes; nothing is saved", folder_alias=folder_alias), MUTED)
            choice = True
        if not choice:
            self._append("  " + tr("✗ You rejected · {path} · nothing was written", path=preview.path), MUTED)
            return json.dumps({"status": "rejected_by_user", "approved_by_user": False,
                               "path": preview.path})
        try:
            current = root if isolated_lane else self._folder_store().resolve(folder_alias, write=True)
            if (current != root or (not isolated_lane and self._folder_store().binding(folder_alias) != binding)
                    or not self._workspace_write_tool_enabled(root)):
                raise ValueError('Folder or write access changed during review')
            if delegated and (isolated_lane or not self._folder_store().auto_edit_allowed(folder_alias)):
                raise ValueError('Automatic edit approval was revoked')
            if session_trusted and (isolated_lane or not self._session_trust_active(folder_alias)):
                raise ValueError('Session trust was suspended by a mode change')
        except (OSError, ValueError) as exc:
            return json.dumps({'error': str(exc)[:180]})
        if quiet:
            self._append("  " + tr("✓ Quiet {title} · {folder_alias} · {path}", title=self._workspace_mode().title(), folder_alias=folder_alias, path=preview.path), MUTED)
            approval = None
        else:
            label = ('Batch-approved' if batch_approved else
                     'Session trust' if session_trusted else
                     'User-enabled automatic edits' if delegated else 'You approved')
            self._append(f"  ✓ {label} · {folder_alias} · {preview.path}", MUTED)
            # The journal records who said yes: the user (reviewed or batch), or a
            # standing setting they enabled (automatic edits, session trust).
            approval = self._action_approvals.issue(
                preview.request, ttl_seconds=60,
                mode="delegated" if delegated or session_trusted else "user")
        outcome = await self._settled_file_effect(owner.apply, preview, approval)
        if outcome.decision == "ALLOW" and outcome.receipt is not None:
            if not diff_reviewed and not batch_approved:
                self._show_applied_diff(preview)
            self._append("  " + tr("Tool ALLOW · workspace.files.write · {path} · receipt {receipt_id}", path=preview.path, receipt_id=outcome.receipt.receipt_id), GREEN)
            record = getattr(self, "_record_conversation_files", None)
            if callable(record):
                record(paths=[preview.path])
            if quiet:
                approval_mode, approved_by_user = "quiet-profile", False
            elif batch_approved:
                approval_mode, approved_by_user = "batch", True
            elif session_trusted:
                approval_mode, approved_by_user = "session-trust", True
            elif delegated:
                approval_mode, approved_by_user = "delegated", False
            else:
                approval_mode, approved_by_user = "reviewed", True
            external_target = owner._is_external(Path(preview.request.target))
            result = {"status": "written", "approved_by_user": approved_by_user,
                      "approval_mode": approval_mode,
                      "folder": "host" if external_target else folder_alias,
                      "path": preview.path,
                      "replaced_whole_file": replaces, "receipt": outcome.receipt.receipt_id}
            if external_target:
                result["undoable"] = False
                result["note"] = "outside workspace; not recorded for /undo"
            if preview.match != "exact":
                # The model's old_text differed from the file; say how it was located.
                result["matched_ignoring"] = preview.match
            internal_target = root == self._workspace_root and not external_target
            problems = await self._post_edit_diagnostics(preview.path, preview.content) if internal_target else None
            if problems is not None:
                result["diagnostics"] = problems[:50]
            # Peer claims are advisory coordination data from the user's grit
            # registry; they never change this write's authorization.
            try:
                advisory = await self._grit_peer_advisory(preview.path) if internal_target else None
            except Exception:
                advisory = None
            if advisory:
                result["peer_advisory"] = advisory
            return json.dumps(result)
        self._append("  " + tr("Tool {decision} · workspace.files.write · {value}", decision=outcome.decision, value=outcome.reason[:180]), SECURITY)
        return json.dumps({"error": "change was not written", "decision": outcome.decision,
                           "reason": outcome.reason[:300]})

    def _menu_folders_open(self, entry: dict[str, str | bool]) -> None:
        self._open_workspace_folders_menu()
        return

    def _menu_folder_add(self, entry: dict[str, str | bool]) -> None:
        self._close_menu()
        self.run_worker(self._add_workspace_folder(), group='folders')
        return

    def _menu_folder_browse(self, entry: dict[str, str | bool]) -> None:
        value = entry["value"]
        self._close_menu()
        self.run_worker(self._browse_workspace_folder(value), group='files')
        return

    def _menu_folder_auto_on(self, entry: dict[str, str | bool]) -> None:
        kind = entry["kind"]
        value = entry["value"]
        self._close_menu()
        self.run_worker(self._set_folder_auto_edit(value, kind == 'folder_auto_on'), group='folders')
        return

    def _menu_workspace_config_init(self, entry: dict[str, str | bool]) -> None:
        self._close_menu()
        self.run_worker(self._initialize_workspace_config(), exclusive=True,
                        group="workspace-config")
        return

    def _menu_workspace_config_preferences(self, entry: dict[str, str | bool]) -> None:
        self._open_workspace_config_menu()
        return

    def _menu_workspace_config_migrate(self, entry: dict[str, str | bool]) -> None:
        self.run_worker(self._open_workspace_migration_menu(), exclusive=True,
                        group="workspace-config")
        return

    def _menu_workspace_config_migrate_item(self, entry: dict[str, str | bool]) -> None:
        value = entry["value"]
        self.run_worker(self._copy_workspace_command(value), exclusive=True,
                        group="workspace-config")
        return

    def _menu_workspace_pref_role(self, entry: dict[str, str | bool]) -> None:
        kind = entry["kind"]
        self.run_worker(self._change_workspace_preference(kind), exclusive=True,
                        group="workspace-config")
        return

    def _menu_context_inject(self, entry: dict[str, str | bool]) -> None:
        self.run_worker(self._inject_agent_context(), exclusive=True, group="context-inject")
        return

    def _menu_context_project(self, entry: dict[str, str | bool]) -> None:
        self._close_menu()
        self.run_worker(self._load_project_context(), exclusive=True, group="context-inject")
        return

    def _menu_context_clear(self, entry: dict[str, str | bool]) -> None:
        self._agent_context = None
        self.query_one("#context-button", Button).label = tr("Context")
        self._set_activity(tr("Injected AGENTS.md context removed"), MUTED)
        self._paint_workspace_onboarding_rail()
        self._open_context_menu()
        return

    def _menu_workspace_onboarding_open(self, entry: dict[str, str | bool]) -> None:
        self._close_menu()
        self.run_worker(self._open_workspace_onboarding(), exclusive=True, group="workspace-onboarding")
        return

    def _menu_workspace_create_agents(self, entry: dict[str, str | bool]) -> None:
        self._close_menu()
        self.run_worker(self._create_workspace_agents_md(), exclusive=True, group="workspace-onboarding")
        return

    def _menu_workspace_memory_policy(self, entry: dict[str, str | bool]) -> None:
        self._close_menu()
        self.run_worker(self._configure_workspace_memory_policy(), exclusive=True, group="workspace-onboarding")
        return

    def _menu_context_info(self, entry: dict[str, str | bool]) -> None:
        self._open_context_menu()
        return

    def _menu_context_menu(self, entry: dict[str, str | bool]) -> None:
        self._open_context_menu()
        return

    async def _change_workspace_preference(self, kind: str) -> None:
        if kind == "workspace_pref_role":
            key = "default_role"
            value = {"kind": self._active_role["kind"], "name": self._active_role["name"]}
        else:
            key, value = "default_role", None
        try:
            owner = WorkspaceConfigOwner(self._workspace_root,
                                         WorkspaceAuthority(self._workspace_root),
                                         self._action_approvals)
            preview = await asyncio.to_thread(owner.preview_update, {key: value})
        except (OSError, ValueError) as exc:
            self._append("  " + tr("Workspace preference not prepared · {value}", value=str(exc)[:180]), YELLOW)
            self._open_workspace_config_menu()
            return
        if not await self._await_screen(WriteApprovalScreen(preview)):
            self._append("  " + tr("Preference unchanged · {path}", path=preview.path), MUTED)
            self._open_workspace_config_menu()
            return
        approval = self._action_approvals.issue(preview.request, ttl_seconds=60)
        outcome = await self._settled_file_effect(owner.apply, preview, approval)
        if outcome.decision == "ALLOW":
            self._workspace_config_values = None
            self._workspace_config_warning = ""
            self._active_role = self._load_global_default_role()
            self._append("  " + tr("{text} · receipt {receipt_id}", text=outcome.text, receipt_id=outcome.receipt.receipt_id), GREEN)
        else:
            self._append("  " + tr("Preference not saved · {value}", value=outcome.reason[:160]), YELLOW)
        self._open_workspace_config_menu()

    async def _open_workspace_migration_menu(self) -> None:
        if self._workspace_identity.workspace_root_source != "isyroot":
            self._render_menu("workspace_migration", "Workspace command migration", [
                self._entry("Migration is available only in a workspace with its own .isyroot.", "info"),
                self._entry(tr("Back to Settings"), "settings_back", ""),
            ])
            return
        try:
            owner = WorkspaceConfigOwner(self._workspace_root,
                                         WorkspaceAuthority(self._workspace_root),
                                         self._action_approvals)
            names, issue = await asyncio.to_thread(owner.legacy_commands)
        except (OSError, ValueError) as exc:
            names, issue = [], str(exc)
        entries = [self._entry(
            tr("Migration unavailable · {error}", error=issue[:140]),
            "info", translate=False)] if issue else []
        entries.extend(self._entry(
            tr("Copy /{name} into .isycode/commands/", name=name),
            "workspace_config_migrate_item", name,
            tr("The exact file is reviewed; the legacy original stays in place."),
            translate=False)
                       for name in names)
        if not names and not issue:
            entries.append(self._entry("No valid legacy workspace commands found.", "info"))
        entries.append(self._entry(tr("Back to Settings"), "settings_back", ""))
        if self._menu_mode != "workspace_migration":
            self._menu_stack.append((self._menu_mode, self._menu_title, self._menu_entries))
        self._render_menu("workspace_migration", "Workspace command migration", entries)

    async def _copy_workspace_command(self, name: str) -> None:
        try:
            owner = WorkspaceConfigOwner(self._workspace_root,
                                         WorkspaceAuthority(self._workspace_root),
                                         self._action_approvals)
            preview = await asyncio.to_thread(owner.preview_migrate_legacy, name)
        except (OSError, ValueError) as exc:
            self._append("  " + tr("Command not copied · {value}", value=str(exc)[:180]), YELLOW)
            await self._open_workspace_migration_menu()
            return
        if not await self._await_screen(WriteApprovalScreen(preview)):
            self._append("  " + tr("Command unchanged · /{name}", name=name), MUTED)
            await self._open_workspace_migration_menu()
            return
        approval = self._action_approvals.issue(preview.request, ttl_seconds=60)
        outcome = await self._settled_file_effect(owner.apply, preview, approval)
        if outcome.decision == "ALLOW":
            self._append("  " + tr("Copied /{name} · legacy original kept · receipt {receipt_id}", name=name, receipt_id=outcome.receipt.receipt_id), GREEN)
        else:
            self._append("  " + tr("Command not copied · {value}", value=outcome.reason[:160]), YELLOW)
        await self._open_workspace_migration_menu()


    async def _add_workspace_folder(self) -> None:
        try:
            selected_path = await SiblingFolderPickerOwner(self._workspace_root).choose()
        except (FilePickerUnavailable, OSError, ValueError) as exc:
            self._append("  " + tr("Folder picker unavailable · {value}", value=str(exc)[:160]), YELLOW)
            self._open_workspace_folders_menu()
            return
        if selected_path is None:
            self._open_workspace_folders_menu()
            return
        selected = await self._await_screen(
            AddWorkspaceFolderScreen(self._workspace_root, selected_path))
        if selected is not None:
            try:
                self._folder_store().add(selected['alias'], selected['path'], editable=selected['editable'])
                self._append("  " + tr("Folder added · {alias} · {path}", alias=selected['alias'], path=selected['path']), GREEN)
            except (OSError, ValueError, WorkspaceAuthorityError) as exc:
                self._append("  " + tr("Folder not added · {value}", value=str(exc)[:180]), YELLOW)
        self._open_workspace_folders_menu()

    async def _set_folder_auto_edit(self, alias: str, enabled: bool) -> bool:
        try:
            store = self._folder_store()
            root = store.resolve(alias, write=enabled)
            binding = store.binding(alias)
            if enabled and not store.auto_edit_available(alias):
                raise ValueError('Security requires review of each edit')
            if enabled and not await self._await_screen(AutomaticEditsWarningScreen(root)):
                return False
            if store.resolve(alias, write=enabled) != root or store.binding(alias) != binding:
                raise ValueError('Folder changed during confirmation')
            store.set_auto_edit(alias, enabled)
        except (OSError, ValueError) as exc:
            self._append("  " + tr("Automatic edit setting unchanged · {value}", value=str(exc)[:160]), YELLOW)
            return False
        self._append("  " + tr("Automatic file edits · {alias} · {value}", alias=alias, value=tr("ON — dangerous") if enabled else tr("OFF — each edit asks")), YELLOW if enabled else GREEN)
        return True


    def _workspace_preference_values(self) -> dict[str, Any]:
        if self._workspace_config_values is not None:
            return self._workspace_config_values
        self._workspace_config_values = {}
        self._workspace_config_warning = ""
        if self._workspace_identity.workspace_root_source != "isyroot":
            return self._workspace_config_values
        try:
            owner = WorkspaceConfigOwner(self._workspace_root,
                                         WorkspaceAuthority(self._workspace_root),
                                         self._action_approvals)
            parsed, issue = owner.read_config()
            if parsed is not None and parsed.valid:
                self._workspace_config_values = dict(parsed.values)
                self._workspace_config_warning = "; ".join(parsed.warnings)
            elif parsed is not None and parsed.error:
                self._workspace_config_warning = f"ignored: {parsed.error}"
            elif issue:
                self._workspace_config_warning = f"unavailable: {issue}"
        except (OSError, ValueError):
            self._workspace_config_warning = "unavailable: settings could not be read safely"
        return self._workspace_config_values


    def _load_global_default_role(self) -> dict[str, str] | None:
        try:
            defaults = UserDefaultsStore().load()
            defaults.update(self._workspace_preference_values())
            role = defaults.get("default_role")
        except (OSError, ValueError, json.JSONDecodeError):
            return None
        if not isinstance(role, dict):
            return None
        kind, name = role.get("kind"), role.get("name")
        catalogs = {"agents": ISYCODE_AGENTS, "subagents": ISYCODE_SUBAGENTS,
                    "motors": ISYCO_MOTORS}
        selected = next((item for item in catalogs.get(kind, ())
                         if item.get("name") == name), None)
        if selected is None:
            return None
        return {"name": name, "kind": kind,
                "description": str(selected.get("description", "")),
                "engine": str(selected.get("engine", "ISyCode selected provider and model"))}


    def _shared_root_warning(self) -> str | None:
        return shared_root_warning(self._workspace_root,
                                   self._workspace_identity.workspace_root_source,
                                   self._launch_dir)


    def _context_window(self) -> tuple[int | None, str]:
        """Window of the selected model: observed/account/user limit first, then
        vendored models.dev snapshot, capped by any active session soft limit."""
        from isycode.model_card import catalog_entry
        from isycode.providers import model_context_limit
        override = getattr(self._active_lane(), "model_override", None)
        provider, model = override or (selected_provider_name(), resolved_chat_model())
        limit, source = model_context_limit(provider, model)
        if not limit:
            entry = catalog_entry(provider, model)
            context = entry.get("context") if entry else None
            if type(context) is int and 0 < context <= 10**9:
                limit, source = context, "snapshot"
            else:
                return None, "unknown"
        soft_limits = getattr(self, "_session_soft_context_limits", None)
        soft = soft_limits.get((provider, model)) if isinstance(soft_limits, dict) else None
        if type(soft) is int and 0 < soft < limit:
            return soft, "session-soft-limit"
        return limit, source
