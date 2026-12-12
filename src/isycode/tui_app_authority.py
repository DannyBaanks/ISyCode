"""Authority menu and workspace grant methods for the ISyCode TUI.

Moved verbatim from tui.py. TUIApp inherits AuthorityMixin.
"""
from __future__ import annotations

import json
import os
import time as _time
from typing import Any, TYPE_CHECKING

if TYPE_CHECKING:
    from isycode.tui import TUIApp
from urllib.parse import urlparse

from isycode.action_audit import ActionAuditJournal
from isycode.action_runtime import GatewayMCPInvocationOwner, ProductActionGate
from isycode.actions import ACTION_BY_ID
from isycode.authority_view import (
    MOBILE_HOST_ADDRESS,
    displayed_on,
    mobile_host_enabled,
    mobile_host_saved,
    other_saved_grants,
)
from isycode.clipboard_owner import CLIPBOARD_TARGET
from isycode.command_runner import sandbox_executable
from isycode.gateway_client import GatewayClient
from isycode.git_owner import git_executable, git_repository_available
from isycode.providers import PRESETS, selected_provider_name
from isycode.security import ActionRequest
from isycode.tui_screens_approval import ConfirmScreen
from isycode.tui_screens_grants import (
    GrantLSPProcessScreen,
    GrantMCPInvocationScreen,
    GrantProviderNetworkScreen,
    GrantWorkspaceReadScreen,
    WorkspaceModeSwitchScreen,
)
from isycode.tui_theme import GREEN, MUTED, RED, YELLOW
from isycode.localization import tr
from isycode.workspace_authority import WorkspaceAuthority, WorkspaceAuthorityError


FILE_CHANGE_GRANTS = ("workspace.files.write", "workspace.files.restore",
                      "workspace.files.delete", "workspace.files.move")


