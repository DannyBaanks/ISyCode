"""Local diagnostic metadata: no network probes or credential values."""
from __future__ import annotations

import json
import os
import platform
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from urllib.parse import urlsplit

from isycode.command_runner import sandbox_executable
from isycode.platform_sandbox import sandbox_backend
from isycode.providers import PRESETS, provider_key_envs, selected_model_name, selected_provider_name
from isycode.user_defaults import UserDefaultsStore
from isycode.workspace_authority import WorkspaceAuthority, WorkspaceAuthorityError
from isycode.workspace_onboarding import inspect_workspace_onboarding


def collect_diagnostics(root: Path) -> dict:
    dependencies = {'python': platform.python_version()}
    for name in ('isycode', 'textual', 'rich', 'aiohttp', 'keyring', 'anthropic'):
        try:
            dependencies[name] = version(name)
        except PackageNotFoundError:
            dependencies[name] = 'not-installed'
    name = selected_provider_name()
    preset = PRESETS.get(name, {})
    url = os.environ.get('ISYCODE_BASE_URL') or os.environ.get('ISYMOTRON_BASE_URL') or preset.get('base_url', '')
    if name == 'chatgpt':
        url = preset.get('base_url', '')
    try:
        parsed = urlsplit(url)
        endpoint = ('invalid-credential-bearing-url' if parsed.username or parsed.password or parsed.query
                    else parsed.hostname or 'not-configured')
    except ValueError:
        endpoint = 'invalid-url'
    credential = ('environment-present' if any(os.environ.get(env_name, '').strip() for env_name in provider_key_envs(name))
                  else 'not-required' if preset.get('key_required') is False
                  else 'environment-absent; saved keys require an authorized lookup')
    if name == 'chatgpt':
        credential = 'subscription; sign-in verified on request; dedicated Codex account and unlocked OS keyring required'
    try:
        UserDefaultsStore().load()
        defaults = 'valid'
    except (OSError, ValueError):
        defaults = 'invalid; inspect private user defaults'
    try:
        authority = WorkspaceAuthority(root)
        policy = authority.effective_policy()
        mode = authority.mode() or 'security'
        grants = sorted(action for action, grant in policy.get('grants', {}).items() if grant.get('enabled'))
    except (OSError, ValueError, WorkspaceAuthorityError):
        mode, grants = 'unavailable; actions remain denied', []
    try:
        onboarding = inspect_workspace_onboarding(root, verify_ledger=False)
        workspace_onboarding = {
            'agents_md': onboarding.instructions.status,
            'isymem_status': onboarding.memory.isymem_status,
            'isymem_source': onboarding.memory.isymem_source,
            'isymem_cli': onboarding.memory.isymem_cli_available,
            'memory_policy': onboarding.memory.policy,
            'isyroot_present': onboarding.authority.isyroot_present,
            'unconfigured': list(onboarding.unconfigured_items),
        }
    except (OSError, ValueError):
        workspace_onboarding = {'status': 'unavailable'}
    return {'version': 1, 'network_tested': False, 'dependencies': dependencies,
            'provider': {'name': name if name in PRESETS else 'unknown',
                         'model_selected': bool(selected_model_name()),
                         'credential': credential, 'endpoint': endpoint,
                         'connection': 'not-tested; use /check for an explicit owned request'},
            'defaults': defaults, 'workspace_mode': mode, 'enabled_actions': grants,
            'workspace_onboarding': workspace_onboarding,
            'command_sandbox': 'ingredients-installed; execution not-probed' if sandbox_executable()
                               else sandbox_backend.unavailable_reason(),
            'next_steps': ['Use /workspace to inspect AGENTS.md, ISyMem, Authority, Sentinel, and ledger.',
                           'Use Settings → Authority to inspect scoped permissions.',
                           'Use /context to read AGENTS.md with a workspace read grant.',
                           'Use /check only when a provider and its network permission are configured.']}


def format_diagnostics(report: dict) -> str:
    return json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)
