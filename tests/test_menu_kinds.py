"""The menu kind table keeps every branch that used to return."""
import ast
import random
from pathlib import Path

from isycode.tui_app_menu import MENU_DISPATCH, MenuAction, MenuMixin

EXPECTED = {
    "folders_open",
    "folder_add",
    "folder_browse",
    "folder_remove",
    "folder_auto_on",
    "folder_auto_off",
    "integrations_open",
    "harness_open",
    "user_defaults",
    "workspace_config_init",
    "workspace_config_preferences",
    "workspace_config_migrate",
    "workspace_config_migrate_item",
    "workspace_pref_role",
    "workspace_pref_role_clear",
    "user_default_mode",
    "user_default_workspace",
    "user_default_role_save",
    "user_default_role_clear",
    "workflow_open",
    "gus_slot_open",
    "gus_slot_provider",
    "gus_slot_model",
    "gus_toggle",
    "gus_open",
    "workspace_mode",
    "coding_toolkit",
    "authority_toggle",
    "authority_saved_grant",
    "bridge_settings",
    "private_access",
    "tailscale_permissions",
    "tailscale_grant",
    "tailscale_refresh",
    "tailscale_install",
    "tailscale_manual",
    "tailscale_login",
    "tailscale_login_check",
    "tailscale_login_cancel",
    "tailscale_serve_enable",
    "tailscale_serve_disable",
    "private_access_back",
    "bridge_toggle",
    "bridge_refresh",
    "security_journal",
    "context_inject",
    "context_project",
    "context_clear",
    "context_info",
    "branch",
    "role_category",
    "command",
    "section",
    "provider_unwired",
    "provider",
    "custom_openai",
    "xai_api_key",
    "xai_session",
    "xai_device",
    "xai_browser",
    "auth_api_key",
    "auth_browser",
    "auth_device",
    "auth_logout",
    "auth_saved",
    "providers_open",
    "roles_open",
    "rtk_settings",
    "sounds_toggle",
    "contrast_toggle",
    "ascii_toggle",
    "marquee_toggle",
    "motion_toggle",
    "festive_toggle",
    "reasoning_open",
    "reasoning_select",
    "model",
    "model_list",
    "model_family",
    "provider_catalog_grant",
    "role_agent",
    "role_motor",
    "shortcuts",
    "mobile_host_status",
    "named_credentials",
    "skill_use",
    "skill_clear",
    "mcp_preset",
    "authority_open",
    "authority_grant_read",
    "authority_revoke_read",
    "authority_provider_grant",
    "authority_provider_revoke",
    "network_action_grant",
    "network_action_revoke",
    "mcp_invoke_grant",
    "mcp_invoke_revoke",
    "gateway_mcp_tool",
    "gateway_semantic_search",
    "broker_preview",
    "broker_provision",
    "broker_manage",
    "lsp_server",
    "lsp_start_grant",
    "lsp_start_revoke",
    "context_menu",
    "credential_add",
    "credential_use_grant",
    "credential_revoke",
    "credential_info",
    "mobile_host_status_refresh",
    "mobile_host_start",
    "chat_session_new",
    "chat_session_resume",
    "mobile_host_new_pin",
    "settings_back",
    "mobile_host_pairing",
    "files",
    "overview",
    "refresh",
    "clear_role",
    "oauth_info",
    "openisy_provider",
    "info",
    "locale_cycle",
    "models_open",
    "sidebar_preview_toggle",
    "provider_auth_methods",
    "antigravity_auth_methods",
    "antigravity_auth_browser",
    "antigravity_auth_logout",
    "antigravity_auth_saved",
    "antigravity_quota",
    "claude_auth_methods",
    "claude_auth_browser",
    "claude_auth_logout",
    "claude_auth_saved",
    "claude_quota",
    "account_slots_open",
    "account_slot_select",
    "account_slot_add",
    "account_slot_add_device",
    "account_slot_remove",
    "account_slot_switch_best",
    "gus_settings",
    "workspace_onboarding_open",
    "workspace_create_agents",
    "workspace_memory_policy",
}

def test_menu_dispatch_keeps_every_extracted_kind():
    assert set(MENU_DISPATCH) == EXPECTED
    assert "section" in MENU_DISPATCH

def test_menu_handlers_exist_once_on_the_app():
    from isycode.tui import TUIApp
    package = Path(__file__).resolve().parents[1] / "src" / "isycode"
    found: dict[str, str] = {}
    for path in sorted(package.glob("tui*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in tree.body:
            if not isinstance(node, ast.ClassDef):
                continue
            if node.name != "TUIApp" and not node.name.endswith("Mixin"):
                continue
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name.startswith("_menu_"):
                    assert item.name not in found, item.name
                    found[item.name] = node.name
    missing = sorted(set(MENU_DISPATCH.values()) - set(found))
    assert missing == []
    for name in set(MENU_DISPATCH.values()):
        assert callable(getattr(TUIApp, name))


def test_every_menu_action_member_has_a_handler():
    # H5: the enum and the dispatch table cannot drift apart; a new member
    # without a handler entry fails here instead of at menu click time.
    assert set(MenuAction) == set(MENU_DISPATCH)
    from isycode.tui import TUIApp
    for action in MenuAction:
        assert callable(getattr(TUIApp, MENU_DISPATCH[action])), action


class _DispatchRecorder:
    """Stands in for the TUI app: records handler names, never raises."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def __getattr__(self, name: str):
        def _record(entry):
            self.calls.append(name)
        return _record


def test_random_menu_entries_never_fail_silently():
    # H5 property test: 100 seeded entries. Valid kinds must dispatch to
    # their registered handler; unknown or non-str kinds must raise
    # ValueError. A silent return (no dispatch, no exception) is the F-09 bug.
    rng = random.Random(0xF09)
    valid_pool = [member.value for member in MenuAction]
    valid_set = set(valid_pool)
    probes: list[object] = [rng.choice(valid_pool) for _ in range(50)]
    probes += [f"unknown_{index}" for index in range(38)]
    for _ in range(10):
        kind = rng.choice(valid_pool)
        probes.append(kind[:-1])
    probes += [True, None]
    assert len(probes) == 100
    rng.shuffle(probes)

    dispatched = raised = 0
    for kind in probes:
        probe = _DispatchRecorder()
        entry = {"kind": kind, "value": "", "label": "h5-probe"}
        is_valid = isinstance(kind, str) and kind in valid_set
        try:
            MenuMixin._select_menu_entry(probe, entry)
        except ValueError:
            raised += 1
            assert not is_valid, f"valid kind {kind!r} raised"
            assert probe.calls == [], f"invalid kind {kind!r} dispatched"
        else:
            dispatched += 1
            assert is_valid, f"unknown kind {kind!r} passed silently"
            assert probe.calls == [MENU_DISPATCH[MenuAction(kind)]]
    assert dispatched >= 50 and raised >= 40
    assert dispatched + raised == 100