class AuthorityMixin:
    """Authority menu, quiet Classic trust, and saved grants."""

    def _flow_access_scope(self, lane):
        """Bind delegation to this chat's main root and the live Flow policy."""
        if (lane.ishyp_role or lane.workspace_root_override is not None
                or self._lanes.get(lane.key) is not lane):
            return None
        try:
            authority = WorkspaceAuthority(self._workspace_root)
            before = authority.policy_path.stat()
            if not authority.host_flow_enabled():
                return None
            after = authority.policy_path.stat()
            if (before.st_ino, before.st_dev, before.st_mtime_ns) != (
                    after.st_ino, after.st_dev, after.st_mtime_ns):
                return None
            return (authority.root, after.st_dev, after.st_ino, after.st_mtime_ns)
        except (OSError, ValueError, WorkspaceAuthorityError):
            return None

    def _flow_full_access(self, lane=None) -> bool:
        lane = lane or self._active_lane()
        if getattr(lane, "full_access_scope", None) is None:
            return False
        if lane.full_access_scope != self._flow_access_scope(lane):
            lane.full_access_scope = None
            return False
        return True

    async def _flow_permissions(self, arg: str) -> None:
        lane = self._active_lane()
        if arg in {"on", "yolo"}:
            arg = "full"
        if arg not in {"", "status", "full", "off"}:
            self._append("  " + tr("Usage: /permissions [on|full|yolo|off|status]"), YELLOW)
            return
        if lane is not self._foreground_lane():
            return
        scope = self._flow_access_scope(lane)
        if scope is None:
            lane.full_access_scope = None
            self._append("  " + tr("Full access is available only in a regular Flow chat."), YELLOW)
            self._paint_workspace_chrome()
            return
        enabled = self._flow_full_access(lane)
        if arg == "off" or (not arg and enabled):
            lane.full_access_scope = None
        elif arg != "status" and not enabled:
            accepted = await self._await_screen(ConfirmScreen(
                tr("Enable full access in this Flow chat?"),
                tr("Allow reading, changing and deleting memory and graphs, sending memory and file packs to the model, batch edits and local commits including prior changes. Flow shell has user and network access. Disable with /permissions off."),
                tr("Enable full access"), owner="ISyCode · Flow", scope=str(self._workspace_root),
                duration=tr("this chat until exit or a policy change"),
                not_granted=tr("push, publishing and permission changes")))
            if (accepted is True and lane is self._foreground_lane()
                    and scope == self._flow_access_scope(lane)):
                lane.full_access_scope = scope
        enabled = self._flow_full_access(lane)
        self._append("  " + (tr("Full access is on for this chat · /permissions off") if enabled
                             else tr("Full access is off for this chat.")), YELLOW if enabled else MUTED)
        self._paint_workspace_chrome()
        self.query_one("#prompt-input").focus()

    def _turn_workspace_root(self):
        lane = self._active_lane()
        return getattr(lane, "workspace_root_override", None) or self._workspace_root

    def _workspace_mode(self, root=None) -> str:
        try:
            return WorkspaceAuthority(root or self._turn_workspace_root()).mode() or "security"
        except (WorkspaceAuthorityError, OSError, ValueError):
            return "security"

    def _request_is_quiet(self, request) -> bool:
        """Trusted Classic, Flow, or an isolated ISHYP fix worker (when the window is in Flow) skips per-action modals."""
        lane = self._active_lane()
        role = getattr(lane, "ishyp_role", None)
        if role in {"fix", "any"}:
            ishyp_flow = bool(getattr(lane, "ishyp_flow", False))
            if not ishyp_flow and (self._workspace_root is None or self._workspace_mode(self._workspace_root) != "flow"):
                return False
            try:
                from isycode.workspace_trust import quiet_request
                return bool(quiet_request(
                    WorkspaceAuthority(request.workspace_root, ishyp_role=role, ishyp_quiet=True, ishyp_flow=ishyp_flow),
                    request,
                ))
            except Exception:
                return False
        if self._workspace_mode() not in {"classic", "flow"}:
            return False
        try:
            from isycode.workspace_trust import quiet_request
            return bool(quiet_request(WorkspaceAuthority(request.workspace_root), request))
        except Exception:
            return False

    async def _offer_quiet_trust(self, authority, *, again: bool = False) -> None:
        """Human confirmation only. A decline is remembered; Security never reaches here."""
        from isycode.workspace_setup import broad_workspace_reason
        from isycode.workspace_trust import (
            ACCEPT_PHRASE, WorkspaceTrust, onboarding_brief,
        )

        try:
            trust = WorkspaceTrust()
            if authority.mode() != "classic":
                return
            if broad_workspace_reason(authority.root):
                self._append("  " + tr("This folder is too broad for the quiet Classic profile. Each edit and command still asks."), YELLOW)
                return
            if trust.trusted(authority):
                return
            if not again and not trust.needs_onboarding(authority):
                return
            brief = onboarding_brief(
                root=authority.root, mode="Classic", provider=selected_provider_name(),
                sends_workspace_context=True)
            confirmed = await self._await_screen(ConfirmScreen(
                "Trust this folder?", brief, "Trust this folder",
                owner="workspace trust",
                scope=str(authority.root),
                duration="persistent workspace trust",
                not_granted="commits, secrets, authority changes"))
            if confirmed:
                trust.accept(authority, ACCEPT_PHRASE)
                self._append("  " + tr("Quiet Classic is on for ordinary edits and sandboxed tests. Commits, secrets and authority changes still ask."), GREEN)
            else:
                trust.decline(authority)
                self._append("  " + tr("Quiet Classic stays off. Each edit and command still asks."), MUTED)
        except (OSError, ValueError, WorkspaceAuthorityError):
            self._append("  " + tr("Trust was not saved. Each edit and command still asks."), YELLOW)

    _MODE_NAMES = {"classic": "Classic", "security": "Security", "flow": "Flow"}

    _MODE_WARNINGS = {
        "classic": ("Reading/searching, edit proposals, chat, sessions and Git review work without "
                    "granting each capability. Sandbox commands are ready when supported. "
                    "The next screen can trust this folder for ordinary edits and isolated tests. "
                    "Until then, edits, delete/move, commands and commits still ask. "
                    "Commits, secrets and authority changes keep asking. "
                    "Integrations still need explicit permission; free shell and sensitive files "
                    "stay unavailable."),
        "security": ("Everything starts off; you allow each capability in Settings → Authority. "
                     "Permissions you granted explicitly stay as they are."),
        "flow": ("Flow gives broad host access: reads, edits, moves, deletes, host shell commands with network, "
                 "and configured local MCPs run without asking. Direct file tools still block sensitive files like .env, "
                 "but host shell commands run with your normal user access (not a sandbox). "
                 "/undo restores verified workspace preimages captured by ISyCode, not arbitrary external or oversized effects. "
                 "Commits of human-edited files, push, and authority changes still ask. "
                 "Use Classic for workspace-bounded sandboxing or Security for explicit per-action grants."),
    }

    async def _change_workspace_mode(self, mode: str, reopen_menu: bool = True) -> None:
        if mode not in self._MODE_NAMES:
            return
        name = self._MODE_NAMES[mode]
        if not await self._await_screen(ConfirmScreen(
                tr("Switch this workspace to {mode}?", mode=name),
                tr(self._MODE_WARNINGS[mode]), tr("Use {mode}", mode=name))):
            if reopen_menu:
                self._open_workflow_menu()
            return
        if not await self._switch_engine_mode(mode):
            return
        if mode == "classic":
            await self._offer_quiet_trust(WorkspaceAuthority(self._workspace_root), again=True)
        self._update_workspace_identity_ui()
        if reopen_menu:
            self._open_workflow_menu()

    async def _switch_mode_from_chip(self) -> None:
        """The bottom-bar mode chip: pick a mode, then the same confirmed switch."""
        current = self._workspace_mode()
        chosen = await self._await_screen(WorkspaceModeSwitchScreen(self._workspace_root, current))
        if chosen and chosen != current:
            await self._change_workspace_mode(chosen, reopen_menu=False)
        self.query_one("#prompt-input").focus()

    async def _switch_engine_mode(self, mode: str) -> bool:
        """Reconfigure the engine for a new mode without losing the conversation (ADR 0010).

        Stops an active turn, invalidates pending approvals and session
        permissions, closes a running Flow turn, writes the mode, and lets the
        next action re-read the fresh policy through a new authority.
        """
        name = self._MODE_NAMES[mode]
        if await self._stop_active_turn_for_switch(name) is False:
            self._append("  " + tr("Staying in {get} mode.", get=self._MODE_NAMES.get(self._workspace_mode(), '')), MUTED)
            return False
        # Approvals issued under the old mode must never be consumable under the new one.
        cleared = self._action_approvals.clear()
        for lane in self._lanes.values():
            lane.full_access_scope = None
        self._session_auto_edits.clear()
        # Flow turn records belong to the mode that produced them; close the open one.
        try:
            from isycode.turn_journal import TurnJournal
            active = TurnJournal.running(self._workspace_root)
            if active is not None:
                active.finish()
        except Exception:
            pass
        try:
            authority = WorkspaceAuthority(self._workspace_root)
            authority.set_mode(mode)
        except (WorkspaceAuthorityError, OSError, ValueError) as exc:
            self._append("  " + tr("Mode could not be changed ({name}); nothing was switched.", name=type(exc).__name__), RED)
            return False
        note = "  " + tr("Workspace now uses {mode} mode.", mode=name)
        if cleared:
            note += " " + (tr("{count} pending approvals invalidated.", count=cleared) if cleared != 1
                           else tr("1 pending approval invalidated."))
        self._append(note, GREEN)
        return True

    async def _stop_active_turn_for_switch(self, name: str) -> bool:
        """Cancel a running turn before a mode switch. False means the user kept the mode."""
        task = getattr(self, "_chat_turn_task", None)
        loop = getattr(self, "_loop_task", None)
        running = (task is not None and not task.done()) or (loop is not None and not loop.done())
        if not running:
            return True
        if not await self._await_screen(ConfirmScreen(
                tr("A turn is running. Switch to {mode} anyway?", mode=name),
                tr("The current turn is cancelled before the engine restarts. Completed effects "
                   "stay in the action journal and can be undone; nothing new is started."),
                tr("Cancel the turn and switch"))):
            return False
        import asyncio
        for candidate in (task, loop):
            if candidate is not None and not candidate.done():
                candidate.cancel()
                try:
                    await candidate
                except (asyncio.CancelledError, Exception):
                    pass
        return True

    def _open_workflow_menu(self) -> None:
        current = self._workspace_mode()
        entries = [self._entry(
            tr("{mode} · current", mode=self._MODE_NAMES[mode]) if mode == current else self._MODE_NAMES[mode],
            "workspace_mode", mode, tr(self._MODE_WARNINGS[mode]))
            for mode in ("classic", "flow", "security")]
        if self._menu_mode != "workflow":
            self._menu_stack.append((self._menu_mode, self._menu_title, self._menu_entries))
        self._render_menu("workflow", tr("Workflow"), entries)

    def _open_authority_menu(self) -> None:
        entries: list[dict] = [self._entry(
            "Choose what ISyCode can do in this workspace. Everything else stays off.", "info"),
            self._entry(
                "Some actions ask again before they run, even when turned on. "
                "Press ? on any option to see what it does.", "info")]
        try:
            authority = WorkspaceAuthority(self._workspace_root)
            policy = authority.effective_policy()
            grants = policy.get("grants", {})
            mode = self._MODE_NAMES.get(authority.mode(), "Security")
            entries.append(self._entry(tr("Workflow · {mode}", mode=mode), "workflow_open", "",
                                       tr("Choose Classic, Flow or Security for this workspace.")))
            entries.append(self._entry(
                "Turn on all coding tools…", "coding_toolkit", "",
                "One step for read, search, edit, move, delete, undo, sandboxed commands, git and "
                "Python checks (whatever this computer supports). Each change, command and commit "
                "still asks you first, and IsySentinel still checks every action."))
            bridge_ids = ("bridge.connect", "bridge.peek", "bridge.send",
                          "bridge.wake", "bridge.lease.claim", "bridge.lease.release")
            bridge_enabled = all(displayed_on(action, grants.get(action, {}))
                                 for action in bridge_ids)
            entries.append(self._capability_entry(
                "Coordinate with other agents · Bridge", "bridge_coordination", bridge_enabled,
                "Registers this window as a peer so it can read its own messages, send a message to "
                "another registered agent and wake an idle one. Every message shows the exact "
                "recipient and text and asks you first. A Bridge lease marks who is working on "
                "what; it never grants access to files, commands or the network."))
            readonly_ids = {"workspace.files.list", "workspace.files.read", "workspace.files.search",
                            "workspace.context.inject"}
            read_enabled = all(displayed_on(
                action, grants.get(action, {}),
                str(self._workspace_root) in grants.get(action, {}).get("path_prefixes", []))
                for action in readonly_ids)
            entries.append(self._capability_entry(
                "Read and search workspace files", "workspace_read", read_enabled,
                "Lets ISyCode list, read, and find files here. It cannot change or delete them."))
            if self._chat_session_owner is not None:
                entries.append(self._capability_entry(
                    "Save conversations in this workspace", "sessions",
                    all(displayed_on(action, grants.get(action, {}))
                        for action in ("session.create", "session.resume")),
                    "Keeps this workspace's chats in your private ISyCode state folder, outside the "
                    "project, so you can resume them. Common secrets are redacted before saving."))
                if self._active_chat_session_id:
                    entries.append(self._capability_entry(
                        "Delete current conversation · asks every time", "session_delete",
                        displayed_on("session.delete", grants.get("session.delete", {}),
                                     self._active_chat_session_id in grants.get("session.delete", {}).get("targets", [])),
                        "Lets you delete the saved conversation that is open right now. The "
                        "permission covers only that conversation, and each deletion still asks you."))
                else:
                    entries.append(self._entry(
                        "Delete a conversation · open a saved one first", "info", "",
                        "Deleting works one conversation at a time. Open a saved conversation from "
                        "Sessions, then come back here to allow deleting that one."))
            else:
                entries.append(self._entry(
                    "Save conversations · recurring workspaces only", "info", "",
                    "Temporary runs never keep chat history."))
            write_grant = grants.get("workspace.files.write", {})
            entries.append(self._capability_entry(
                "Edit workspace files · folder approval settings apply", "workspace_write",
                displayed_on("workspace.files.write", write_grant,
                             str(self._workspace_root) in write_grant.get("path_prefixes", [])),
                "The assistant can propose creating, changing, moving and deleting files here. You see "
                "the diff unless this folder is trusted for quiet Classic, or automatic edits are on. "
                "A trusted folder still stays inside the effect budget. /undo reverts the last change. Sensitive "
                "files stay off-limits."))
            if git_executable() and git_repository_available(self._workspace_root):
                entries.append(self._capability_entry(
                    "See git status and diffs", "git_read",
                    all(displayed_on(action, grants.get(action, {}))
                        for action in ("git.status", "git.diff")),
                    "Lets the assistant see the branch, changed files and diffs. Sensitive files "
                    "stay hidden, and repositories that configure their own programs are refused."))
                entries.append(self._capability_entry(
                    "Create git commits · asks before every commit", "git_commit",
                    displayed_on("git.commit", grants.get("git.commit", {})),
                    "The assistant can propose a commit. You review the exact files, message and "
                    "diff. Hooks never run and nothing is pushed."))
            clipboard_grant = grants.get("clipboard.copy", {})
            entries.append(self._capability_entry(
                "Copy selected text to the clipboard", "clipboard",
                displayed_on("clipboard.copy", clipboard_grant,
                             CLIPBOARD_TARGET in clipboard_grant.get("targets", [])),
                "Ctrl+C or Copy selection copies only the marked text. Copy whole box and Copy path "
                "are separate explicit choices. The assistant cannot copy. The journal records the "
                "size, never the text. API keys are never copied."))
            command_sandbox = sandbox_executable()
            if command_sandbox:
                command_grant = grants.get("workspace.command.run", {})
                entries.append(self._capability_entry(
                    "Run commands in a sandbox", "workspace_command",
                    displayed_on("workspace.command.run", command_grant,
                                 command_sandbox in command_grant.get("executables", [])),
                    "The assistant can propose programs like tests or a build. Each exact command "
                    "asks unless this folder is trusted for quiet Classic. It runs without network, "
                    "with sensitive files hidden, and can only change files inside this workspace. "
                    "There is no unsandboxed fallback."))
            else:
                entries.append(self._entry(
                    "Run commands · sandbox not available on this computer", "info", "",
                    "Needs bubblewrap, libseccomp and python3 on Linux. Commands stay off. "
                    "There is no unsandboxed fallback."))
            selected_name = selected_provider_name()
            selected_preset = PRESETS.get(selected_name, {})
            selected_url_text = (os.environ.get("ISYCODE_BASE_URL")
                                 or os.environ.get("ISYMOTRON_BASE_URL")
                                 or selected_preset.get("base_url", ""))
            selected_url = urlparse(selected_url_text)
            provider_host = (selected_url.hostname or "").casefold().rstrip(".")
            try:
                if selected_url.port:
                    provider_host += f":{selected_url.port}"
            except ValueError:
                provider_host = "invalid endpoint"
            network_grant = grants.get("provider.request", {})
            provider_network_enabled = displayed_on(
                "provider.request", network_grant,
                provider_host in network_grant.get("network_hosts", []))
            if provider_host and provider_host != "invalid endpoint":
                entries.append(self._capability_entry(
                    "Connect to the selected AI model", "provider", provider_network_enabled,
                    "Sends your messages to the model you chose. A saved API key is kept separately."))
            else:
                entries.append(self._entry("Model connection · not ready yet", "info", "",
                                           "Choose a model provider in Settings first."))
            gateway_url = os.environ.get("GATEWAY_URL", "http://127.0.0.1:8787")
            self._append_network_grant_entry(
                entries, grants, "gateway.files.read", "Check ISyCo Gateway", gateway_url,
                "Checks whether your local ISyCo Gateway is available." )
            self._append_network_grant_entry(
                entries, grants, "mcp.discover", "Find Gateway tools", gateway_url,
                "Shows which extra tools the Gateway offers. Finding a tool does not run it.")
            self._append_network_grant_entry(
                entries, grants, "gateway.semantic.read", "Search and understand code with Gateway",
                gateway_url,
                "Sends a search you review first. Each search asks for approval before it runs.")
            try:
                invoke_target = GatewayMCPInvocationOwner.target_for(gateway_url)
                mcp_grant = grants.get("mcp.invoke", {})
                invoke_enabled = displayed_on("mcp.invoke", mcp_grant,
                                              invoke_target in mcp_grant.get("targets", []))
                entries.append(self._capability_entry(
                    "Run a Gateway tool", "gateway_invoke", invoke_enabled,
                    "You will review the tool and its details, then approve each run separately."))
            except ValueError:
                entries.append(self._entry("Gateway tools · not ready yet", "info", "",
                                           "Finish setting up the local Gateway connection first."))
            lsp_server = next((item for item in self._lsp_inventory
                               if item.get("id") == "pyright"), None)
            if lsp_server and lsp_server.get("state") == "sandbox_ready":
                lsp_grant = grants.get("lsp.start", {})
                lsp_sandbox = lsp_server["sandbox_executable"]
                lsp_enabled = displayed_on("lsp.start", lsp_grant,
                                           lsp_sandbox in lsp_grant.get("executables", []))
                entries.append(self._capability_entry(
                    "Local code help", "lsp", lsp_enabled,
                    "Uses the protected language helper to find code symbols on this computer."))
                diagnostics_grant = grants.get("lsp.diagnostics", {})
                entries.append(self._capability_entry(
                    "Check Python files after edits", "lsp_diagnostics",
                    displayed_on("lsp.diagnostics", diagnostics_grant,
                                 lsp_sandbox in diagnostics_grant.get("executables", [])),
                    "After you apply a change to a .py file, the protected Pyright helper reports "
                    "errors and warnings to you and to the assistant. It cannot change files."))
            elif lsp_server:
                entries.append(self._entry(
                    "Local code help · not ready yet", "info", "",
                    "ISyCode will show this as an option when its protected helper is ready."))
            if not (lsp_server and lsp_server.get("state") == "sandbox_ready"):
                other_lsp = next((item for item in self._lsp_inventory if item.get("state") == "sandbox_ready"), None)
                if other_lsp:
                    sandbox = other_lsp["sandbox_executable"]
                    grant = grants.get("lsp.start", {})
                    entries.append(self._capability_entry("Local code help", "lsp",
                        displayed_on("lsp.start", grant, sandbox in grant.get("executables", [])),
                        "Read-only local symbols; each request is reviewed before its protected process starts."))
            web_hosts = grants.get("web.fetch", {}).get("network_hosts", [])
            for host in web_hosts:
                self._append_network_grant_entry(entries, grants, "web.fetch", "Read public web pages", "https://" + host, "Read-only HTTPS; no credentials, private hosts or redirects. Each new host asks first.")
            if not web_hosts:
                entries.append(self._entry("Web pages · asks for each new host", "info", "", "The webfetch tool requests a separate bounded host grant before reading a public HTTPS page."))
            external_catalog_url = os.environ.get("OPENISY_API_URL", "").strip()
            if external_catalog_url:
                self._append_network_grant_entry(
                    entries, grants, "catalog.external.read", "Browse optional integrations",
                    external_catalog_url,
                    "Reads optional integrations and sends the absolute workspace folder path "
                    "to scope results. It does not read files or enable tools.")
            else:
                entries.append(self._entry(
                    "Optional integrations · not set up", "info", "",
                    "You can connect these later from Settings."))
            mobile_on = mobile_host_enabled(grants)
            partial = not mobile_on and mobile_host_saved(grants)
            entries.append(self._capability_entry(
                ("Mobile Host on this computer · partial saved grant" if partial
                 else "Mobile Host on this computer"),
                "mobile_host", mobile_on,
                tr("Lets ISyCode start the loopback Mobile Host at {address} and accept "
                   "one-use PIN pairing. Paired devices can read the runtime list and send heartbeats; "
                   "they cannot read files, run tools, or open sessions. Starting still asks first.",
                   address=MOBILE_HOST_ADDRESS)))
            saved = other_saved_grants(grants)
            if saved:
                entries.append(self._entry("— Other saved permissions —", "info", "",
                                           "Every other permission saved for this workspace."))
            for row in saved:
                if row.state == "on":
                    state = tr("ON · asks before each use") if row.approval_required else tr("ON")
                else:
                    state = tr("blocked · no Secure owner · saved grant ignored")
                entries.append(self._entry(
                    tr("{label} · {state}", label=" · ".join(tr(part) for part in row.label.split(" · ")),
                       state=state),
                    "authority_saved_grant", row.action_id,
                    tr("Scope: {scope}. Select to remove this saved permission.", scope=row.scope),
                    translate=False))
        except (WorkspaceAuthorityError, OSError, ValueError):
            entries.append(self._entry(
                "Protection settings are unavailable · everything stays off", "info"))
        entries.append(self._entry(
            "Protection is always on", "info", "",
            "ISyCode checks every action before it runs. Turning an option on never gives access beyond this workspace, "
            "and sensitive actions still ask you first."))
        entries.append(self._entry(
            tr("Local work follows the selected workflow; sensitive actions still ask or stay off."),
            "info", "", tr("Flow records recoverable workspace changes for /undo. Explicit denials, budgets and sandbox boundaries still apply.")))
        entries.append(self._entry(tr("Back to Settings"), "settings_back", ""))
        if self._menu_mode != "authority_settings":
            self._menu_stack.append((self._menu_mode, self._menu_title, self._menu_entries))
        self._render_menu("authority_settings", "Settings · Authority & Security", entries)

    def _append_network_grant_entry(self, entries: list[dict], grants: dict,
                                    action_id: str, label: str, url: str,
                                    detail: str = "") -> None:
        parsed = urlparse(url)
        host = (parsed.hostname or "").casefold().rstrip(".")
        try:
            if parsed.port:
                host += f":{parsed.port}"
        except ValueError:
            host = "invalid endpoint"
        if not host or host == "invalid endpoint":
            entries.append(self._entry(
                tr("{label} · not ready yet", label=tr(label)), "info", translate=False))
            return
        grant = grants.get(action_id, {})
        enabled = displayed_on(action_id, grant, host in grant.get("network_hosts", []))
        payload = json.dumps({"action_id": action_id, "label": label, "url": url})
        entries.append(self._capability_entry(label, f"network:{payload}", enabled, detail))

    async def _grant_workspace_read(self) -> None:
        await self._change_workspace_read_grant(True)

    async def _revoke_workspace_read(self) -> None:
        await self._change_workspace_read_grant(False)

    @staticmethod
    def _selected_provider_host() -> str | None:
        """host[:port] of the selected provider endpoint, or None if unknown/invalid."""
        selected_name = selected_provider_name()
        preset = PRESETS.get(selected_name)
        if preset is None:
            return None
        from isycode.grok_session import session_transport
        parsed = urlparse(os.environ.get("ISYCODE_BASE_URL")
                          or os.environ.get("ISYMOTRON_BASE_URL")
                          or (session_transport() if selected_name == "xai" else None)
                          or preset["base_url"])
        host = (parsed.hostname or "").casefold().rstrip(".")
        try:
            if parsed.port:
                host += f":{parsed.port}"
        except ValueError:
            return None
        return host or None

    async def _change_provider_network_grant(self, enabled: bool) -> None:
        selected_name = selected_provider_name()
        preset = PRESETS.get(selected_name)
        if preset is None:
            self._append("  " + tr("Selected provider is unknown; no network grant was changed."), RED)
            self._open_authority_menu()
            return
        host = self._selected_provider_host()
        if host is None:
            self._append("  " + tr("Provider endpoint is invalid; no network grant was changed."), RED)
            self._open_authority_menu()
            return
        accepted = await self._await_screen(GrantProviderNetworkScreen(
            preset["label"], host, revoke=not enabled))
        if accepted:
            try:
                authority = WorkspaceAuthority(self._workspace_root)
                grant = authority.policy().get("grants", {}).get("provider.request", {})
                hosts = set(grant.get("network_hosts", []))
                if enabled:
                    hosts.add(host)
                else:
                    hosts.discard(host)
                authority.set_grant(
                    "provider.request", enabled=bool(hosts), network_hosts=sorted(hosts))
                self._append(
                    "  " + tr("Provider network {value} for {host}. Credential and tool permissions remain separate.", value=tr("granted") if enabled else tr("revoked"), host=host), GREEN)
            except (WorkspaceAuthorityError, OSError, ValueError):
                self._append("  " + tr("Provider network policy could not be saved; requests remain denied."), RED)
        self._open_authority_menu()

    async def _change_network_action_grant(self, payload: str, enabled: bool) -> None:
        try:
            value = json.loads(payload)
            action_id, label, url = value["action_id"], value["label"], value["url"]
            if action_id not in {"gateway.files.read", "gateway.semantic.read",
                                 "mcp.discover", "catalog.external.read", "web.fetch"}:
                raise ValueError("unsupported network action")
            parsed = urlparse(url)
            host = (parsed.hostname or "").casefold().rstrip(".")
            if parsed.port:
                host += f":{parsed.port}"
            if not host:
                raise ValueError("endpoint host is missing")
        except (KeyError, TypeError, ValueError, json.JSONDecodeError):
            self._append("  " + tr("Invalid network grant request; no permission changed."), RED)
            self._open_authority_menu()
            return
        accepted = await self._await_screen(GrantProviderNetworkScreen(
            label, host, revoke=not enabled))
        if accepted:
            try:
                authority = WorkspaceAuthority(self._workspace_root)
                grant = authority.policy().get("grants", {}).get(action_id, {})
                hosts = set(grant.get("network_hosts", []))
                if enabled:
                    hosts.add(host)
                else:
                    hosts.discard(host)
                authority.set_grant(action_id, enabled=bool(hosts), network_hosts=sorted(hosts))
                self._append(
                    "  " + tr("{value} {label} access for {host}.", value=tr("Granted") if enabled else tr("Revoked"), label=label, host=host), GREEN)
            except (WorkspaceAuthorityError, OSError, ValueError):
                self._append("  " + tr("Network grant could not be saved; access remains denied."), RED)
        self._open_authority_menu()

    async def _change_session_grant(self, enabled: bool) -> None:
        accepted = await self._await_screen(ConfirmScreen(
            "Save conversations in this workspace?" if enabled else "Stop saving conversations?",
            ("New messages in this workspace are saved to your private ISyCode state folder, "
             "outside the project, and can be resumed from Sessions. API keys, bearer tokens and "
             "similar secrets are redacted before saving." if enabled else
             "New messages stay in memory only. Conversations already saved are kept; deleting "
             "them is not available yet."),
            "Save conversations" if enabled else "Stop saving"))
        if accepted:
            try:
                authority = WorkspaceAuthority(self._workspace_root)
                for action in ("session.create", "session.resume"):
                    authority.set_grant(action, enabled=enabled)
                self._append("  Conversations will be saved for this workspace." if enabled
                             else "  Conversations are no longer saved for this workspace.", GREEN)
            except (WorkspaceAuthorityError, OSError, ValueError) as exc:
                self._append("  " + tr("Session permission could not be saved ({name}).", name=type(exc).__name__), RED)
        self._open_authority_menu()

    async def _change_session_delete_grant(self, enabled: bool) -> None:
        session_id = self._active_chat_session_id
        if enabled and not session_id:
            self._append("  " + tr("Open a saved conversation before granting its deletion."), YELLOW)
            self._open_authority_menu()
            return
        accepted = await self._await_screen(ConfirmScreen(
            "Allow conversation deletion?" if enabled else "Disable conversation deletion?",
            tr("This permission applies only to conversation {value} in this workspace. Every deletion still requires reviewing the exact conversation and confirming it.", value=session_id or tr("previously selected")),
            "Allow deletion" if enabled else "Disable deletion", owner="session delete",
            scope=f"conversation {session_id or 'current'}", duration="one conversation grant",
            not_granted="other conversations, unconfirmed deletions"))
        if accepted:
            authority = WorkspaceAuthority(self._workspace_root)
            existing = authority.policy().get("grants", {}).get("session.delete", {}).get("targets", [])
            targets = [session_id] if (enabled and session_id) else ([t for t in existing if t != session_id] if session_id else [])
            authority.set_grant("session.delete", enabled=bool(targets), targets=sorted(set(targets)))
        self._open_authority_menu()

    async def _change_workspace_write_grant(self, enabled: bool) -> None:
        if enabled and not self._workspace_chat_tools_enabled():
            self._append("  " + tr("Turn on reading workspace files first; editing builds on it."), YELLOW)
            self._open_authority_menu()
            return
        accepted = await self._await_screen(ConfirmScreen(
            "Allow file edits in this workspace?" if enabled else "Turn off file edits?",
            (f"The assistant may propose creating, changing, moving and deleting files inside {self._workspace_root}. "
             "File edits follow your per-folder approval setting; other changes ask first. A file that changed after "
             "review is never touched, and /undo reverts the last change. Sensitive files and .isyroot stay off-limits."
             if enabled else "The assistant can no longer propose file changes in this workspace. Files already changed stay as they are."),
            "Allow edits" if enabled else "Turn off edits", owner="workspace authority",
            scope=str(self._workspace_root), duration="persistent workspace grant",
            not_granted="sensitive files, .isyroot, and unapproved folder writes stay off-limits"))
        if accepted:
            try:
                authority = WorkspaceAuthority(self._workspace_root)
                for action in FILE_CHANGE_GRANTS:
                    authority.set_grant(action, enabled=enabled, path_prefixes=[self._workspace_root] if enabled else [])
                self._append("  File edits allowed; folder approval settings still apply." if enabled else "  File edits turned off for this workspace.", GREEN)
            except (WorkspaceAuthorityError, OSError, ValueError) as exc:
                self._append("  " + tr("Edit permission could not be saved ({name}).", name=type(exc).__name__), RED)
        self._open_authority_menu()

    async def _change_lsp_diagnostics_grant(self, enabled: bool) -> None:
        server = next((item for item in self._lsp_inventory
                       if item.get("id") == "pyright" and item.get("state") == "sandbox_ready"), None)
        if server is None:
            self._append("  " + tr("Local code help is not ready yet; nothing changed."), YELLOW)
            self._open_authority_menu()
            return
        if not await self._await_screen(ConfirmScreen(
                "Check Python files after edits?" if enabled else "Stop checking Python files?",
                ("After each change you apply to a .py file, Pyright runs in its read-only, "
                 "network-blocked sandbox and reports problems. It needs read access to the "
                 "workspace and never changes files." if enabled else
                 "Edits are no longer checked by Pyright in this workspace."),
                "Allow checks" if enabled else "Turn off checks")):
            self._open_authority_menu()
            return
        try:
            WorkspaceAuthority(self._workspace_root).set_grant(
                "lsp.diagnostics", enabled=enabled,
                executables=[server["sandbox_executable"]] if enabled else [])
            self._append("  " + tr("Python checks after edits {value}.", value=tr("allowed") if enabled else tr("turned off")), GREEN)
        except (WorkspaceAuthorityError, OSError, ValueError) as exc:
            self._append("  " + tr("Check permission could not be saved ({name}).", name=type(exc).__name__), RED)
        self._open_authority_menu()

    async def _change_git_grant(self, commit: bool, enabled: bool) -> None:
        actions = ("git.commit",) if commit else ("git.status", "git.diff")
        if commit:
            title=tr("Allow git commits in this workspace?") if enabled else tr("Turn off git commits?")
            body = ("The assistant may propose commits. Each one shows its files, message and diff "
                    "and is created only if you approve it. Hooks never run and nothing is pushed."
                    if enabled else "No commit can be created from ISyCode in this workspace.")
        else:
            title=tr("Let ISyCode see git status and diffs?") if enabled else tr("Hide git status and diffs?")
            body = ("The assistant may read the branch, changed files and diffs. Sensitive files "
                    "stay hidden." if enabled else "The assistant can no longer read git state here.")
        if not await self._await_screen(ConfirmScreen(
                title, body, ("Allow" if enabled else "Turn off"))):
            self._open_authority_menu()
            return
        try:
            authority = WorkspaceAuthority(self._workspace_root)
            for action in actions:
                authority.set_grant(action, enabled=enabled)
            self._append("  " + tr("Git {value} {value2} for this workspace.", value=tr("commits") if commit else tr("status and diffs"), value2=tr("allowed") if enabled else tr("turned off")), GREEN)
        except (WorkspaceAuthorityError, OSError, ValueError) as exc:
            self._append("  " + tr("Git permission could not be saved ({name}).", name=type(exc).__name__), RED)
        self._open_authority_menu()

    async def _change_clipboard_grant(self, enabled: bool) -> None:
        try:
            WorkspaceAuthority(self._workspace_root).set_grant(
                "clipboard.copy", enabled=enabled, targets=[CLIPBOARD_TARGET] if enabled else [])
            self._append("  Copy on select is on; select text with the mouse to copy it."
                         if enabled else "  Copy on select is off for this workspace.", GREEN)
        except (WorkspaceAuthorityError, OSError, ValueError) as exc:
            self._append("  " + tr("Clipboard permission could not be saved ({name}).", name=type(exc).__name__), RED)
        self._open_authority_menu()

    async def _change_command_grant(self, enabled: bool) -> None:
        sandbox = sandbox_executable()
        if enabled and sandbox is None:
            self._append("  " + tr("The command sandbox is not available here; commands stay off."), YELLOW)
            self._open_authority_menu()
            return
        accepted = await self._await_screen(ConfirmScreen(
            "Allow sandboxed commands in this workspace?" if enabled else "Turn off commands?",
            (f"The assistant may propose programs to run inside {self._workspace_root}. Each exact "
             "command is shown and runs only if you approve it, through bubblewrap with the network "
             "blocked, sensitive files hidden and only this workspace writable. Classic includes "
             "this sandbox when available; Security requires an explicit grant." if enabled else
             "No command can run in this workspace. Nothing already changed is undone."),
            "Allow commands" if enabled else "Turn off commands"))
        if accepted:
            try:
                authority = WorkspaceAuthority(self._workspace_root)
                authority.set_grant("workspace.command.run", enabled=enabled,
                                    executables=[sandbox] if enabled else [])
                self._append("  Sandboxed commands allowed; each one still asks first." if enabled
                             else "  Commands turned off for this workspace.", GREEN)
            except (WorkspaceAuthorityError, OSError, ValueError) as exc:
                self._append("  " + tr("Command permission could not be saved ({name}).", name=type(exc).__name__), RED)
        self._open_authority_menu()

    async def _change_bridge_grant(self, enabled: bool) -> None:
        """Grant or revoke the Bridge coordination actions for this workspace.

        A Bridge lease is a traffic light between peers, never a grant. Every
        message still shows its exact recipient and text and asks again.
        """
        accepted = await self._await_screen(ConfirmScreen(
            "Allow Bridge coordination?" if enabled else "Stop Bridge coordination?",
            ("ISyCode may register this window as a peer, read its own messages, send a message to "
             "another registered agent and wake an idle one. Each message shows the exact recipient "
             "and text and asks you before it is sent. A Bridge lease only marks who is working on "
             "what; it never grants access to files, commands or the network." if enabled else
             "ISyCode stops registering as a peer and stops sending or waking agents. Messages that "
             "were already sent stay in the other agent's inbox."),
            "Allow coordination" if enabled else "Stop coordination"))
        if accepted:
            try:
                authority = WorkspaceAuthority(self._workspace_root)
                for action in ("bridge.connect", "bridge.peek", "bridge.send",
                               "bridge.wake", "bridge.lease.claim",
                               "bridge.lease.release"):
                    # A Bridge message names the peer it addresses. The grant
                    # allows any registered peer; each message still asks again.
                    authority.set_grant(action, enabled=enabled, targets=["*"])
                self._append("  Bridge coordination allowed; every message still asks first." if enabled
                             else "  Bridge coordination turned off for this workspace.", GREEN)
                if enabled:
                    await self._register_bridge_peer()
            except (WorkspaceAuthorityError, OSError, ValueError) as exc:
                self._append("  " + tr("Bridge permission could not be saved ({name}).", name=type(exc).__name__), RED)
        self._open_authority_menu()

    async def _remove_saved_grant(self, action_id: str) -> None:
        if action_id not in ACTION_BY_ID:
            self._append("  " + tr("Unknown permission; nothing changed."), YELLOW)
            return
        action = ACTION_BY_ID[action_id]
        if await self._await_screen(ConfirmScreen(
                "Remove saved permission",
                tr("Remove the saved permission for {group} · {label} (`{action_id}`) in this workspace, including its saved scope?", group=action.group, label=action.label, action_id=action_id),
                "Remove permission")):
            try:
                WorkspaceAuthority(self._workspace_root).set_grant(
                    action_id, enabled=False, path_prefixes=[], network_hosts=[],
                    executables=[], targets=[])
                self._append("  " + tr("Saved permission removed · {action_id}.", action_id=action_id), GREEN)
            except (WorkspaceAuthorityError, OSError, ValueError):
                self._append("  " + tr("Saved permission could not be removed."), RED)
        self._open_authority_menu()

    async def _change_mcp_invocation_grant(self, enabled: bool) -> None:
        endpoint = os.environ.get("GATEWAY_URL", "http://127.0.0.1:8787").rstrip("/")
        try:
            target = GatewayMCPInvocationOwner.target_for(endpoint)
            GatewayClient._validate_base_url(endpoint)
        except ValueError:
            self._append("  " + tr("Gateway URL is invalid; no MCP grant was changed."), RED)
            self._open_authority_menu()
            return
        accepted = await self._await_screen(GrantMCPInvocationScreen(
            target.split("@", 1)[-1], revoke=not enabled))
        if accepted:
            try:
                authority = WorkspaceAuthority(self._workspace_root)
                grant = authority.policy().get("grants", {}).get("mcp.invoke", {})
                targets = set(grant.get("targets", []))
                if enabled:
                    targets.add(target)
                else:
                    targets.discard(target)
                authority.set_grant("mcp.invoke", enabled=bool(targets), targets=sorted(targets))
                self._append(
                    "  " + tr("Gateway MCP invocation {value} for this workspace. Each tool call still needs an explicit one-use approval.", value=tr("granted") if enabled else tr("revoked")), GREEN)
            except (WorkspaceAuthorityError, OSError, ValueError):
                self._append("  " + tr("MCP invocation grant could not be saved; calls remain denied."), RED)
        self._open_authority_menu()

    async def _change_lsp_process_grant(self, executable: str, enabled: bool) -> None:
        server = next((item for item in self._lsp_inventory
                       if item.get("sandbox_executable") == executable
                       and item.get("state") == "sandbox_ready"), None)
        if server is None:
            self._append("  " + tr("LSP sandbox changed or is unavailable; no process grant was changed."), RED)
            self._open_authority_menu()
            return
        accepted = await self._await_screen(GrantLSPProcessScreen(
            self._workspace_root, executable, revoke=not enabled))
        if accepted:
            try:
                authority = WorkspaceAuthority(self._workspace_root)
                grant = authority.policy().get("grants", {}).get("lsp.start", {})
                executables = set(grant.get("executables", []))
                if enabled:
                    executables.add(executable)
                else:
                    executables.discard(executable)
                authority.set_grant(
                    "lsp.start", enabled=bool(executables), executables=sorted(executables))
                self._append(
                    "  " + tr("Sandboxed LSP process {value} for this workspace.", value=tr("granted") if enabled else tr("revoked")),
                    GREEN)
            except (WorkspaceAuthorityError, OSError, ValueError):
                self._append("  " + tr("LSP process grant could not be saved; the server remains denied."), RED)
        self._open_authority_menu()

    def _coding_toolkit_grants(self) -> list[tuple[str, dict[str, Any], str]]:
        """(action, grant scope, label) for every coding tool this computer can offer."""
        root = [self._workspace_root]
        grants: list[tuple[str, dict[str, Any], str]] = [
            (action, {"path_prefixes": root}, "read and search files")
            for action in ("workspace.files.list", "workspace.files.read",
                           "workspace.files.search", "workspace.context.inject")]
        grants += [(action, {"path_prefixes": root}, "edit, move, delete and undo files")
                   for action in FILE_CHANGE_GRANTS]
        grants.append(("clipboard.copy", {"targets": [CLIPBOARD_TARGET]},
                       "copy selected text to the clipboard"))
        # Without this the agent cannot even be asked: every tool above is useless.
        host = self._selected_provider_host()
        if host:
            try:
                current = WorkspaceAuthority(self._workspace_root).policy()["grants"].get(
                    "provider.request", {})
                hosts = set(current.get("network_hosts", [])) if current.get("enabled") else set()
            except (WorkspaceAuthorityError, OSError, ValueError):
                hosts = set()
            grants.append(("provider.request", {"network_hosts": sorted(hosts | {host})},
                           tr("connect to the selected AI model ({host})", host=host)))
        sandbox = sandbox_executable()
        if sandbox:
            grants.append(("workspace.command.run", {"executables": [sandbox]},
                           "run approved commands in the sandbox"))
        if git_executable() and git_repository_available(self._workspace_root):
            grants += [(action, {}, "git status, diffs and approved commits")
                       for action in ("git.status", "git.diff", "git.commit")]
        pyright = next((item for item in self._lsp_inventory
                        if item.get("id") == "pyright" and item.get("state") == "sandbox_ready"), None)
        if pyright:
            grants.append(("lsp.diagnostics", {"executables": [pyright["sandbox_executable"]]},
                           "check Python files after edits"))
        return grants

    async def _enable_coding_toolkit(self, *, open_menu: bool = True) -> None:
        grants = self._coding_toolkit_grants()
        labels = list(dict.fromkeys(label for _, _, label in grants))
        missing = []
        if not sandbox_executable():
            missing.append("commands (needs bubblewrap on Linux)")
        if not (git_executable() and git_repository_available(self._workspace_root)):
            missing.append("git (no repository here)")
        body = tr("Saves grants in {root} for: {labels}. File edits follow your folder approval "
                  "settings; commands, deletes, moves and commits ask first. IsySentinel checks every "
                  "action and the journal records it. You can turn each one off in this menu.",
                  root=self._workspace_root, labels="; ".join(tr(label) for label in labels))
        if missing:
            body += " " + tr("Not available here: {missing}.",
                             missing="; ".join(tr(item) for item in missing))
        if not await self._await_screen(ConfirmScreen(
                "Turn on all coding tools?", body, "Turn on coding tools")):
            if open_menu:
                self._open_authority_menu()
            return
        try:
            authority = WorkspaceAuthority(self._workspace_root)
            for action, scope, _ in grants:
                authority.set_grant(action, enabled=True, **scope)
            self._append("  " + tr("Coding tools on · {len} permissions saved; changes, commands and commits follow their approval settings.", len=len(grants)), GREEN)
        except (WorkspaceAuthorityError, OSError, ValueError) as exc:
            self._append("  " + tr("Coding tools could not be saved ({name}).", name=type(exc).__name__), RED)
        if open_menu:
            self._open_authority_menu()

    async def _change_workspace_read_grant(self, enabled: bool) -> None:
        accepted = await self._await_screen(
            GrantWorkspaceReadScreen(self._workspace_root, revoke=not enabled))
        if accepted:
            try:
                authority = WorkspaceAuthority(self._workspace_root)
                for action_id in (
                    "workspace.files.list", "workspace.files.read", "workspace.files.search",
                    "workspace.context.inject",
                ):
                    authority.set_grant(
                        action_id, enabled=enabled,
                        path_prefixes=[self._workspace_root] if enabled else None)
                self._append("  Read-only workspace grant saved. Writes and shell remain denied."
                             if enabled else "  Read-only workspace tools revoked for this workspace.",
                             GREEN)
            except (WorkspaceAuthorityError, OSError, ValueError) as exc:
                self._append("  " + tr("Workspace grant could not be saved ({name}).", name=type(exc).__name__), RED)
        self._open_authority_menu()

    def _open_action_journal(self) -> None:
        try:
            report = ActionAuditJournal.for_read_only_inspection(
                self._workspace_root).verify()
        except (OSError, RuntimeError, ValueError):
            report = None
        if report is None:
            entries = [self._entry("JOURNAL_INVALID · verifier unavailable", "info")]
        else:
            entries = [self._entry(
                tr("Integrity · {status} · {records} records · {decisions} decisions · {receipts} receipts",
                   status=report.status, records=report.records,
                   decisions=report.decisions, receipts=report.receipts),
                "info", "", report.reason or
                tr("Read-only verification. No repair is attempted. Request digests cannot be recomputed because request bodies are not stored."),
                translate=False)]
            if report.unverifiable:
                entries.append(self._entry(
                    tr("NOT_VERIFIABLE · {count} records lack an owner identity",
                       count=report.unverifiable),
                    "info", translate=False))
            paired_receipts = {item["request_digest"]: item for item in report.recent
                               if item["kind"] == "receipt"}
            for item in reversed(report.recent):
                if item["kind"] != "decision":
                    continue
                digest = item["request_digest"]
                receipt = paired_receipts.get(digest)
                authority = "ALLOW" if item["authority"] else "DENY"
                result_state = ("receipt metadata recorded" if receipt
                                else "execution/result not demonstrated")
                checks = ", ".join(
                    f"{check['name']} {'PASS' if check['passed'] else 'FAIL'}"
                    for check in item.get("checks", [])) or "not recorded"
                entries.append(self._entry(
                    f"{item['sentinel']} · {item['action']} · {item['owner'] or 'owner unknown'} · {result_state}",
                    "info", "", tr("Time: {strftime}\nRequest: {value}… · Authority: {authority}\nSystembilities: {checks}\nFailed checks: {value2}\nReceipt binds a request digest and result digest, but the request/result payload is not retained. Target and successful Systembility details are not persisted; no secret or prompt is shown.", strftime=_time.strftime('%Y-%m-%d %H:%M:%S', _time.localtime(item['time'])), value=digest[:12], authority=authority, checks=checks, value2=', '.join(item['failed_checks']) or tr("none"))))
            if not report.recent:
                entries.append(self._entry("No durable decisions recorded for this workspace", "info"))
        entries.append(self._entry(tr("Back to Settings"), "settings_back", ""))
        self._render_menu("security_journal", "Security · Action journal (read-only)", entries)

    def _authorize_remote_read(self, action_id: str, url: str, *,
                               request_urls: tuple[str, ...] = ()) -> tuple[bool, str]:
        parsed = urlparse(url)
        host = (parsed.hostname or "").casefold().rstrip(".")
        try:
            if parsed.port:
                host += f":{parsed.port}"
        except ValueError:
            return False, "invalid endpoint port"
        if not host:
            return False, "endpoint host is missing"
        try:
            parameters: dict[str, Any] = {"url": url}
            if request_urls:
                parameters["request_urls"] = request_urls
            request = ActionRequest(action_id, self._workspace_root, host, parameters,
                                    execution_owner="remote_catalog")
            authority, decision = ProductActionGate(
                self._workspace_root, WorkspaceAuthority(self._workspace_root),
                owner_id="remote_catalog").authorize(request)
        except Exception:
            return False, "authorization is unavailable"
        if not decision.allowed:
            failed = "; ".join(check.reason for check in decision.checks if not check.passed)
            return False, failed or authority.reason
        return True, "authorized"
