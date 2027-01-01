"""Provider, model, and credential methods for the ISyCode TUI.

Moved verbatim from tui.py. TUIApp inherits ProviderMixin.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from isycode.tui import TUIApp

from rich.cells import cell_len

import os
import asyncio
import time as _time
from functools import partial
from pathlib import Path
from textual.app import ScreenStackError
from textual.css.query import NoMatches
from textual.dom import NoScreen
from isycode.config import (
    ConfigurationError,
    isymotron_provider_available,
    provider_default_model,
)
from isycode.credential_owner import (
    GATEWAY_SERVICE,
    CredentialOwner,
)
from isycode.credentials import (
    keyring_available,
    CredentialVault,
    CredentialVaultError,
    saved_secret_exists,
)
from isycode.workspace_authority import (
    WorkspaceAuthority,
    WorkspaceAuthorityError,
)
from isycode.action_runtime import ProviderNetworkOwner
from isycode.authority_view import displayed_on
from textual.containers import Vertical
from textual.widgets import (
    Static,
    Input,
    OptionList,
)
from isycode.providers import (
    DEFAULT_MODEL,
    KEY_NOTES,
    KEY_PAGES,
    PRESETS,
    PROVIDER_SCREEN,
    CUSTOM_PROVIDER_MENU_KEY,
    Provider,
    ProviderError,
    custom_providers,
    featured_models,
    load_provider_key,
    provider_credential_state,
    provider_supports_tools,
    register_custom_provider,
    remove_custom_provider,
    resolved_chat_model,
    save_provider_selection,
    selected_provider_name,
    use_session_key,
)
from isycode.tui_theme import (
    MUTED,
    GREEN,
    YELLOW,
    RED,
    CYAN,
)
from isycode.tui_screens_approval import ConfirmScreen
from isycode.tui_screens_grants import ProviderKeyScreen
from isycode.shortcuts import APP_SHORTCUTS
from textual.widgets import Button
from isycode.tui_widgets import ExpandableBox, SidePanel
from isycode.catalog import ISYCODE_AGENTS, ISYCODE_SUBAGENTS, ISYCO_MOTORS
from isycode.localization import configure_locale, next_locale, tr
from isycode import gus_slot
from isycode.user_defaults import UserDefaultsStore
from isycode.chat_transport import provider_complete
from isycode.contracts import CatalogSnapshot
from isycode.gateway_client import GatewayClient
from isycode.gateway_mcp import GatewayMCPUnavailable, discover_gateway_tools
from isycode.streaming import StreamError
from rich.text import Text


class ProviderMixin:
    """Provider menu, model selection, and saved keys."""

    def _provider_credential_status(self, key: str, state: str | None = None) -> tuple[str, str]:
        """Return (raw_state, human_status) for one preset provider without reading its secret."""
        preset = PRESETS[key]
        resolved_state = state if state is not None else provider_credential_state(key)
        if resolved_state == "missing":
            status = (tr("needs {env}", env=preset["key_env"]) if preset.get("key_env")
                      else tr("needs an API key"))
        else:
            status = tr({
                "environment": "key in environment", "saved": "key saved",
                "stored": "legacy key saved", "legacy": "legacy key",
                "optional": "no key required", "subscription": "subscription",
                "signed-in": "Grok sign-in", "session": "key for this session",
                "unavailable": "credential store unavailable",
            }.get(resolved_state, resolved_state))
        return resolved_state, status

    def _open_provider_menu(self) -> None:
        from isycode.account_slots import active_slot, list_accounts
        active = selected_provider_name()
        entries = []
        slot_labels = {
            "antigravity": "Google Antigravity",
            "chatgpt": "ChatGPT (Codex)",
            "claude": "Claude (Claude Code)",
            "grok": "xAI Grok",
        }
        entries.append(self._entry("Accounts", "section"))
        if active in {"antigravity", "chatgpt", "claude", "xai"}:
            slot_key = "grok" if active == "xai" else active
            cur_slot = active_slot(slot_key)
            count = len(list_accounts(slot_key))
            title = slot_labels[slot_key]
            entries.append(self._entry(
                tr("Switch account · {provider} [{slot}] ({count})…",
                   provider=title, slot=cur_slot, count=count),
                "account_slots_open", slot_key,
                tr("Active slot: [{slot}] · {count} account(s). Switch, add, or remove isolated subscriptions.",
                   slot=cur_slot, count=count),
                translate=False))
        entries.append(self._entry(
            tr("Subscription accounts · Antigravity / ChatGPT / Claude / Grok…"),
            "account_slots_open", "",
            tr("Switch active subscription or add isolated accounts for {provider}.",
               provider="Antigravity / ChatGPT / Claude / Grok"),
            translate=False))
        group = ""
        for section, key, label, blurb in PROVIDER_SCREEN:
            if section != group:
                group = section
                entries.append(self._entry("Popular" if section == "popular" else "Providers", "section"))
            if key == CUSTOM_PROVIDER_MENU_KEY:
                entries.append(self._entry(
                    tr("·  {label}", label=label), "custom_openai", "",
                    tr(blurb), translate=False))
                continue
            if key and key in PRESETS:
                preset = PRESETS[key]
                override = "subscription" if (key == "openai" and active == "chatgpt") else None
                raw_state, status = self._provider_credential_status(key, state=override)
                current = key == active or (key == "openai" and active == "chatgpt")
                mark = "*" if current else " "
                # Say which providers already have a key or a confirmed sign-in,
                # so nobody has to open each one to find out. "subscription"
                # only names the kind of account, not that one is signed in.
                ready = raw_state in {"environment", "saved", "stored", "legacy",
                                      "signed-in", "session"}
                note = (tr("  ·  Current") if current
                        else tr("  ·  Ready to use") if ready else "")
                display_provider = "chatgpt" if key == "openai" and active == "chatgpt" else key
                display_preset = PRESETS.get(display_provider, preset)
                catalog_default = provider_default_model(display_provider) or display_preset.get("default_model") or DEFAULT_MODEL
                detail = tr("{blurb}. {status}. Default model: {default}",
                            blurb=tr(blurb), status=status,
                            default=catalog_default)
                if display_provider in {"antigravity", "chatgpt", "claude", "xai"}:
                    skey = "grok" if display_provider == "xai" else display_provider
                    detail += f" · [{active_slot(skey)}] ({len(list_accounts(skey))})"
                entries.append(self._entry(
                    tr("{mark}  {label}{note}", mark=mark, label=label, note=note),
                    "provider", key,
                    detail,
                    translate=False))
                entries[-1]["display_name"] = label
            else:
                entries.append(self._entry(
                    tr("·  {label}  ·  {blurb}", label=label, blurb=tr(blurb)),
                    "provider_unwired", label, tr(blurb), translate=False))
        registered = custom_providers()
        if registered:
            entries.append(self._entry("Custom endpoints", "section"))
            for key, spec in registered.items():
                raw_state, status = self._provider_credential_status(key)
                current = key == active
                ready = raw_state in {"environment", "saved", "stored", "legacy",
                                      "signed-in", "session"}
                note = (tr("  ·  Current") if current
                        else tr("  ·  Ready to use") if ready else "")
                entries.append(self._entry(
                    tr("{mark}  {label}{note}", mark="*" if current else " ",
                       label=tr(spec["label"]), note=note),
                    "provider", key,
                    tr("{blurb}. {status}. OpenAI-compatible endpoint: {base}",
                      blurb=tr("Custom endpoint"), status=status,
                      base=spec["base_url"]),
                    translate=False))
        if active in {"chatgpt", "openai"}:
            entries.append(self._entry(
                tr("OpenAI & ChatGPT · choose connection method…"),
                "provider_auth_methods", "openai",
                tr("Switch between API key and ChatGPT subscription, or disconnect."),
                translate=False))
        if active == "antigravity":
            entries.append(self._entry(
                tr("Google Antigravity · sign-in & 5h/weekly quota…"),
                "antigravity_auth_methods", "antigravity",
                tr("Sign in with Google OAuth, check 5h/weekly subscription quota, or disconnect."),
                translate=False))
        if active == "claude":
            entries.append(self._entry(
                tr("Claude subscription · sign-in & plan limits…"),
                "claude_auth_methods", "claude",
                tr("Sign in through an OS-protected Claude Code CLI, see 5h/weekly plan limits, or disconnect."),
                translate=False))
        snapshot = self._provider_auth_snapshot
        auth_methods = {item["name"]: item.get("methods", [])
                        for item in snapshot.items} if snapshot.state == "ready" else {}
        openisy_catalog = self._openisy_provider_snapshot
        if openisy_catalog.state == "ready":
            entries.append(self._entry("— Additional provider accounts —", "info"))
            for provider in openisy_catalog.items:
                methods = auth_methods.get(provider["id"], [])
                method_text = "/".join(methods) if methods else tr("auth metadata unavailable")
                state_text = tr("connected account") if provider["connected"] else tr("available account")
                entries.append(self._entry(
                    f"{provider['name']}  ·  {state_text} · {method_text}",
                    "openisy_provider", provider["id"],
                    tr("This account is not connected to ISyCode inference yet."), translate=False))
        else:
            entries.append(self._entry(
                tr("Additional provider catalog · {state}",
                   state=tr(openisy_catalog.state.replace('_', ' '))),
                "info", "", openisy_catalog.detail, translate=False))
        if snapshot.state == "ready":
            catalog_ids = {provider["id"] for provider in openisy_catalog.items}
            for provider in snapshot.items:
                if "oauth" in provider.get("methods", []) and provider["name"] not in catalog_ids:
                    entries.append(self._entry(
                        tr("{name}  ·  OAuth available, not connected",
                           name=provider['name']),
                        "oauth_info", provider["name"],
                        tr("ISyCode does not yet have an authorization flow for this provider."),
                        translate=False))
        elif snapshot.state != "ready":
            entries.append(self._entry(
                tr("OAuth discovery · {state}",
                   state=tr(snapshot.state.replace('_', ' '))),
                "info", "", snapshot.detail or tr("No additional provider auth metadata is available."),
                translate=False))
        self._menu_stack = []
        self._render_menu("providers", "Select provider", entries)

    def _open_xai_auth_methods(self) -> None:
        from isycode.account_slots import active_slot, list_accounts
        from isycode.grok_session import status
        cur_slot = active_slot("grok")
        count = len(list_accounts("grok"))
        note = {"signed-in": "Grok is signed in on this machine",
                "expired": "Grok sign-in expired",
                "missing": "No Grok sign-in yet"}.get(status(), "No Grok sign-in yet")
        slot_detail = tr("Active slot: [{slot}] · {count} account(s). Switch, add, or remove isolated subscriptions.",
                         slot=cur_slot, count=count)
        self._render_menu("xai_auth", "xAI · use Grok in ISyCode", [
            self._entry("API key · console.x.ai", "xai_api_key", "",
                        "Saved in the OS keyring. Chat goes to api.x.ai."),
            self._entry(tr("Use Grok sign-in [{slot}] · {note}", slot=cur_slot, note=tr(note)), "xai_session", "",
                        tr("Uses the grok CLI sign-in in slot [{slot}]. Chat goes to cli-chat-proxy.grok.com.", slot=cur_slot),
                        translate=False),
            self._entry("Sign in with device code", "xai_device"),
            self._entry("Sign in with browser", "xai_browser"),
            self._entry(tr("Manage Grok accounts [{slot}] ({count})…", slot=cur_slot, count=count),
                        "account_slots_open", "grok", slot_detail, translate=False),
            self._entry("The sign-in stays in the OS-protected grok CLI. ISyCode does not copy the token into the project.", "info"),
        ])

    async def _allow_grok_session_host(self) -> bool:
        from isycode.grok_session import SESSION_HOST
        authority = WorkspaceAuthority(self._workspace_root)
        grant = authority.effective_policy().get("grants", {}).get("provider.request", {})
        if displayed_on("provider.request", grant, SESSION_HOST in grant.get("network_hosts", [])):
            return True
        if not await self._await_screen(ConfirmScreen(
                "Allow Grok sign-in chat?",
                "ISyCode may send this workspace's chat to cli-chat-proxy.grok.com using the grok "
                "sign-in on this machine. The token stays in the grok CLI. File permissions stay separate.",
                "Allow")):
            return False
        hosts = set(grant.get("network_hosts", [])) | {SESSION_HOST}
        authority.set_grant("provider.request", enabled=True, network_hosts=sorted(hosts))
        return True

    async def _use_grok_sign_in(self) -> None:
        from isycode.grok_session import SESSION_MODEL, set_xai_auth_mode, status
        if status() != "signed-in":
            self._append("  " + tr("No live Grok sign-in. Use device code or browser first."), YELLOW)
            return
        if not await self._allow_grok_session_host():
            self._append("  " + tr("Grok sign-in not selected."), MUTED)
            return
        set_xai_auth_mode("session")
        self._select_provider("xai", SESSION_MODEL)
        self._open_scoped_models("xai")

    async def _connect_xai_login(self, method: str, *, slot: str | None = None) -> None:
        from isycode.account_slots import PRIMARY_SLOT, active_slot, set_active_slot, validate_slot_name
        from isycode.grok_auth import GrokAuthOwner
        from isycode.grok_session import SESSION_MODEL, grok_executable, set_xai_auth_mode
        try:
            grok_executable()
        except ValueError:
            self._append("  " + tr("Grok CLI unavailable. Install it in an OS-protected location first."), YELLOW)
            return
        target_slot = validate_slot_name(slot) if slot is not None else active_slot("grok")
        try:
            authority = WorkspaceAuthority(self._workspace_root)
            owner = GrokAuthOwner(self._workspace_root, authority, self._action_approvals, slot=target_slot)
            request = owner.request(method, slot=target_slot)
            slot_suffix = f" [{target_slot}]" if target_slot != PRIMARY_SLOT else ""
            if not await self._await_screen(ConfirmScreen(
                    f"Sign in to Grok for ISyCode{slot_suffix}?",
                    tr("Runs the OS-protected local grok CLI at {executable} with host-user authority, not an OS sandbox. Executable SHA-256: {sha256}. ISyCode verifies protected ownership and this digest, not the vendor publisher. The sign-in stays in the grok CLI and the token is not copied into this project or chat.",
                       executable=request.parameters["executable"],
                       sha256=request.parameters["executable_sha256"]),
                    "Sign in")):
                return
            authority.set_grant("grok.login", enabled=True, targets=["grok"],
                                executables=[request.parameters["executable"]])
            self._append("  " + tr("Starting grok login."), MUTED)
            outcome = await owner.begin(request, self._action_approvals.issue(request),
                                        on_line=lambda line: self._append(f"  {line}", CYAN))
        except (OSError, ValueError, WorkspaceAuthorityError) as exc:
            self._append("  " + tr("Grok login did not start ({name}).", name=type(exc).__name__), YELLOW)
            return
        if outcome.decision != "ALLOW":
            if outcome.reason == "protected grok login failed to launch":
                self._append("  " + tr("Grok login did not start. The API key path is unchanged."), YELLOW)
            elif outcome.decision == "ERROR":
                self._append("  " + tr("Grok sign-in did not finish. The API key path is unchanged."), YELLOW)
            elif outcome.decision == "NOT_VERIFIABLE":
                self._append("  " + tr("Grok sign-in not verifiable · {value}", value=outcome.reason[:160]), YELLOW)
            else:
                self._append("  " + tr("Grok sign-in blocked · {value}", value=outcome.reason[:160]), YELLOW)
            return
        if not await self._allow_grok_session_host():
            self._append("  " + tr("Signed in with grok, but ISyCode was not allowed to use it."), YELLOW)
            return
        set_active_slot("grok", target_slot)
        set_xai_auth_mode("session")
        self._select_provider("xai", SESSION_MODEL)
        self._open_scoped_models("xai")

    def _open_auth_methods(self) -> None:
        from isycode.account_slots import active_slot, list_accounts
        cur_slot = active_slot("chatgpt")
        count = len(list_accounts("chatgpt"))
        slot_detail = tr("Active slot: [{slot}] · {count} account(s). Switch, add, or remove isolated ChatGPT subscriptions.",
                         slot=cur_slot, count=count)
        self._render_menu('provider_auth_methods', 'OpenAI · choose connection method', [
            self._entry('Manually enter API key · separate API quota', 'auth_api_key'),
            self._entry('ChatGPT Pro/Plus · browser', 'auth_browser'),
            self._entry('ChatGPT Pro/Plus · headless/device code', 'auth_device'),
            self._entry('Use saved ChatGPT sign-in · checked on request', 'auth_saved'),
            self._entry(tr('Manage ChatGPT accounts [{slot}] ({count})…', slot=cur_slot, count=count),
                        'account_slots_open', 'chatgpt', slot_detail, translate=False),
            self._entry('Disconnect ChatGPT account…', 'auth_logout'),
            self._entry('Subscription needs an OS-protected Codex CLI installation and an unlocked OS keyring. Plan limits apply.', 'info'),
        ])

    async def _connect_chatgpt(self, method: str, *, logout: bool = False, slot: str | None = None) -> None:
        from isycode.account_slots import active_slot, validate_slot_name
        target_slot = validate_slot_name(slot) if slot is not None else active_slot('chatgpt')
        retry = await self._chatgpt_login_attempt(method, logout=logout, target_slot=target_slot)
        if retry == 'device' and method == 'browser' and not logout:
            # The previous owner has closed its callback server. A new method
            # needs its own confirmation and a fresh, method-bound approval.
            await self._chatgpt_login_attempt('device', logout=False, target_slot=target_slot)

    async def _chatgpt_login_attempt(self, method: str, *, logout: bool, target_slot: str) -> str | None:
        from isycode.account_slots import PRIMARY_SLOT, set_active_slot
        from isycode.provider_auth import ProviderAuthOwner, AUTH_HOSTS
        from isycode.provider_auth_screens import SubscriptionLoginScreen
        owner = None
        tasks = []
        browser = method == 'browser' and not logout
        try:
            authority = WorkspaceAuthority(self._workspace_root)
            owner = ProviderAuthOwner(self._workspace_root, authority, self._action_approvals, slot=target_slot)
            request = owner.request('logout' if logout else 'login', method, slot=target_slot)
            identity = request.parameters['connector']
            slot_suffix = f" [{target_slot}]" if target_slot != PRIMARY_SLOT else ""
            title = f'Disconnect ChatGPT{slot_suffix}?' if logout else f'Connect ChatGPT subscription{slot_suffix}?'
            if method == 'device' and not logout:
                title = tr('Connect ChatGPT{slot} with a device code (no localhost required)?', slot=slot_suffix)
            if not await self._await_screen(ConfirmScreen(
                    title,
                    tr("Runs the OS-protected local Codex CLI at {executable} with host-user authority, not an OS sandbox. Executable SHA-256: {sha256}. ISyCode verifies protected ownership and this digest, not the vendor publisher. Account storage: {home} in the OS keyring. Contacts auth.openai.com and chatgpt.com. Connecting grants this connector and subscription requests in this workspace; file permissions stay separate. Never share login codes.",
                       executable=identity['executable'], sha256=identity['executable_sha256'],
                       home=identity['home']),
                    'Disconnect' if logout else 'Connect ChatGPT')):
                return
            authority.set_grant('provider.authenticate', enabled=True, targets=['chatgpt'],
                                executables=[owner.executable], network_hosts=list(AUTH_HOSTS))
            if not logout:
                grant = authority.effective_policy().get('grants', {}).get('provider.request', {})
                hosts = sorted(set(grant.get('network_hosts', ())) | set(AUTH_HOSTS))
                authority.set_grant('provider.request', enabled=True, network_hosts=hosts)
            outcome, challenge = await owner.begin(request, self._action_approvals.issue(request))
            if outcome.decision != 'ALLOW':
                self._append("  " + tr("ChatGPT sign-in blocked · {value}", value=outcome.reason[:160]), YELLOW)
                if browser and outcome.decision == 'ERROR':
                    return 'device'
                return
            if logout:
                self._append("  " + tr("ChatGPT account disconnected. API keys are unchanged."), GREEN)
                return
            screen_challenge = dict(challenge or {})
            screen_challenge.setdefault('slot', target_slot)
            screen = SubscriptionLoginScreen(screen_challenge)
            visible = asyncio.create_task(self._await_screen(screen)); tasks.append(visible)
            await screen.ready.wait()
            finished = asyncio.create_task(owner.finish()); tasks.append(finished)
            done, _ = await asyncio.wait({visible, finished}, return_when=asyncio.FIRST_COMPLETED)
            if finished not in done:
                if browser and visible.result() == 'device':
                    return 'device'
                self._append("  " + tr("ChatGPT sign-in cancelled."), MUTED)
                return
            outcome, account = await finished
            if screen.is_mounted and self.screen is screen:
                screen.dismiss(None)
            await visible
            if outcome.decision == 'ALLOW' and account:
                set_active_slot('chatgpt', target_slot)
                self._append("  " + tr("ChatGPT sign-in verified [{slot}] · plan {plan} · subscription limits apply",
                                       slot=target_slot, plan=account['plan']), GREEN)
                self._select_provider('chatgpt', 'auto')
                self._open_scoped_models('chatgpt')
            else:
                self._append("  " + tr("ChatGPT sign-in not completed · {value}", value=outcome.reason[:160]), YELLOW)
                if browser and outcome.decision == 'ERROR':
                    return 'device'
        except (OSError, ValueError, ProviderError, WorkspaceAuthorityError) as exc:
            self._append("  " + tr("ChatGPT connection unavailable ({name}). Install Codex CLI in an OS-protected location, unlock the OS keyring and check Authority grants.", name=type(exc).__name__), YELLOW)
        finally:
            for task in tasks:
                if not task.done(): task.cancel()
            if tasks: await asyncio.gather(*tasks, return_exceptions=True)
            if owner is not None: await owner.cancel()

    def _open_antigravity_auth_methods(self) -> None:
        from isycode.account_slots import active_slot, compute_quota_alert, list_accounts
        from isycode.antigravity_connector import format_quota_line
        cur_slot = active_slot("antigravity")
        accounts = list_accounts("antigravity")
        model_name = resolved_chat_model("antigravity")
        qline = format_quota_line(getattr(self, "_antigravity_quota", None), model_name)
        quota_detail = qline or tr("Queries the OS-protected local agy /usage inside ISyCode's isolated home (requires host grant).")
        slot_detail = tr("Active slot: [{slot}] · {count} account(s). Switch, add, or remove isolated Google subscriptions.",
                         slot=cur_slot, count=len(accounts))
        entries = [
            self._entry(tr("Sign in with Google Antigravity [{slot}] · browser OAuth", slot=cur_slot),
                        "antigravity_auth_browser", "",
                        tr("Runs the OS-protected local agy OAuth inside isolated slot [{slot}] (never reads host keyring).", slot=cur_slot),
                        translate=False),
            self._entry("Use saved Antigravity sign-in · checked on request", "antigravity_auth_saved"),
            self._entry("Check 5h & weekly subscription quota", "antigravity_quota", "", quota_detail, translate=False),
            self._entry(tr("Manage Google Antigravity accounts [{slot}] ({count})…", slot=cur_slot, count=len(accounts)),
                        "account_slots_open", "antigravity", slot_detail, translate=False),
        ]
        alert = compute_quota_alert("antigravity", model_name=model_name)
        if alert and alert.get("target_slot"):
            target = alert["target_slot"]
            pct = round(float(alert["pct"]))
            tpct = f"{round(float(alert['target_pct']))}%" if alert.get("target_pct") is not None else "available"
            entries.append(self._entry(
                tr("Switch to [{target}] ({tpct}) · [{slot}] low ({pct}%)",
                   target=target, tpct=tpct, slot=cur_slot, pct=pct),
                "account_slot_switch_best", f"antigravity:{target}",
                tr("Quota alert ({level}) on [{slot}]. Switch active Antigravity account immediately.",
                   level=alert["level"], slot=cur_slot),
                translate=False))
        entries.extend([
            self._entry("Disconnect Antigravity account…", "antigravity_auth_logout"),
            self._entry("Uses an OS-protected local agy ACP in an isolated home. ISyCode never reads OAuth tokens; tools stay behind IsySentinel.", "info"),
        ])
        self._render_menu("antigravity_auth_methods", "Google Antigravity · OAuth subscription", entries)

    async def _connect_antigravity(self, *, logout: bool = False, slot: str | None = None) -> None:
        from isycode.account_slots import PRIMARY_SLOT, active_slot, set_active_slot, validate_slot_name
        from isycode.provider_auth import ANTIGRAVITY_AUTH_HOSTS, ProviderAuthOwner
        from isycode.provider_auth_screens import SubscriptionLoginScreen
        owner = None
        tasks = []
        target_slot = validate_slot_name(slot) if slot is not None else active_slot("antigravity")
        try:
            authority = WorkspaceAuthority(self._workspace_root)
            owner = ProviderAuthOwner(
                self._workspace_root, authority, self._action_approvals,
                provider="antigravity", slot=target_slot)
            request = owner.request("logout" if logout else "login", "browser", slot=target_slot)
            identity = request.parameters["connector"]
            slot_suffix = f" [{target_slot}]" if target_slot != PRIMARY_SLOT else ""
            if not await self._await_screen(ConfirmScreen(
                    f"Disconnect Google Antigravity{slot_suffix}?" if logout else f"Connect Google Antigravity subscription{slot_suffix}?",
                    tr("Runs the OS-protected local agy CLI at {executable} with host-user authority, not an OS sandbox. Executable SHA-256: {sha256}. ISyCode verifies protected ownership and this digest, not the vendor publisher. Private isolated home: {home}. Contacts accounts.google.com and daily-cloudcode-pa.googleapis.com. ISyCode never copies OAuth tokens; workspace tools remain behind IsySentinel.",
                       executable=identity["executable"], sha256=identity["executable_sha256"],
                       home=identity["home"]),
                    "Disconnect" if logout else "Connect Antigravity")):
                return
            authority.set_grant("provider.authenticate", enabled=True, targets=["antigravity"],
                                executables=[owner.executable], network_hosts=list(ANTIGRAVITY_AUTH_HOSTS))
            if not logout:
                grant = authority.effective_policy().get("grants", {}).get("provider.request", {})
                hosts = sorted(set(grant.get("network_hosts", ())) | set(ANTIGRAVITY_AUTH_HOSTS))
                authority.set_grant("provider.request", enabled=True, network_hosts=hosts)
            outcome, challenge = await owner.begin(request, self._action_approvals.issue(request))
            if outcome.decision != "ALLOW":
                self._append("  " + tr("Antigravity sign-in blocked · {value}", value=outcome.reason[:160]), YELLOW)
                return
            if logout:
                self._antigravity_quota = None
                self._refresh_usage()
                self._append("  " + tr("Antigravity account disconnected. API keys are unchanged."), GREEN)
                return
            if challenge and challenge.get("already_authenticated"):
                outcome, account = await owner.finish()
            else:
                screen_challenge = dict(challenge or {})
                screen_challenge.setdefault("slot", target_slot)
                screen = SubscriptionLoginScreen(screen_challenge)
                visible = asyncio.create_task(self._await_screen(screen)); tasks.append(visible)
                await screen.ready.wait()
                finished = asyncio.create_task(owner.finish()); tasks.append(finished)
                done, _ = await asyncio.wait({visible, finished}, return_when=asyncio.FIRST_COMPLETED)
                if finished not in done:
                    self._append("  " + tr("Antigravity sign-in cancelled."), MUTED)
                    return
                outcome, account = await finished
                if screen.is_mounted:
                    screen.dismiss(None)
                await visible
            if outcome.decision == "ALLOW" and account:
                set_active_slot("antigravity", target_slot)
                self._append("  " + tr("Antigravity sign-in verified [{slot}] · plan {plan} · 5h & weekly limits apply",
                                       slot=target_slot, plan=account["plan"]), GREEN)
                self._select_provider("antigravity", "auto")
                self.run_worker(self._refresh_antigravity_quota(report=False),
                                group="antigravity-quota", exclusive=True)
                self._open_scoped_models("antigravity")
            else:
                self._append("  " + tr("Antigravity sign-in not completed · {value}", value=outcome.reason[:160]), YELLOW)
        except (OSError, ValueError, ProviderError, WorkspaceAuthorityError) as exc:
            self._append("  " + tr("Antigravity connection unavailable ({name}). Install agy in an OS-protected location and check Authority grants.",
                                   name=type(exc).__name__), YELLOW)
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            if owner is not None:
                await owner.cancel()

    def _open_claude_auth_methods(self) -> None:
        from isycode.account_slots import active_slot, list_accounts
        from isycode.claude_connector import format_claude_quota_line
        from isycode.provider_quotas import get_provider_quota
        cur_slot = active_slot("claude")
        accounts = list_accounts("claude")
        qline = format_claude_quota_line(get_provider_quota("claude"))
        quota_detail = qline or tr("Claude reports the 5h and weekly limits with each reply; none recorded yet.")
        entries = [
            self._entry(tr("Sign in with Claude [{slot}] · browser", slot=cur_slot),
                        "claude_auth_browser", "",
                        tr("Runs the OS-protected local claude sign-in inside isolated slot [{slot}]; ISyCode never reads its credentials.", slot=cur_slot),
                        translate=False),
            self._entry("Use saved Claude sign-in · checked on request", "claude_auth_saved"),
            self._entry("Show 5h & weekly plan limits", "claude_quota", "", quota_detail, translate=False),
            self._entry(tr("Manage Claude accounts [{slot}] ({count})…", slot=cur_slot, count=len(accounts)),
                        "account_slots_open", "claude",
                        tr("Active slot: [{slot}] · {count} account(s). Switch, add, or remove isolated Claude subscriptions.",
                           slot=cur_slot, count=len(accounts)),
                        translate=False),
            self._entry("Disconnect Claude account…", "claude_auth_logout"),
            self._entry("Uses an OS-protected local Claude Code CLI in an isolated home with its built-in tools removed. ISyCode never reads OAuth tokens; tools stay behind IsySentinel.", "info"),
        ]
        self._render_menu("claude_auth_methods", "Claude · subscription", entries)

    async def _connect_claude(self, *, logout: bool = False, slot: str | None = None) -> None:
        from isycode.account_slots import PRIMARY_SLOT, active_slot, set_active_slot, validate_slot_name
        from isycode.provider_auth import CLAUDE_AUTH_HOSTS, ProviderAuthOwner
        from isycode.provider_auth_screens import SubscriptionLoginScreen
        owner = None
        tasks = []
        target_slot = validate_slot_name(slot) if slot is not None else active_slot("claude")
        try:
            authority = WorkspaceAuthority(self._workspace_root)
            owner = ProviderAuthOwner(
                self._workspace_root, authority, self._action_approvals,
                provider="claude", slot=target_slot)
            request = owner.request("logout" if logout else "login", "browser", slot=target_slot)
            identity = request.parameters["connector"]
            slot_suffix = f" [{target_slot}]" if target_slot != PRIMARY_SLOT else ""
            if not await self._await_screen(ConfirmScreen(
                    f"Disconnect Claude{slot_suffix}?" if logout else f"Connect Claude subscription{slot_suffix}?",
                    tr("Runs the OS-protected local Claude Code CLI at {executable} with host-user authority, not an OS sandbox. Executable SHA-256: {sha256}. ISyCode verifies protected ownership and this digest, not the vendor publisher. Private isolated home: {home}. Contacts claude.com, claude.ai and api.anthropic.com. ISyCode never copies OAuth tokens; built-in tools are removed and workspace tools remain behind IsySentinel.",
                       executable=identity["executable"], sha256=identity["executable_sha256"],
                       home=identity["home"]),
                    "Disconnect" if logout else "Connect Claude")):
                return
            authority.set_grant("provider.authenticate", enabled=True, targets=["claude"],
                                executables=[owner.executable], network_hosts=list(CLAUDE_AUTH_HOSTS))
            if not logout:
                grant = authority.effective_policy().get("grants", {}).get("provider.request", {})
                hosts = sorted(set(grant.get("network_hosts", ())) | set(CLAUDE_AUTH_HOSTS))
                authority.set_grant("provider.request", enabled=True, network_hosts=hosts)
            outcome, challenge = await owner.begin(request, self._action_approvals.issue(request))
            if outcome.decision != "ALLOW":
                self._append("  " + tr("Claude sign-in blocked · {value}", value=outcome.reason[:160]), YELLOW)
                return
            if logout:
                self._refresh_usage()
                self._append("  " + tr("Claude account disconnected. API keys are unchanged."), GREEN)
                return
            if challenge and challenge.get("already_authenticated"):
                outcome, account = await owner.finish()
            else:
                screen_challenge = dict(challenge or {})
                screen_challenge.setdefault("slot", target_slot)
                screen = SubscriptionLoginScreen(screen_challenge)
                visible = asyncio.create_task(self._await_screen(screen)); tasks.append(visible)
                await screen.ready.wait()
                finished = asyncio.create_task(owner.finish()); tasks.append(finished)
                done, _ = await asyncio.wait({visible, finished}, return_when=asyncio.FIRST_COMPLETED)
                if finished not in done:
                    self._append("  " + tr("Claude sign-in cancelled."), MUTED)
                    return
                outcome, account = await finished
                if screen.is_mounted:
                    screen.dismiss(None)
                await visible
            if outcome.decision == "ALLOW" and account:
                set_active_slot("claude", target_slot)
                self._append("  " + tr("Claude sign-in verified [{slot}] · plan {plan} · 5h & weekly limits apply",
                                       slot=target_slot, plan=account["plan"]), GREEN)
                self._select_provider("claude", "auto")
                self._open_scoped_models("claude")
            else:
                self._append("  " + tr("Claude sign-in not completed · {value}", value=outcome.reason[:160]), YELLOW)
        except (OSError, ValueError, ProviderError, WorkspaceAuthorityError) as exc:
            self._append("  " + tr("Claude connection unavailable ({name}). Install Claude Code in an OS-protected location and check Authority grants.",
                                   name=type(exc).__name__), YELLOW)
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            if owner is not None:
                await owner.cancel()

    def _report_claude_quota(self) -> None:
        """Plan limits come with each Claude reply; show the last recorded windows."""
        from isycode.account_slots import active_slot
        from isycode.antigravity_connector import format_reset_countdown
        from isycode.provider_quotas import get_provider_quota
        snapshot = get_provider_quota("claude")
        buckets = (snapshot or {}).get("buckets") or []
        if not buckets:
            self._append("  " + tr("No Claude plan limits recorded yet; they arrive with the next reply."), MUTED)
            return
        self._append(tr("Claude [{slot}] · plan limits", slot=active_slot("claude")), CYAN)
        pieces = []
        for bucket in buckets:
            countdown = format_reset_countdown(str(bucket.get("reset_time", "")))
            pct = round(float(bucket.get("remaining_pct", 0.0)))
            pieces.append(f"{bucket.get('label')} {pct}%" + (f" ({countdown})" if countdown else ""))
        self._append("  " + tr("Remaining: {windows}", windows=" · ".join(pieces)), MUTED)

    async def _refresh_antigravity_quota(self, *, report: bool = False) -> dict | None:
        """Query 5h and weekly Antigravity subscription quota through ProviderNetworkOwner."""
        from isycode.account_slots import active_slot, compute_quota_alert, record_account_quota
        from isycode.antigravity_connector import fetch_antigravity_quota, format_reset_countdown
        cur_slot = active_slot("antigravity")
        try:
            provider = Provider(name="antigravity", model=resolved_chat_model("antigravity"))
            identity = provider.connector_identity
            owner = ProviderNetworkOwner(
                self._workspace_root, WorkspaceAuthority(self._workspace_root))
            quota, outcome = await owner.execute(
                provider,
                {"operation": "quota.read", "provider": "antigravity", "model": provider.model},
                lambda: fetch_antigravity_quota(identity["executable"], Path(identity["home"])),
            )
        except (OSError, ValueError, ProviderError, WorkspaceAuthorityError) as exc:
            if report:
                self._append("  " + tr("Antigravity quota unavailable ({name}).", name=type(exc).__name__), YELLOW)
            return None
        if outcome.decision != "ALLOW":
            if report:
                self._append("  " + tr("Antigravity quota check blocked · {value}",
                                       value=(outcome.reason or outcome.decision)[:160]), YELLOW)
            return None
        self._antigravity_quota_at = _time.monotonic()
        if not isinstance(quota, dict) or not quota.get("ok"):
            if report:
                self._append("  " + tr("Antigravity quota could not be read. Verify your Google sign-in first."), YELLOW)
            return None
        record_account_quota("antigravity", cur_slot, quota)
        self._antigravity_quota = quota
        try:
            from isycode.provider_quotas import record_antigravity_quota
            record_antigravity_quota(quota)
        except Exception:
            pass
        self._refresh_usage()
        self._refresh_open_models_screen_details()
        if report:
            self._append(tr("Google Antigravity [{slot}] · subscription quota", slot=cur_slot), CYAN)
            groups: dict[str, list[str]] = {}
            for bucket in quota.get("buckets", ()):
                gname = str(bucket.get("group") or bucket.get("family") or "Models")
                win = "5h" if bucket.get("window") == "5h" else "7d" if bucket.get("window") == "weekly" else str(bucket.get("window") or "")
                pct = round(float(bucket.get("pct", 0.0)))
                cd = format_reset_countdown(str(bucket.get("reset_time", "")))
                piece = f"{win} {pct}% ({cd})" if cd else f"{win} {pct}%"
                groups.setdefault(gname, []).append(piece)
            for gname, pieces in groups.items():
                self._append(f"  {gname}: {' · '.join(pieces)}", MUTED)
            alert = compute_quota_alert("antigravity", model_name=provider.model)
            if alert and alert.get("target_slot"):
                self._append(
                    "  " + tr("Low quota ({pct}%) on [{slot}] — switch to [{target}] via /accounts.",
                              pct=round(float(alert["pct"])), slot=cur_slot, target=alert["target_slot"]),
                    YELLOW,
                )
        return quota

    def _refresh_open_models_screen_details(self) -> None:
        """Update the detail/quota panel on any currently open ModelsScreen."""
        from isycode.tui_screens_harness import ModelsScreen
        for screen in list(getattr(self, "screen_stack", ())):
            if isinstance(screen, ModelsScreen):
                try:
                    screen.refresh_details()
                except Exception:
                    pass

    def _maybe_refresh_provider_quota(self, name: str, *, force: bool = False) -> None:
        """Trigger a bounded background quota check for providers exposing live quota."""
        from isycode.provider_quotas import LIVE_QUOTA_PROVIDERS
        try:
            self.query_one("#action-menu", Vertical)
        except (NoMatches, NoScreen, ScreenStackError):
            # The app is closing; a worker started here would never run and
            # its coroutine would be reported as never awaited.
            return
        key = (name or "").strip().lower()
        if key not in LIVE_QUOTA_PROVIDERS:
            return
        if not force:
            seen_at = getattr(self, "_provider_quota_at", {}).get(key, 0.0)
            if (_time.monotonic() - seen_at) < 60.0:
                return
        loading = getattr(self, "_provider_quota_loading", None)
        if isinstance(loading, set) and key in loading:
            return
        self.run_worker(
            partial(self._refresh_provider_quota, key, force=force),
            group=f"provider-quota-{key}",
            exclusive=True,
        )

    async def _refresh_provider_quota(self, name: str, *, force: bool = False) -> dict | None:
        """Query read-only provider quota through ProviderNetworkOwner and refresh ModelsScreen."""
        key = (name or "").strip().lower()
        if key == "antigravity":
            loading = getattr(self, "_provider_quota_loading", None)
            if not isinstance(loading, set):
                loading = set()
                self._provider_quota_loading = loading
            loading.add(key)
            self._refresh_open_models_screen_details()
            try:
                quota = await self._refresh_antigravity_quota(report=False)
                at_map = getattr(self, "_provider_quota_at", None)
                if not isinstance(at_map, dict):
                    at_map = {}
                    self._provider_quota_at = at_map
                at_map[key] = _time.monotonic()
                return quota
            finally:
                loading.discard(key)
                self._refresh_open_models_screen_details()

        from isycode.provider_quotas import fetch_deepseek_quota, fetch_openrouter_quota
        loading = getattr(self, "_provider_quota_loading", None)
        if not isinstance(loading, set):
            loading = set()
            self._provider_quota_loading = loading
        loading.add(key)
        self._refresh_open_models_screen_details()
        try:
            provider = Provider(
                name=key,
                model=resolved_chat_model(key),
                api_key=load_provider_key(key) or None,
            )
            if not provider.configured():
                return None
            owner = ProviderNetworkOwner(
                self._workspace_root, WorkspaceAuthority(self._workspace_root))
            if key == "chatgpt":
                from isycode.codex_connector import CodexConnector
                identity = provider.connector_identity

                async def _read_codex_limits():
                    async with CodexConnector(
                            identity["executable"], Path(identity["home"]),
                            executable_sha256=identity["executable_sha256"]) as conn:
                        return await conn.rate_limits()

                snapshot, outcome = await owner.execute(
                    provider,
                    {"operation": "quota.read", "provider": "chatgpt", "model": provider.model},
                    _read_codex_limits,
                )
            elif key == "openrouter":
                snapshot, outcome = await owner.execute(
                    provider,
                    {"operation": "quota.read", "provider": "openrouter", "model": provider.model},
                    lambda: asyncio.to_thread(fetch_openrouter_quota, provider.api_key or "", provider.base_url),
                )
            elif key == "deepseek":
                snapshot, outcome = await owner.execute(
                    provider,
                    {"operation": "quota.read", "provider": "deepseek", "model": provider.model},
                    lambda: asyncio.to_thread(fetch_deepseek_quota, provider.api_key or "", provider.base_url),
                )
            else:
                return None
            at_map = getattr(self, "_provider_quota_at", None)
            if not isinstance(at_map, dict):
                at_map = {}
                self._provider_quota_at = at_map
            at_map[key] = _time.monotonic()
            if outcome.decision != "ALLOW":
                return None
            return snapshot if isinstance(snapshot, dict) else None
        except (OSError, ValueError, ProviderError, WorkspaceAuthorityError):
            return None
        finally:
            loading.discard(key)
            self._refresh_open_models_screen_details()

    def _open_account_slots_menu(self, provider: str | None = None) -> None:
        from isycode.account_slots import (
            PRIMARY_SLOT, active_slot, choose_best_account, list_accounts,
        )
        from isycode.antigravity_connector import format_quota_line
        labels = {
            "antigravity": "Google Antigravity",
            "chatgpt": "ChatGPT (Codex)",
            "claude": "Claude (Claude Code)",
            "grok": "xAI Grok",
        }
        if not provider:
            entries = []
            for key, title in labels.items():
                cur = active_slot(key)
                accts = list_accounts(key)
                entries.append(self._entry(
                    f"{title}  ·  [{cur}] ({len(accts)})",
                    "account_slots_open", key,
                    tr("Switch active subscription or add isolated accounts for {provider}.", provider=title),
                    translate=False,
                ))
            self._render_menu("account_slots", "Subscription accounts · choose provider", entries)
            return
        prov = "grok" if provider == "xai" else provider
        title = labels.get(prov, prov)
        accounts = list_accounts(prov)
        cur = active_slot(prov)
        model_name = resolved_chat_model("antigravity") if prov == "antigravity" else ""
        entries = []
        for acct in accounts:
            slot = acct["slot"]
            mark = "*" if acct["active"] else " "
            state_txt = tr("signed in") if acct.get("authenticated") else tr("pending sign-in")
            extra_parts = [p for p in (acct.get("plan"), acct.get("email")) if p]
            if prov == "antigravity" and isinstance(acct.get("quota"), dict) and acct["quota"].get("ok"):
                qline = format_quota_line(acct["quota"], model_name)
                if qline:
                    extra_parts.append(qline)
            detail = " · ".join([state_txt, *extra_parts])
            entries.append(self._entry(
                f"{mark}  [{slot}]  ·  {state_txt}",
                "account_slot_select", f"{prov}:{slot}",
                detail,
                translate=False,
            ))
        if prov == "antigravity":
            best = choose_best_account("antigravity", cur, model_name=model_name)
            if best:
                entries.append(self._entry(
                    tr("Switch to best quota account [{target}]", target=best),
                    "account_slot_switch_best", f"antigravity:{best}",
                    tr("Selects the authenticated slot with the highest remaining quota for the current model."),
                    translate=False,
                ))
        entries.append(self._entry(
            tr("+ Add new {provider} account (browser)…", provider=title),
            "account_slot_add", prov,
            tr("Creates a new isolated account slot and starts provider browser sign-in."),
            translate=False,
        ))
        if prov in {"chatgpt", "grok"}:
            entries.append(self._entry(
                tr("+ Add new {provider} account (device code)…", provider=title),
                "account_slot_add_device", prov,
                tr("Creates a new isolated account slot and starts headless device-code sign-in."),
                translate=False,
            ))
        for acct in accounts:
            slot = acct["slot"]
            if slot == PRIMARY_SLOT:
                continue
            entries.append(self._entry(
                tr("Remove isolated account [{slot}]…", slot=slot),
                "account_slot_remove", f"{prov}:{slot}",
                tr("Deletes only this slot's isolated local state after confirmation. Primary is untouched."),
                translate=False,
            ))
        self._render_menu("account_slots", f"{title} · accounts", entries)

    async def _add_account_slot_flow(self, provider: str, *, method: str = "browser") -> None:
        from isycode.account_slots import add_account_slot, next_suggested_slot, validate_slot_name
        from isycode.provider_auth_screens import AccountSlotScreen
        labels = {"antigravity": "Google Antigravity", "chatgpt": "ChatGPT", "claude": "Claude", "grok": "xAI Grok"}
        suggested = next_suggested_slot(provider)
        raw = await self._await_screen(AccountSlotScreen(labels.get(provider, provider), suggested=suggested))
        if not raw or not raw.strip():
            return
        try:
            slot = validate_slot_name(raw)
            add_account_slot(provider, slot)
        except ValueError as exc:
            self._append("  " + tr("Could not add account slot · {reason}", reason=str(exc)), YELLOW)
            return
        self._append("  " + tr("Created isolated {provider} account slot [{slot}]. Starting sign-in…",
                               provider=labels.get(provider, provider), slot=slot), MUTED)
        if provider == "antigravity":
            await self._connect_antigravity(slot=slot)
        elif provider == "claude":
            await self._connect_claude(slot=slot)
        elif provider == "chatgpt":
            await self._connect_chatgpt(method, slot=slot)
        elif provider == "grok":
            await self._connect_xai_login(method, slot=slot)

    async def _select_account_slot(self, provider: str, slot: str) -> None:
        from isycode.account_slots import list_accounts, set_active_slot
        try:
            chosen = set_active_slot(provider, slot)
        except ValueError as exc:
            self._append("  " + tr("Could not switch account · {reason}", reason=str(exc)), YELLOW)
            return
        acct = next((a for a in list_accounts(provider) if a["slot"] == chosen), None)
        if provider == "antigravity":
            saved_q = acct.get("quota") if isinstance(acct, dict) else None
            self._antigravity_quota = saved_q if isinstance(saved_q, dict) and saved_q.get("ok") else None
            self._antigravity_quota_at = 0.0
            self._refresh_usage()
        self._append("  " + tr("Active {provider} account switched to [{slot}].",
                               provider=provider, slot=chosen), GREEN)
        if provider == "antigravity":
            if acct and acct.get("authenticated"):
                self.run_worker(self._refresh_antigravity_quota(report=False),
                                group="antigravity-quota", exclusive=True)
            else:
                self._append("  " + tr("Slot [{slot}] is not signed in yet. Use /providers or /accounts to sign in.",
                                       slot=chosen), MUTED)
        elif provider == "grok":
            from isycode.grok_session import status as grok_status
            if grok_status(chosen) != "signed-in":
                self._append("  " + tr("Slot [{slot}] has no live Grok sign-in yet.", slot=chosen), MUTED)

    async def _remove_account_slot_flow(self, provider: str, slot: str) -> None:
        from isycode.account_slots import remove_account_slot
        if not await self._await_screen(ConfirmScreen(
                tr("Remove isolated account [{slot}]?", slot=slot),
                tr("Removes local isolated credentials and metadata for {provider} slot [{slot}]. Other accounts and your primary account remain untouched.",
                   provider=provider, slot=slot),
                tr("Remove account"))):
            return
        ok, msg = remove_account_slot(provider, slot, confirmed=True)
        self._append("  " + msg, GREEN if ok else YELLOW)
        if provider == "antigravity":
            self._antigravity_quota = None
            self._antigravity_quota_at = 0.0
            self._refresh_usage()

    def _open_credentials_menu(self) -> None:
        selected = selected_provider_name()
        entries = []
        # Every provider that takes a key, the selected one first: a key can be
        # added before the provider is chosen, which is how a new machine starts.
        keyed = [key for _, key, _, _ in PROVIDER_SCREEN
                 if key in PRESETS and PRESETS[key].get("key_required", True)
                 and PRESETS[key].get("api") not in {"codex", "antigravity"}]
        keyed.sort(key=lambda key: key != selected)
        for service in keyed:
            state = provider_credential_state(service)
            status = tr("key needed") if state in {"missing", "unavailable"} else tr("key available")
            entries.append(self._entry(
                tr("{name} · {status} · add or replace",
                   name=self._credential_label(service), status=status),
                "credential_add", service,
                tr("Opens the key dialog with the page where {name} keys are created. "
                   "Saved in your OS keyring for your user; never in the project or logs.",
                   name=self._credential_label(service)),
                translate=False))
        entries.append(self._entry("Add an ISyCo Gateway key · asks first", "credential_add",
                                   GATEWAY_SERVICE))
        try:
            credentials = CredentialVault().list_metadata()
        except Exception:
            credentials = []
            entries.append(self._entry(
                "Credential vault unavailable", "info", "",
                "Check the user-private state directory and permissions."))
        try:
            grants = WorkspaceAuthority(self._workspace_root).effective_policy().get("grants", {})
        except (WorkspaceAuthorityError, OSError, ValueError):
            grants = {}
        use_grant = grants.get("credentials.use", {})
        for service in sorted({item["service"] for item in credentials if not item["revoked"]}):
            if not displayed_on("credentials.use", use_grant,
                                service in use_grant.get("targets", [])):
                entries.append(self._entry(
                    tr("Allow using the saved {name} key here · asks first",
                       name=self._credential_label(service)),
                    "credential_use_grant", service,
                    tr("Each use is decided and recorded in this workspace's action journal."),
                    translate=False))
        for item in credentials:
            if item["revoked"]:
                entries.append(self._entry(
                    tr("{name}  ·  {service}  ·  removed",
                       name=item['name'], service=item['service']),
                    "credential_info", item["id"],
                    tr("Purpose: {purpose}", purpose=item['purpose']),
                    translate=False))
            else:
                entries.append(self._entry(
                    tr("{name}  ·  {service}  ·  saved · value hidden · select to remove",
                       name=item['name'], service=item['service']),
                    "credential_revoke", item["id"],
                    tr("Purpose: {purpose}", purpose=item['purpose']),
                    translate=False))
        self._render_menu("named_credentials", "Settings · API keys", entries)

    def _open_scoped_models(self, name: str) -> None:
        """Step two of provider → model → reasoning. Nothing is applied yet."""
        self._models_scope = name
        self._render_menu("branch", "Models", self._branch_entries("models"))
        self._maybe_refresh_provider_quota(name)

    def _step_reasoning(self, direction: int) -> None:
        from isycode.reasoning_options import reasoning_levels, effective_reasoning, select_reasoning
        name = selected_provider_name()
        model = resolved_chat_model(name)
        order = {"none": 0, "off": 0, "minimal": 1, "on": 1, "low": 2, "medium": 3, "high": 4, "xhigh": 5, "max": 6}
        levels = tuple(sorted(reasoning_levels(name, model), key=order.__getitem__))
        if not levels:
            self.notify(tr("This model does not expose adjustable reasoning levels"), severity="warning")
            return
        current = effective_reasoning(name, model, PRESETS.get(name, {}).get("reasoning_effort"))
        index = levels.index(current) if current in levels else (-1 if direction > 0 else len(levels))
        selected = levels[max(0, min(len(levels) - 1, index + direction))]
        select_reasoning(name, model, selected)
        self._paint_idea_box()
        self.notify(tr("Reasoning · {capitalize}{value}", capitalize=selected.capitalize(), value=" " + tr("· next request") if self._loop_task and not self._loop_task.done() else ""))

    def action_increase_reasoning(self) -> None:
        self._step_reasoning(1)

    def action_decrease_reasoning(self) -> None:
        self._step_reasoning(-1)

    def _open_reasoning_menu(self, name: str | None = None, model: str | None = None) -> None:
        from isycode.reasoning_options import reasoning_levels
        name = name or selected_provider_name()
        model = model or resolved_chat_model(name)
        levels = reasoning_levels(name, model)
        detail = ("Use the provider's default reasoning behavior." if levels else
                  "This provider/model does not publish supported levels in the loaded catalog. Keep its default.")
        entries = [self._entry("Default · provider decides", "reasoning_select", f"{name}|{model}|default", detail)]
        descriptions = {"off": "Disable thinking for this model.", "on": "Enable thinking for this model.",
                        "none": "No reasoning effort. Supported by this chat/tool transport.",
                        "low": "Lower reasoning effort.", "medium": "Medium reasoning effort.",
                        "high": "Higher reasoning effort.", "xhigh": "Extra high reasoning effort.",
                        "max": "Maximum reasoning effort.", "minimal": "Minimal reasoning effort."}
        entries.extend(self._entry(level.capitalize(), "reasoning_select", f"{name}|{model}|{level}",
                                   descriptions[level]) for level in levels)
        from isycode.model_presentation import model_display_name
        self._render_menu("reasoning",
                          tr("Reasoning · {model}", model=model_display_name(model)), entries)

    async def _fetch_account_models(self, name: str | None = None) -> list[dict]:
        """Fetch live models for one provider, update cached catalog, and return rows."""
        name = name or selected_provider_name()
        try:
            provider = Provider(
                name=name, model=resolved_chat_model(name),
                api_key=load_provider_key(name) or None)
            if not provider.configured():
                rows = [self._entry(
                    tr("Configure {env} before listing account models.",
                       env=provider.key_env),
                    "info", translate=False)]
            else:
                owner = ProviderNetworkOwner(
                    self._workspace_root, WorkspaceAuthority(self._workspace_root))
                models, result = await owner.execute(
                    provider, {"operation": "models.list", "provider": name,
                              "model": provider.model},
                    lambda: asyncio.to_thread(provider.models))
                if result.decision != "ALLOW" or not isinstance(models, list):
                    self._account_model_denied = name
                    rows = [self._entry(
                        tr("Provider model request {decision}.",
                           decision=result.decision.lower()),
                        "info", "",
                        result.reason or tr("Grant this provider host in Settings → Authority & Security."),
                        translate=False)]
                elif not models:
                    rows = [self._entry("The provider returned an empty model catalog.", "info")]
                else:
                    rows = []
                    for label, model_id in featured_models(models):
                        if model_id:
                            rows.append(self._entry(
                                f"★ {label} · {model_id}"
                                f"{'  ◂ current' if model_id == provider.model else ''}",
                                "model", f"{name}|{model_id}",
                                tr("Featured model, found in this account's {label} catalog.", label=provider.label)))
                        else:
                            rows.append(self._entry(
                                tr("★ {label} · not in this account's catalog", label=label), "info", "",
                                tr("{label} did not list a model matching {label2}; it may not be offered here yet.", label=provider.label, label2=label)))
                    from isycode.model_presentation import model_family, OTHER_FAMILY
                    families: dict[str, list[str]] = {}
                    for model_id in models:
                        families.setdefault(model_family(model_id), []).append(model_id)
                    family_variants = getattr(self, "_account_family_variants", {})
                    ordered = [family for family in families if family != OTHER_FAMILY]
                    if OTHER_FAMILY in families:
                        ordered.append(OTHER_FAMILY)
                    for family in ordered:
                        ids = families[family]
                        if len(ids) == 1:
                            model_id = ids[0]
                            rows.append(self._entry(
                                f"{model_id}{'  ◂ current' if model_id == provider.model else ''}",
                                "model", f"{name}|{model_id}"))
                            continue
                        variants = [self._entry(
                            f"{model_id}{'  ◂ current' if model_id == provider.model else ''}",
                            "model", f"{name}|{model_id}") for model_id in ids]
                        family_variants[(name, family)] = variants
                        rows.append(self._entry(
                            tr("▸ {family} · {count} models",
                               family=family, count=len(ids)),
                            "model_family", f"{name}|{family}",
                            tr("Open this family's variants."),
                            translate=False))
                    self._account_family_variants = family_variants
        except ProviderError as error:
            rows = [self._entry(self._provider_failure(error, "Model catalog"), "info")]
        except ConfigurationError:
            rows = [self._entry("Provider credential configuration could not be loaded.", "info")]
        except Exception as error:
            rows = [self._entry(
                tr("Model catalog unavailable ({error}); current selection is unchanged.",
                   error=type(error).__name__),
                "info", translate=False)]
        if models_available := [row for row in rows if row["kind"] in {"model", "model_family"}]:
            catalogs = getattr(self, "_account_model_catalogs", {})
            catalogs[name] = models_available
            self._account_model_catalogs = catalogs
        self._account_models_loading = False
        self._account_model_status = rows[0]["label"] if not models_available else "Account catalog loaded · choose a concrete model"
        return rows

    async def _load_account_models(self, name: str | None = None) -> None:
        """Opening Models requests the active catalog through its existing owner."""
        await self._fetch_account_models(name)
        if self._menu_mode == "model_account" or (self._menu_mode == "branch" and self._menu_title == "Models"):
            self._render_menu("branch", "Models", self._branch_entries("models"))

    def _model_button_label(self) -> str:
        try:
            name = selected_provider_name()
            model = resolved_chat_model(name)
            from isycode.model_presentation import model_display_name
            from isycode.tui_theme import _fit_cells
            term_width = getattr(getattr(self, "size", None), "width", 0) or 100
            rail_open = False
            try:
                rail_open = bool(self.query_one(SidePanel).display)
            except (NoMatches, Exception):
                pass
            main_width = term_width - (40 if rail_open and term_width >= 100 else 0)
            budget = 24 if main_width >= 110 else (16 if main_width >= 90 else 8)
            return f"{_fit_cells(model_display_name(model), budget)} ▾"
        except (ConfigurationError, ProviderError):
            return "Model ▾"

    def _refresh_model_button(self) -> None:
        if not self.is_mounted:
            return
        try:
            self.query_one("#model-button", Button).label = self._model_button_label()
        except NoMatches:
            return
        self._update_model_button_visibility()

    def _update_model_button_visibility(self) -> None:
        """Keep the bar inside the composer by measuring it. The model yields
        first (the idea box title names it), then GUS (/gus still opens it),
        then the mode chip (the rail identity line and Settings → Authority
        name the mode)."""
        try:
            bar = self.query_one("#command-bar")
            model = self.query_one("#model-button", Button)
            mode = self.query_one("#mode-button", Button)
            gus = self.query_one("#gus-button", Button)
            rail = self.query_one(SidePanel)
        except NoMatches:
            return
        try:
            shells = self.query_one("#shells-button", Button)
        except NoMatches:
            shells = None
        # Predict from the rail's set width so a toggle hides buttons before the
        # next layout pass: the bar spans the main column minus its padding.
        rail_width = rail.styles.width
        rail_cells = int(rail_width.value) if rail.display and rail_width is not None and rail_width.is_cells else 0
        width = self.size.width - rail_cells - 2

        def cells(button: Button) -> int:
            return cell_len(str(button.label)) + 4      # padding and frame cells of a bar button

        fixed = 5 + sum(cells(button) for button in bar.query(Button)
                        if button.display and button.id not in
                        {"model-button", "mode-button", "gus-button", "settings-button", "shells-button"})
        shells_cells = 0
        if shells is not None:
            offered = bool(self._background_shell_jobs())
            shells_cells = cells(shells) if offered else 0
            shells.display = offered and fixed + shells_cells <= width
            if not shells.display:
                shells_cells = 0
        fixed += shells_cells
        mode_cells = cells(mode)
        mode.display = fixed + mode_cells <= width
        gus.display = (getattr(self, "_gus_offered", False) and mode.display
                       and fixed + mode_cells + cells(gus) <= width)
        used = fixed + mode_cells + (cells(gus) if gus.display else 0)
        model.display = mode.display and used + min(cells(model), 28) <= width

    @staticmethod
    def _window_label(window: int | None) -> str:
        if window is None:
            return tr("window unknown")
        if window >= 1_000_000:
            return f"{window / 1_000_000:g}M"
        return f"{window // 1000}k"

    def _gus_slot_label(self) -> str:
        slot = gus_slot.gus_model()
        if slot is None:
            return tr("not set")
        return f"{PRESETS[slot['provider']]['label']} / {slot['model']}"

    def _gus_provider_rows(self) -> list[dict[str, str]]:
        """Shared provider rows for both Settings → GUS model and GUS's in-dialog switcher."""
        rows: list[dict[str, str]] = []
        for section, key, label, blurb in gus_slot.gus_provider_catalog():
            state = gus_slot.provider_credential_state(key)
            _, status = self._provider_credential_status(key, state=state)
            ready_mark = "✓ " if state in gus_slot.READY_CREDENTIALS else "  "
            detail = f"{tr(blurb)}. {status}." if blurb else status
            rows.append({
                "section": section,
                "key": key,
                "label": f"{ready_mark}{label}  ·  {status}",
                "detail": detail,
            })
        return rows

    def _open_gus_slot_menu(self) -> None:
        """Settings → GUS model: same provider catalog as chat, sharing API keys and subscriptions."""
        entries = [self._entry(
            tr("Current · {model}", model=self._gus_slot_label()), "info", "",
            "GUS never falls back to the chat model. It needs tool calls and a window of 32k tokens or more.")]
        group = ""
        for row in self._gus_provider_rows():
            if row["section"] != group:
                group = row["section"]
                entries.append(self._entry("Popular" if group == "popular" else "Providers", "section"))
            entries.append(self._entry(
                row["label"],
                "gus_slot_provider", row["key"],
                row["detail"],
                translate=False))
        if self._menu_mode != "gus_slot":
            self._menu_stack.append((self._menu_mode, self._menu_title, self._menu_entries))
        self._render_menu("gus_slot", tr("GUS model"), entries)

    def _open_gus_model_picker(self, provider: str) -> None:
        """Open the full scoped ModelsScreen picker for GUS (with refresh & + Add)."""
        self._models_scope = provider
        self._models_target = "gus"
        self._render_menu("branch", "Models", self._branch_entries("models"))

    def _open_gus_provider(self, provider: str) -> None:
        """Open GUS models directly when credentials are ready, or share-connect a key first."""
        state = gus_slot.provider_credential_state(provider)
        if state in {"missing", "unavailable"}:
            self._close_menu()
            self.run_worker(
                self._connect_provider_key(provider, then_models=True, for_gus=True),
                exclusive=True, group="credentials")
            return
        if state == "saved" and not self._saved_key_usable(provider):
            self._close_menu()
            self.run_worker(
                self._use_saved_key_then_models(provider, for_gus=True),
                exclusive=True, group="credentials")
            return
        self._open_gus_model_picker(provider)

    def _open_gus_models_menu(self, provider: str) -> None:
        live_rows = getattr(self, "_account_model_catalogs", {}).get(provider) or []
        live_ids = [
            row["value"].split("|", 1)[1]
            for row in live_rows
            if isinstance(row, dict) and row.get("kind") == "model" and "|" in str(row.get("value", ""))
        ]
        model_ids = list(dict.fromkeys([*gus_slot.gus_model_choices(provider), *live_ids]))
        entries = []
        for model in model_ids:
            check = gus_slot.check_gus_model(provider, model)
            label = f"{model} · {self._window_label(check.window)}"
            entries.append(self._entry(
                label, "gus_slot_model" if check.allowed else "info", f"{provider}\n{model}",
                tr(check.reason) if check.reason else (
                    tr("Window unknown: GUS plans for 32k until the real window is known.")
                    if check.window is None else ""),
                translate=False))
        if not entries:
            entries.append(self._entry(
                "No models listed for this provider", "info", "",
                "Type a model id for it in Providers & models first."))
        self._menu_stack.append((self._menu_mode, self._menu_title, self._menu_entries))
        self._render_menu("gus_models", tr("GUS model · {provider}", provider=PRESETS[provider]["label"]), entries)

    def _choose_gus_model(self, value: str) -> None:
        provider, _, model = value.partition("\n")
        try:
            check = gus_slot.save_gus_model(provider, model)
        except (gus_slot.GusSlotError, ValueError, OSError) as exc:
            reason = str(exc) if isinstance(exc, gus_slot.GusSlotError) else type(exc).__name__
            self._set_activity(tr("GUS model not saved · {reason}", reason=tr(reason)), RED)
            return
        note = (tr("GUS model · {model} · window unknown, planned as 32k", model=model)
                if check.window is None else tr("GUS model · {model}", model=model))
        self._set_activity(note, GREEN if check.window is not None else YELLOW)
        self._menu_stack = []
        self._open_settings_menu()

    def _select_provider(self, name: str, model: str | None = None) -> bool:
        """Select a provider; True when it can be used now, False when it needs a key."""
        current = selected_provider_name()
        try:
            explicit = model.strip() if isinstance(model, str) else ""
            target_model = explicit or resolved_chat_model(name)
            provider = Provider(
                name=name, model=target_model,
                api_key=load_provider_key(name) or None)
        except (ProviderError, ConfigurationError):
            self._set_activity(tr("{name} configuration unavailable", name=name), RED)
            self._close_menu()
            return False
        os.environ["ISYCODE_PROVIDER"] = name
        os.environ["ISYCODE_MODEL"] = provider.model
        try:
            save_provider_selection(name, provider.model)
        except (OSError, ValueError):
            self._append("  " + tr("Provider is selected for this run; private preference could not be saved."), YELLOW)
        # Keep the optional legacy planner provider separate when the native
        # ISyCode-only preset is not supported by that adapter.
        if isymotron_provider_available(name):
            os.environ["ISYMOTRON_PROVIDER"] = name
            os.environ["ISYMOTRON_MODEL"] = provider.model
        elif name in {"groq", "openrouter"}:
            self._append(
                "  " + tr("This provider is configured for ISyCode chat; the optional IsyMotron planner keeps its own provider until its adapter supports it."),
                MUTED)
        if current != name:
            self._clear_pending_plan()
        self._paint_idea_box()
        self._refresh_model_button()
        ctx_file = self._session_context_file()
        if ctx_file.has_entries() or self._history:
            ctx_file.append_model_switch(name, provider.model)
            self._session_context_initialized = True
            self._session_context_digest = ctx_file.file_digest()
        interrupted = getattr(self._active_lane(), "interrupted_turn", None)
        if interrupted is not None and getattr(interrupted, "compact_resume_text", ""):
            from isycode.turn_resume import append_compact_resume_note
            append_compact_resume_note(
                interrupted,
                f"[Model switched] -> {name}/{provider.model}",
                text_path=ctx_file.resume_text_path,
            )
        if provider.configured():
            self._append("  " + tr("Selected for this session · {model_display_label}", model_display_label=self._model_display_label(name, provider.model)), GREEN)
            self._close_menu()
            return True
        self._close_menu()
        if saved_secret_exists(name):
            self.run_worker(self._grant_key_use(name), exclusive=True, group="credentials")
            return False
        self.run_worker(self._connect_provider_key(name, then_models=False), exclusive=True,
                        group="credentials")
        return False

    @staticmethod
    def _credential_label(service: str) -> str:
        if service == GATEWAY_SERVICE:
            return "ISyCo Gateway"
        return str(PRESETS.get(service, {}).get("label", service))

    def _open_key_entry(self, service: str) -> None:
        """Ask for the key in the provider key dialog; nothing is stored until Save."""
        self._close_menu()
        self.run_worker(self._connect_provider_key(service, then_models=False), exclusive=True,
                        group="credentials")

    def _open_inline_key_entry(self, service: str) -> None:
        """Show the masked key field; nothing is read or stored until Save."""
        self._provider_key_target = service
        self.query_one("#action-menu", Vertical).display = True
        self.query_one("#action-list", OptionList).display = False
        self.query_one("#action-detail", Static).display = False
        self.query_one("#action-search", Input).display = False
        self.query_one("#key-entry-label", Static).update(
            tr("API key for {credential_label} · saved in your OS keyring for your user, never in this project or its logs. Saving asks you to confirm.", credential_label=self._credential_label(service)))
        self.query_one("#key-entry", Vertical).display = True
        key_input = self.query_one("#provider-key-input", Input)
        key_input.value = ""
        key_input.focus()

    def _save_provider_key(self) -> None:
        key_input = self.query_one("#provider-key-input", Input)
        secret, key_input.value = key_input.value, ""
        service, self._provider_key_target = self._provider_key_target, ""
        self._close_menu()
        if not service or not secret.strip():
            self._append("  " + tr("No API key was entered; nothing was saved."), MUTED)
            return
        self.run_worker(self._save_key_flow(service, secret), exclusive=True, group="credentials")

    async def _ensure_credential_grant(self, owner: CredentialOwner, service: str) -> bool:
        """Per-service grant for saving and removing keys; asked once, then remembered."""
        grants = owner.authority.effective_policy().get("grants", {})
        actions = ("credentials.add", "credentials.use", "credentials.revoke")
        if all(displayed_on(action, grants.get(action, {}),
                            service in grants.get(action, {}).get("targets", []))
               for action in actions):
            return True
        label = self._credential_label(service)
        if not await self._await_screen(ConfirmScreen(
                tr("Allow managing {label} API keys?", label=label),
                tr("ISyCode may save, use and remove {label} API keys in your operating-system keyring. Keys are stored for your user (every workspace), never in the project, the action journal or chat history. Each use is recorded in this workspace's journal; each save and each removal still asks you first.", label=label),
                "Allow")):
            return False
        for action in actions:
            targets = set(grants.get(action, {}).get("targets", [])) | {service}
            owner.authority.set_grant(action, enabled=True, targets=sorted(targets))
        return True

    async def _save_key_flow(self, service: str, secret: str, *, select_chat: bool = True) -> bool:
        label = self._credential_label(service)
        try:
            owner = CredentialOwner(self._workspace_root, WorkspaceAuthority(self._workspace_root),
                                    self._action_approvals)
        except (CredentialVaultError, WorkspaceAuthorityError, OSError, ValueError):
            env = PRESETS.get(service, {}).get("key_env", "the provider's API key variable")
            self._append("  " + tr("No secure OS keyring is available here; nothing was saved. Set {env} in your environment instead.", env=env), YELLOW)
            return False
        try:
            if not await self._ensure_credential_grant(owner, service):
                self._append("  " + tr("API key not saved; permission was not granted."), MUTED)
                return False
            request = owner.add_request(
                service, f"{label} key",
                "ISyCo Gateway access" if service == GATEWAY_SERVICE else "ISyCode chat")
        except (WorkspaceAuthorityError, OSError, ValueError) as exc:
            self._append("  " + tr("API key not saved ({name}).", name=type(exc).__name__), RED)
            return False
        if not await self._await_screen(ConfirmScreen(
                tr("Save the {label} API key?", label=label),
                tr("The key you pasted will be saved in your OS keyring for {label}. The newest saved key for a service is the one ISyCode uses.", label=label), "Save key")):
            self._append("  " + tr("API key not saved; the pasted value was discarded."), MUTED)
            return False
        approval = self._action_approvals.issue(request, ttl_seconds=60)
        outcome = await asyncio.to_thread(owner.add, request, secret, approval)
        if outcome.decision != "ALLOW":
            self._append("  " + tr("API key not saved · {value}", value=outcome.reason[:180]), YELLOW)
            return False
        self._append("  " + tr("{label} API key saved · receipt {receipt_id}", label=label, receipt_id=outcome.receipt.receipt_id), GREEN)
        if select_chat and service in PRESETS:
            self._select_provider(service)
        return True

    async def _grant_key_use(self, service: str) -> bool:
        try:
            owner = CredentialOwner(self._workspace_root, WorkspaceAuthority(self._workspace_root),
                                    self._action_approvals)
            granted = await self._ensure_credential_grant(owner, service)
        except (CredentialVaultError, WorkspaceAuthorityError, OSError, ValueError) as exc:
            self._append("  " + tr("Permission not changed ({name}).", name=type(exc).__name__), YELLOW)
            return False
        label = self._credential_label(service)
        self._append(f"  The saved {label} key can be used in this workspace." if granted
                     else "  Permission not granted; the saved key stays unused here.",
                     GREEN if granted else MUTED)
        return granted

    async def _revoke_key_flow(self, key_id: str) -> None:
        try:
            owner = CredentialOwner(self._workspace_root, WorkspaceAuthority(self._workspace_root),
                                    self._action_approvals)
            request = owner.revoke_request(key_id)
            service = request.parameters["service"]
            if not await self._ensure_credential_grant(owner, service):
                self._append("  " + tr("API key not removed; permission was not granted."), MUTED)
                return
        except (CredentialVaultError, WorkspaceAuthorityError, OSError, ValueError) as exc:
            self._append("  " + tr("API key cannot be removed ({name}).", name=type(exc).__name__), YELLOW)
            return
        label = self._credential_label(service)
        if not await self._await_screen(ConfirmScreen(
                tr("Remove this {label} API key?", label=label),
                "The key is deleted from your OS keyring. ISyCode then uses an older saved key "
                "or an environment variable for this service, if any.", "Remove key")):
            self._append("  " + tr("API key kept."), MUTED)
            return
        approval = self._action_approvals.issue(request, ttl_seconds=60)
        outcome = await asyncio.to_thread(owner.revoke, request, approval)
        self._append(f"  {label} API key removed." if outcome.decision == "ALLOW"
                     else f"  API key not removed · {outcome.reason[:180]}",
                     GREEN if outcome.decision == "ALLOW" else YELLOW)

    async def _check_model(self) -> None:
        """Eager model check: is the configured provider ready?"""
        try:
            provider_name = selected_provider_name()
            provider = Provider(
                name=provider_name,
                model=resolved_chat_model(provider_name),
                api_key=load_provider_key(provider_name) or None)
            ready = self._model_display_label(provider.name, provider.model)
            if provider.configured():
                self._model_line = ready + "  ·  " + tr("Ready")
                self._model_line_style = GREEN
            else:
                self._model_line = f"{provider.label} needs {provider.key_env}"
                self._model_line_style = YELLOW
            self._paint_idle()
            self._paint_idea_box()
            if not self._idle_mounted():
                self._append("  " + tr("Model: {model_line}", model_line=self._model_line), self._model_line_style)
        except ConfigurationError as e:
            self._append("  " + tr("Model: {e}", e=e), YELLOW)
        except Exception as e:
            self._append("  " + tr("Model: configuration error ({name}).", name=type(e).__name__), RED)

    def _menu_provider_unwired(self, entry: dict[str, str | bool]) -> None:
        value = entry["value"]
        self._blocked_notice(
            "No transport",
            f"{value} is on the list. ISyCode has no transport for it yet, so nothing was contacted.")
        return

    def _menu_custom_openai(self, entry: dict[str, str | bool]) -> None:
        self._close_menu()
        self.run_worker(self._add_custom_openai_provider(), exclusive=True,
                        group="credentials")

    async def _add_custom_openai_provider(self) -> None:
        """Ask name, endpoint and key; register the OpenAI-compatible provider."""
        from isycode.tui_screens_grants import CustomOpenAIProviderScreen
        keyring = keyring_available()
        result = await self._await_screen(CustomOpenAIProviderScreen())
        if not result:
            self._append("  " + tr("No provider was added; nothing was saved."), MUTED)
            return
        try:
            service = register_custom_provider(result["name"], result["base_url"])
        except (OSError, ValueError) as exc:
            self._append("  " + tr("Custom provider not added · {reason}",
                                    reason=str(exc)), RED)
            return
        label = PRESETS[service]["label"]
        if keyring:
            saved = await self._save_key_flow(service, result["secret"], select_chat=False)
            if not saved:
                remove_custom_provider(service)
                return
        else:
            use_session_key(service, result["secret"])
            self._append("  " + tr("{name} key kept in memory for this session only; nothing was saved.",
                                   name=label), GREEN)
        self._append("  " + tr("Added {label} · OpenAI-compatible endpoint {url}",
                                label=label, url=result["base_url"]), GREEN)
        self._select_provider(service)
        self._open_scoped_models(service)

    def _menu_provider(self, entry: dict[str, str | bool]) -> None:
        value = entry["value"]
        active = selected_provider_name()
        if value == "chatgpt" or (value == "openai" and active == "chatgpt"):
            self._select_provider("chatgpt")
            self._open_scoped_models("chatgpt")
            return
        if value in {"openai", "chatgpt"}:
            self._open_auth_methods()
            return
        if value == "antigravity":
            if active == "antigravity":
                self._open_scoped_models("antigravity")
                self.run_worker(self._refresh_antigravity_quota(report=False),
                                group="antigravity-quota", exclusive=True)
                return
            self._open_antigravity_auth_methods()
            return
        if value == "claude":
            if active == "claude":
                self._open_scoped_models("claude")
                return
            self._open_claude_auth_methods()
            return
        if value == "xai":
            if active == "xai":
                self._open_models_with_key("xai")
                return
            self._open_xai_auth_methods()
            return
        self._open_models_with_key(value)
        return

    def _open_models_with_key(self, name: str) -> None:
        """Provider → key → models: the model list needs a usable key first."""
        state = provider_credential_state(name)
        if state in {"missing", "unavailable"}:
            self._close_menu()
            self.run_worker(self._connect_provider_key(name), exclusive=True, group="credentials")
            return
        if state == "saved" and not self._saved_key_usable(name):
            self._close_menu()
            self.run_worker(self._use_saved_key_then_models(name), exclusive=True,
                            group="credentials")
            return
        self._open_scoped_models(name)

    def _saved_key_usable(self, service: str) -> bool:
        try:
            grants = WorkspaceAuthority(self._workspace_root).effective_policy().get("grants", {})
        except (WorkspaceAuthorityError, OSError, ValueError):
            return False
        use = grants.get("credentials.use", {})
        return displayed_on("credentials.use", use, service in use.get("targets", []))

    async def _connect_provider_key(
        self,
        service: str,
        *,
        then_models: bool = True,
        for_gus: bool = False,
    ) -> None:
        """Explain where the key comes from, take it, save it through the owner."""
        preset = PRESETS.get(service, {})
        keyring = keyring_available()
        secret = await self._await_screen(ProviderKeyScreen(
            self._credential_label(service), url=KEY_PAGES.get(service, ""),
            note=KEY_NOTES.get(service, ""), env=preset.get("key_env", ""), keyring=keyring))
        if not secret:
            self._append("  " + tr("No API key was entered; nothing was saved."), MUTED)
            return
        if keyring:
            usable = (await self._save_key_flow(service, secret, select_chat=False)
                      if for_gus else await self._save_key_flow(service, secret))
        elif service in PRESETS:
            use_session_key(service, secret)
            self._append("  " + tr("{name} key kept in memory for this session only; nothing was saved.",
                                   name=self._credential_label(service)), GREEN)
            usable = True if for_gus else self._select_provider(service)
        else:
            self._append("  " + tr("No secure OS keyring is available here; nothing was saved."), YELLOW)
            usable = False
        if usable and then_models and service in PRESETS:
            if for_gus:
                self._open_gus_model_picker(service)
            else:
                self._open_scoped_models(service)

    async def _use_saved_key_then_models(self, service: str, *, for_gus: bool = False) -> None:
        if await self._grant_key_use(service):
            if for_gus:
                self._open_gus_model_picker(service)
            else:
                self._open_scoped_models(service)

    def _menu_provider_auth_methods(self, entry: dict[str, str | bool]) -> None:
        self._open_auth_methods()
        return

    def _menu_xai_api_key(self, entry: dict[str, str | bool]) -> None:
        from isycode.grok_session import set_xai_auth_mode
        set_xai_auth_mode("api_key")
        self._open_models_with_key("xai")
        return

    def _menu_xai_session(self, entry: dict[str, str | bool]) -> None:
        self._close_menu()
        self.run_worker(self._use_grok_sign_in(), group="provider-login", exclusive=True)
        return

    def _menu_xai_device(self, entry: dict[str, str | bool]) -> None:
        kind = entry["kind"]
        self._close_menu()
        self.run_worker(self._connect_xai_login("device" if kind == "xai_device" else "browser"),
                        group="provider-login", exclusive=True)
        return

    def _menu_auth_api_key(self, entry: dict[str, str | bool]) -> None:
        self._open_models_with_key("openai")
        return

    def _menu_auth_browser(self, entry: dict[str, str | bool]) -> None:
        kind = entry["kind"]
        self._close_menu()
        self.run_worker(self._connect_chatgpt("browser" if kind == "auth_browser" else "device", logout=kind == "auth_logout"), group="provider-login", exclusive=True)
        return

    def _menu_auth_saved(self, entry: dict[str, str | bool]) -> None:
        self._select_provider("chatgpt")
        self._open_scoped_models("chatgpt")
        return

    def _menu_antigravity_auth_methods(self, entry: dict[str, str | bool]) -> None:
        self._open_antigravity_auth_methods()
        return

    def _menu_antigravity_auth_browser(self, entry: dict[str, str | bool]) -> None:
        kind = entry["kind"]
        self._close_menu()
        self.run_worker(self._connect_antigravity(logout=kind == "antigravity_auth_logout"),
                        group="provider-login", exclusive=True)
        return

    def _menu_claude_auth_methods(self, entry: dict[str, str | bool]) -> None:
        self._open_claude_auth_methods()

    def _menu_claude_auth_browser(self, entry: dict[str, str | bool]) -> None:
        kind = entry["kind"]
        self._close_menu()
        self.run_worker(self._connect_claude(logout=kind == "claude_auth_logout"),
                        group="provider-login", exclusive=True)

    def _menu_claude_auth_saved(self, entry: dict[str, str | bool]) -> None:
        self._select_provider("claude")
        self._open_scoped_models("claude")

    def _menu_claude_quota(self, entry: dict[str, str | bool]) -> None:
        self._close_menu()
        self._report_claude_quota()

    def _menu_antigravity_auth_saved(self, entry: dict[str, str | bool]) -> None:
        self._select_provider("antigravity")
        self._open_scoped_models("antigravity")
        self.run_worker(self._refresh_antigravity_quota(report=False),
                        group="antigravity-quota", exclusive=True)
        return

    def _menu_antigravity_quota(self, entry: dict[str, str | bool]) -> None:
        self._close_menu()
        self.run_worker(self._refresh_antigravity_quota(report=True),
                        group="antigravity-quota", exclusive=True)
        return

    def _menu_account_slots_open(self, entry: dict[str, str | bool]) -> None:
        provider = str(entry.get("value") or "").strip() or None
        self._open_account_slots_menu(provider)
        return

    def _menu_account_slot_select(self, entry: dict[str, str | bool]) -> None:
        raw = str(entry.get("value") or "")
        provider, _, slot = raw.partition(":")
        self._close_menu()
        if provider and slot:
            self.run_worker(self._select_account_slot(provider, slot),
                            group="provider-login", exclusive=True)
        return

    def _menu_account_slot_add(self, entry: dict[str, str | bool]) -> None:
        provider = str(entry.get("value") or "").strip()
        method = "device" if entry.get("kind") == "account_slot_add_device" else "browser"
        self._close_menu()
        if provider:
            self.run_worker(self._add_account_slot_flow(provider, method=method),
                            group="provider-login", exclusive=True)
        return

    def _menu_account_slot_remove(self, entry: dict[str, str | bool]) -> None:
        raw = str(entry.get("value") or "")
        provider, _, slot = raw.partition(":")
        self._close_menu()
        if provider and slot:
            self.run_worker(self._remove_account_slot_flow(provider, slot),
                            group="provider-login", exclusive=True)
        return

    def _menu_account_slot_switch_best(self, entry: dict[str, str | bool]) -> None:
        raw = str(entry.get("value") or "")
        provider, _, slot = raw.partition(":")
        self._close_menu()
        if provider and slot:
            self.run_worker(self._select_account_slot(provider, slot),
                            group="provider-login", exclusive=True)
        return

    def _menu_providers_open(self, entry: dict[str, str | bool]) -> None:
        self._open_provider_menu()
        return

    def _menu_models_open(self, entry: dict[str, str | bool]) -> None:
        self._models_return_settings = True
        self._open_scoped_models(selected_provider_name())

    def _menu_roles_open(self, entry: dict[str, str | bool]) -> None:
        self._open_role_menu()
        return

    def _menu_sounds_toggle(self, entry: dict[str, str | bool]) -> None:
        enabled = not self._notification_sounds
        try:
            UserDefaultsStore().update(notification_sounds=enabled)
        except (OSError, ValueError):
            self.notify(tr("Sound preference could not be saved"), severity="warning")
            return
        self._notification_sounds = enabled
        if enabled:
            self._play_notification_sound("question")
        self._open_settings_menu()
        return

    def _menu_contrast_toggle(self, entry: dict[str, str | bool]) -> None:
        enabled = not self._high_contrast
        try:
            UserDefaultsStore().update(high_contrast=enabled)
        except (OSError, ValueError):
            self.notify(tr("High contrast preference could not be saved"), severity="warning")
            return
        self._high_contrast = enabled
        self._apply_high_contrast(enabled)
        self._open_settings_menu()
        return

    def _menu_locale_cycle(self, entry: dict[str, str | bool]) -> None:
        chosen = next_locale(self._locale)
        try:
            UserDefaultsStore().update(locale=chosen)
        except (OSError, ValueError):
            self.notify(tr("Language preference could not be saved"), severity="warning")
            return
        self._locale = chosen
        configure_locale(chosen)
        self._apply_locale_chrome()
        self._open_settings_menu()
        return

    def _menu_ascii_toggle(self, entry: dict[str, str | bool]) -> None:
        enabled = not self._ascii_only
        try:
            UserDefaultsStore().update(ascii_only=enabled)
        except (OSError, ValueError):
            self.notify(tr("ASCII-only preference could not be saved"), severity="warning")
            return
        self._ascii_only = enabled
        from isycode.tui_theme import set_ascii_only
        set_ascii_only(enabled)
        # The picture and the cat are Unicode drawings: repaint both for the new setting.
        self._apply_idea_box_visibility()
        self._paint_idle()
        self._refresh_activity()
        self._open_settings_menu()
        return

    def _menu_marquee_toggle(self, entry: dict[str, str | bool]) -> None:
        enabled = not self._compact_marquee_default
        try:
            UserDefaultsStore().update(compact_marquee=enabled)
        except (OSError, ValueError):
            self._set_activity(tr("Compact text scroll preference could not be saved"), YELLOW)
            return
        self._compact_marquee_default = enabled
        for box in self.query(ExpandableBox):
            if box._marquee_enabled != enabled:
                box.toggle_marquee()
        self._open_settings_menu()
        return

    def _menu_sidebar_preview_toggle(self, entry: dict[str, str | bool]) -> None:
        enabled = not self._sidebar_file_preview
        try:
            UserDefaultsStore().update(sidebar_file_preview=enabled)
        except (OSError, ValueError):
            self.notify(tr("Sidebar file preview preference could not be saved"), severity="warning")
            return
        self._sidebar_file_preview = enabled
        self._apply_sidebar_file_preview(enabled)
        self._open_settings_menu()
        return

    def _menu_reasoning_open(self, entry: dict[str, str | bool]) -> None:
        self._open_reasoning_menu()
        return

    def _menu_reasoning_select(self, entry: dict[str, str | bool]) -> None:
        value = entry["value"]
        from isycode.reasoning_options import select_reasoning
        name, model, level = value.split("|", 2)
        self._models_scope = None
        select_reasoning(name, model, level)
        # The model chosen in the picker is applied only now, together with its level.
        if (name, model) != (selected_provider_name(), resolved_chat_model(selected_provider_name())):
            if not self._select_provider(name, model):
                return
        self._paint_idea_box()
        self._close_menu()
        self.run_worker(self._check_model(), exclusive=False)
        return

    def _ishyp_change_model(self, name: str) -> None:
        """Open the provider model menu to retarget one ISHYP lane (history untouched)."""
        runner = getattr(self, "_ishyp_runner", None)
        worker = runner.workers.get(name) if runner is not None else None
        if worker is None:
            return
        provider = (worker.model or (None, ""))[0] or selected_provider_name()
        self._ishyp_model_target = name
        self._open_scoped_models(provider)

    def _apply_ishyp_model(self, name: str, provider_name: str, model_name: str) -> None:
        """Switch one worker's model in place: the lane keeps its whole history."""
        from isycode.ishyp_native import short_model_name
        runner = getattr(self, "_ishyp_runner", None)
        worker = runner.workers.get(name) if runner is not None else None
        if worker is None:
            return
        worker.model = (provider_name, model_name)
        label = short_model_name(f"{provider_name}/{model_name}")
        lane = worker.lane
        if lane is not None:
            lane.model_override = (provider_name, model_name)
            lane.lines.append(("note", f"MODELO · {worker.title} ahora usa {label}", "#bb8cff"))
            if runner._lane_busy(lane) and len(lane.pending_steering) < 8:
                lane.pending_steering.append(
                    f"[ISHYP · MODELO CAMBIADO] A partir de tu próximo turno usas {label}. "
                    "Conserva el contexto y termina el trabajo en curso.")
        try:
            from isycode.ishyp_screen import IshypPanel
            self.query_one("#ishyp-stage").query_one(IshypPanel).repaint()
        except (NoMatches, NoScreen, ScreenStackError):
            pass
        self._set_activity(tr("ISHYP · {title} model · {label}", title=worker.title, label=label), MUTED)

    def _menu_model(self, entry: dict[str, str | bool]) -> None:
        value = entry["value"]
        provider_name, model_name = value.split("|", 1)
        target = getattr(self, "_ishyp_model_target", None)
        if target:
            self._ishyp_model_target = None
            self._models_scope = None
            level = entry.get("reasoning")
            if isinstance(level, str) and level not in ("", "default"):
                from isycode.reasoning_options import select_reasoning
                select_reasoning(provider_name, model_name, level)
            self._apply_ishyp_model(target, provider_name, model_name)
            return
        if getattr(self, "_models_target", "chat") == "gus":
            self._models_target = "chat"
            self._models_scope = None
            self._choose_gus_model(f"{provider_name}\n{model_name}")
            return
        from isycode.reasoning_options import reasoning_levels
        level = entry.get("reasoning")
        if isinstance(level, str) and (level == "default"
                                       or level in reasoning_levels(provider_name, model_name)):
            # The picker's effort slider already chose the level: apply both at once.
            self._menu_reasoning_select({"kind": "reasoning_select",
                                         "value": f"{provider_name}|{model_name}|{level}"})
            return
        if not reasoning_levels(provider_name, model_name):
            # No selectable levels: apply directly instead of inventing a selector.
            self._models_scope = None
            self._select_provider(provider_name, model_name)
            return
        # Draft: nothing changes until a level is chosen; Esc returns to the models.
        self._menu_stack = [("branch", "Models", self._branch_entries("models"))]
        self._open_reasoning_menu(provider_name, model_name)
        return

    def _menu_provider_catalog_grant(self, entry: dict[str, str | bool]) -> None:
        name = entry["value"]
        self._select_provider(name)
        self.run_worker(self._grant_and_reload_catalog(name), exclusive=True,
                        group="provider-catalog-grant")
        return

    async def _grant_and_reload_catalog(self, name: str) -> None:
        await self._change_provider_network_grant(True)
        self.run_worker(self._load_account_models(name), exclusive=True,
                        group="provider-models")
        return

    def _menu_model_family(self, entry: dict[str, str | bool]) -> None:
        value = entry["value"]
        provider_name, family = value.split("|", 1)
        variants = list(getattr(self, "_account_family_variants", {}).get(
            (provider_name, family), []))
        from isycode.capability_observations import observed
        unavailable = [row for row in variants
                       if observed(row["value"].split("|", 1)[0],
                                   row["value"].split("|", 1)[1], "chat_available") is False]
        visible = [row for row in variants if row not in unavailable]
        if unavailable:
            visible.append(self._entry(
                tr("{count} unavailable in tested endpoint · retained in capability results",
                   count=len(unavailable)),
                "info", "", "".join(row["value"] + "\n" for row in unavailable),
                translate=False))
        visible.append(self._entry("Back", "settings_back", ""))
        self._menu_stack.append((self._menu_mode, self._menu_title, self._menu_entries))
        self._render_menu("branch", tr("Models · {family}", family=family), visible)
        return

    def _menu_model_list(self, entry: dict[str, str | bool]) -> None:
        value = entry["value"]
        self._menu_stack.append((self._menu_mode, self._menu_title, self._menu_entries))
        self._render_menu("model_account", "Models · account catalog", [
            self._entry("Loading models from the selected provider…", "info")])
        self.run_worker(self._load_account_models(value), exclusive=True, group="provider-models")
        return

    def _menu_role_agent(self, entry: dict[str, str | bool]) -> None:
        value = entry["value"]
        role = next((item for item in ISYCODE_AGENTS + ISYCODE_SUBAGENTS
                     if item["name"] == value), {})
        self._active_role = {
            "name": value,
            "kind": self._menu_mode.split(":", 1)[-1],
            "description": entry.get("detail", ""),
            "engine": role.get("engine", "ISyCode selected provider and model"),
        }
        self.query_one("#role-button", Button).label = self._role_button_label()
        self._set_activity(
            tr("Role selected · {value} · {engine}", value=value, engine=self._active_role['engine']), GREEN)
        self._close_menu()
        return

    def _menu_role_motor(self, entry: dict[str, str | bool]) -> None:
        value = entry["value"]
        role = next((item for item in ISYCO_MOTORS if item["name"] == value), {})
        self._active_role = {
            "name": value,
            "kind": "ISyCo motor",
            "description": entry.get("detail", ""),
            "engine": role.get("engine", ""),
        }
        self.query_one("#role-button", Button).label = self._role_button_label()
        self._set_activity(
            tr("ISyCode role loaded · {value}; role guidance does not grant permissions", value=value), GREEN)
        self._append("  " + tr("{value} role motor loaded into the ISyCode role context.", value=value), GREEN)
        self._append("  " + tr("Workflow: {get}", get=role.get('engine', '')), CYAN)
        if role.get("owns"):
            scopes = [scope.removeprefix("isycode.").replace(".", " ").replace("_", " ")
                      for scope in role["owns"]]
            self._append("  " + tr("Scope: {join}", join=", ".join(scopes)), MUTED)
        if role.get("rule"):
            self._append("  " + tr("Guardrail: {rule}", rule=role["rule"]), YELLOW)
        if role.get("verdicts"):
            self._append("  " + tr("Verdicts: {join}", join=", ".join(role["verdicts"])), MUTED)
        self._append("  " + tr("CLI operations:"), CYAN)
        for command in role.get("commands", []):
            self._append(f"    {command}", MUTED)
        self._append(
            "  " + tr("The workflow is loaded; no CLI operation has run from this chat."), YELLOW)
        self._close_menu()
        return

    def _menu_shortcuts(self, entry: dict[str, str | bool]) -> None:
        shortcuts = [(f"{item.key.upper():<14} {item.description}", "info")
                     for item in APP_SHORTCUTS]
        shortcuts.extend([
            ("ENTER          Send message / activate highlighted item", "info"),
            ("SHIFT+ENTER    Insert a newline in the composer", "info"),
            ("SHIFT+TAB      Next role in the composer (Build, Plan, motors, none)", "info"),
            ("ESCAPE         Close popup / cancel current operation", "info"),
            ("Session list   Type to search; arrows select; Enter resumes", "info"),
        ])
        rows = [self._entry(label, kind) for label, kind in shortcuts]
        self._menu_stack.append((self._menu_mode, self._menu_title, self._menu_entries))
        self._render_menu("shortcuts", "Commands & shortcuts", rows)
        return

    def _menu_named_credentials(self, entry: dict[str, str | bool]) -> None:
        self._menu_stack.append((self._menu_mode, self._menu_title, self._menu_entries))
        self._open_credentials_menu()
        return

    def _menu_credential_add(self, entry: dict[str, str | bool]) -> None:
        value = entry["value"]
        self._open_key_entry(value)
        return

    def _menu_credential_use_grant(self, entry: dict[str, str | bool]) -> None:
        value = entry["value"]
        self._close_menu()
        self.run_worker(self._grant_key_use(value), exclusive=True, group="credentials")
        return

    def _menu_credential_revoke(self, entry: dict[str, str | bool]) -> None:
        value = entry["value"]
        self._close_menu()
        self.run_worker(self._revoke_key_flow(value), exclusive=True, group="credentials")
        return

    def _menu_credential_info(self, entry: dict[str, str | bool]) -> None:
        value = entry["value"]
        item = next((record for record in CredentialVault().list_metadata()
                     if record["id"] == value), None)
        if item:
            state = "revoked" if item["revoked"] else "active"
            self._append(
                "  " + tr("{name} · {service} · {state}. API key value remains hidden.", name=item['name'], service=item['service'], state=state),
                MUTED)
            self._append("  " + tr("Purpose: {purpose}", purpose=item['purpose']), MUTED)
        return

    def _menu_clear_role(self, entry: dict[str, str | bool]) -> None:
        self._active_role = None
        self.query_one("#role-button", Button).label = tr("Role")
        self._set_activity(tr("Role guidance cleared"), MUTED)
        self._close_menu()
        return

    def _menu_oauth_info(self, entry: dict[str, str | bool]) -> None:
        value = entry["value"]
        self._blocked_notice(
            "No authorization flow",
            f"{value}: {entry.get('detail', '')}\n"
            "ISyCode does not yet have an authorization flow for this provider; "
            "no credential was stored or used.")
        self._close_menu()
        return

    def _menu_openisy_provider(self, entry: dict[str, str | bool]) -> None:
        self._blocked_notice(
            "Account not connected",
            f"{entry['label']}\n"
            "This account is discovered but is not connected to ISyCode inference. "
            "Use ISyCode credential settings when an API key is supported.")
        self._close_menu()
        return

    async def _check_gateway_async(self) -> None:
        """Show reachability without implying that the remote root is mounted."""
        try:
            client = GatewayClient()
            allowed, reason = self._authorize_remote_read("gateway.files.read", client.base_url + "/health")
            if not allowed:
                self.query_one("#gateway-status", Static).update(Text(
                    tr("Not checked · Gateway host has no read grant. Configure it in Settings · Authority & Security."),
                    style=YELLOW))
                self._set_connection_state("gateway", "off")
                return
            available = await asyncio.to_thread(client.is_available)
            state = "ready" if available else "off"
            if available:
                message = tr("Health reachable. Remote Files is disabled because the Gateway hides its root identity.")
                if not client.api_key:
                    message += " " + tr("Set GATEWAY_API_KEY for scoped read access.")
                color = YELLOW
            else:
                message = tr("Unavailable. Local Files remains independent; no Gateway fallback is active.")
                color = YELLOW
        except Exception as exc:  # noqa: BLE001 - a background probe must never kill the app
            message = tr("Gateway configuration error: {error}", error=type(exc).__name__)
            color = RED
            state = "error"
        if self.is_mounted:
            self.query_one("#gateway-status", Static).update(Text(message, style=color))
            self._set_connection_state("gateway", state)

    async def _check_gateway_mcp_async(self) -> None:
        status = self.query_one("#gateway-mcp-status", Static)
        status.update(Text(tr("Checking Gateway MCP authorization…")))
        try:
            gateway_url = os.environ.get("GATEWAY_URL", "http://127.0.0.1:8787").rstrip("/")
            allowed, reason = self._authorize_remote_read("mcp.discover", gateway_url + "/mcp")
            if not allowed:
                self._gateway_mcp_snapshot = CatalogSnapshot(True, [], "denied", reason)
                message, color = tr("Not checked · grant Gateway MCP discovery in Settings · Authority & Security."), YELLOW
                if self.is_mounted:
                    status.update(Text(message, style=color))
                    self._set_connection_state("gateway_mcp", "off")
                return
            status.update(Text(tr("Loading · starting the native Gateway MCP tool catalog…")))
            tools = await discover_gateway_tools()
        except GatewayMCPUnavailable as exc:
            snapshot = CatalogSnapshot(True, [], "unavailable", str(exc))
            message, color = tr("Unavailable · {value}", value=exc), YELLOW
        except Exception as exc:
            snapshot = CatalogSnapshot(True, [], "error", type(exc).__name__)
            message, color = tr("Failed · {error}", error=type(exc).__name__), RED
        else:
            snapshot = CatalogSnapshot(True, tools, "ready")
            has_key = bool(os.environ.get("GATEWAY_API_KEY"))
            if not has_key:
                has_key = saved_secret_exists("isyco-gateway")
            auth_state = tr("API key supplied") if has_key else tr("API key needed for calls")
            message = tr("Ready · {count} tools · {auth} · manual calls require per-host grant + one-use approval",
                         count=len(tools), auth=auth_state)
            color = GREEN if has_key else YELLOW
        self._gateway_mcp_snapshot = snapshot
        if self.is_mounted:
            self.query_one("#gateway-mcp-status", Static).update(Text(message, style=color))
            self._set_connection_state(
                "gateway_mcp", {"ready": "ready", "error": "error"}.get(snapshot.state, "off"))

    async def _check_provider_connection(self) -> None:
        """Explicit minimal provider request; credentials alone never authorize it."""
        try:
            name = selected_provider_name()
            provider = Provider(name=name, model=resolved_chat_model(name),
                                api_key=load_provider_key(name) or None)
            messages = [{"role": "user", "content": "Reply with OK only. Do not call any tools."}]
            material = {"operation": "chat.completions", "messages": messages,
                        "max_tokens": None, "tools": None,
                        "token_limit_field": provider.token_limit_field,
                        "reasoning_effort": provider.reasoning_effort,
                        "temperature_supported": provider.temperature_supported}
            async def send():
                return await provider_complete(provider, messages, max_tokens=None, tools=None)
            owner = ProviderNetworkOwner(self._workspace_root, WorkspaceAuthority(self._workspace_root))
            response, outcome = await owner.execute(provider, material, send)
            if outcome.decision == "ALLOW" and isinstance(response, dict) and response.get("text"):
                self._append("  " + tr("Provider response received · receipt {receipt_id} · this checks chat connectivity, not tool compatibility.", receipt_id=outcome.receipt.receipt_id), GREEN)
            else:
                self._append("  " + tr("Provider not verified · {decision} · {value}", decision=outcome.decision, value=outcome.reason[:160]), YELLOW)
        except (ProviderError, StreamError) as exc:
            self._append(self._provider_failure(exc, "Connection check"), YELLOW)
        except (OSError, ValueError) as exc:
            self._append("  " + tr("Connection check unavailable ({name}).", name=type(exc).__name__), YELLOW)
