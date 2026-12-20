"""First-class workspace onboarding: AGENTS.md, ISyMem, .isyroot, IsySentinel, and ledger."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest

from isycode.action_audit import ActionAuditJournal
from isycode.action_runtime import LocalWorkspaceReadOwner
from isycode.approvals import ActionApprovalStore
from isycode.diagnostics import collect_diagnostics
from isycode.isymem_bridge import load_isymem_context
from isycode.sentinel_rail import SentinelFeed, render as render_sentinel
from isycode.tui import TUIApp, plain_text
from isycode.tui_screens_approval import WriteApprovalScreen
from isycode.tui_screens_onboarding import MemoryPolicyDialog, WorkspaceOnboardingDialog
from isycode.user_defaults import UserDefaultsStore
from isycode.workspace_authority import WorkspaceAuthority
from isycode.workspace_onboarding import (
    MEMORY_POLICY_UNSET,
    MemoryPolicyStore,
    format_onboarding_report,
    format_startup_line,
    inspect_workspace_onboarding,
    prepare_agents_md_creation,
)
from test_daily_tui import configure


def _isolate_env(tmp_path: Path, monkeypatch) -> Path:
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setenv("ISYCODE_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.delenv("ISYMEM_DIR", raising=False)
    return project


def test_inspection_reports_real_disk_state_and_five_distinct_layers(tmp_path, monkeypatch):
    project = _isolate_env(tmp_path, monkeypatch)
    mem_dir = tmp_path / "shared-mem"
    mem_dir.mkdir()
    (mem_dir / "MEMORY.md").write_text("# Memory Index\n- [project](hub-project.md)\n", encoding="utf-8")
    monkeypatch.setenv("ISYMEM_DIR", str(mem_dir))

    # Unconfigured repo: no AGENTS.md, no .isyroot, memory policy unset, empty ledger.
    state = inspect_workspace_onboarding(project, verify_ledger=True)
    assert state.instructions.status == "absent"
    assert state.memory.isymem_status == "ready"
    assert state.memory.isymem_source == "override"
    assert state.memory.policy == MEMORY_POLICY_UNSET
    assert state.memory.private_store_exists is False
    assert state.authority.isyroot_present is False
    assert state.authority.mode == "unset"
    assert state.evidence.ledger_status == "EMPTY"
    assert set(state.unconfigured_items) == {"agents_md", "memory_policy", "isyroot"}

    report = format_onboarding_report(state)
    assert "1. Instructions" in report
    assert "2. Knowledge" in report
    assert "3. Authority" in report
    assert "4. Effective permissions" in report
    assert "5. Evidence" in report
    assert "AGENTS.md and ISyMem never grant access" in report

    # Configure real state on disk: .isyroot, AGENTS.md, Classic mode, one owned read.
    (project / ".isyroot").write_bytes(b"")
    (project / "AGENTS.md").write_text("# Project\n- Run pytest.\n", encoding="utf-8")
    authority = WorkspaceAuthority(project)
    authority.set_mode("classic")
    authority.set_grant("workspace.command.run", enabled=False)
    read_outcome = LocalWorkspaceReadOwner(project, authority).execute("workspace.context.inject", {"path": "AGENTS.md"})
    assert read_outcome.decision == "ALLOW" and read_outcome.receipt is not None

    MemoryPolicyStore().set(project, "isymem_readonly")
    configured = inspect_workspace_onboarding(
        project,
        agent_context={"path": "AGENTS.md", "receipt_id": read_outcome.receipt.receipt_id},
        verify_ledger=True,
    )
    assert configured.instructions.status == "present"
    assert configured.instructions.line_count == 2
    assert configured.instructions.loaded is True
    assert configured.memory.policy == "isymem_readonly"
    assert configured.authority.isyroot_present is True
    assert configured.authority.mode == "classic"
    assert "workspace.command.run" in configured.permissions.explicit_denials
    assert configured.evidence.ledger_status == "PASS"
    assert configured.evidence.ledger_records >= 1
    assert configured.unconfigured_items == ()

    startup_line = format_startup_line(configured)
    assert "AGENTS.md loaded" in startup_line
    assert "ISyMem ready" in startup_line
    assert ".isyroot" in startup_line
    assert "/workspace" in startup_line


def test_inspection_refuses_symlink_agents_md(tmp_path, monkeypatch):
    project = _isolate_env(tmp_path, monkeypatch)
    outside = tmp_path / "outside.md"
    outside.write_text("secret", encoding="utf-8")
    os.symlink(outside, project / "AGENTS.md")

    state = inspect_workspace_onboarding(project, verify_ledger=False)
    assert state.instructions.status == "symlink_blocked"
    assert state.instructions.loaded is False


def test_memory_policy_governs_isymem_context_and_never_grants_permissions(tmp_path, monkeypatch):
    project = _isolate_env(tmp_path, monkeypatch)
    mem_dir = tmp_path / "shared-mem"
    mem_dir.mkdir()
    (mem_dir / "MEMORY.md").write_text("# Shared Index\n- Fact: verify on disk\n", encoding="utf-8")
    monkeypatch.setenv("ISYMEM_DIR", str(mem_dir))

    authority = WorkspaceAuthority(project)
    authority.set_mode("security")
    before_policy = authority.policy()

    # Unset still allows read-only context when bank exists.
    assert "Shared Index" in load_isymem_context(project)

    # Setting private_only or off stops ISyMem auto-context and leaves WorkspaceAuthority untouched.
    store = MemoryPolicyStore()
    store.set(project, "private_only")
    assert load_isymem_context(project) == ""
    assert authority.policy() == before_policy
    assert not list(project.iterdir())  # stored outside repository

    store.set(project, "off")
    assert load_isymem_context(project) == ""
    assert authority.policy() == before_policy

    store.set(project, "isymem_readonly")
    assert "Shared Index" in load_isymem_context(project)
    assert authority.policy() == before_policy


def test_agents_md_creation_never_overwrites_and_never_auto_grants(tmp_path, monkeypatch):
    project = _isolate_env(tmp_path, monkeypatch)
    approvals = ActionApprovalStore()

    # Security mode without write grant: preview prepares, apply is DENIED (no auto-grant!).
    sec_authority = WorkspaceAuthority(project)
    sec_authority.set_mode("security")
    owner, preview = prepare_agents_md_creation(project, sec_authority, approvals)
    assert preview.created is True
    assert not (project / "AGENTS.md").exists()
    approval = approvals.issue(preview.request, ttl_seconds=60)
    denied = owner.apply(preview, approval)
    assert denied.decision == "DENY"
    assert not (project / "AGENTS.md").exists()

    # Explicit write grant + explicit approval: creates AGENTS.md with verified receipt.
    sec_authority.set_grant("workspace.files.write", enabled=True, path_prefixes=[str(project.resolve())])
    owner2, preview2 = prepare_agents_md_creation(project, sec_authority, approvals)
    approval2 = approvals.issue(preview2.request, ttl_seconds=60)
    allowed = owner2.apply(preview2, approval2)
    assert allowed.decision == "ALLOW"
    assert allowed.receipt is not None
    assert (project / "AGENTS.md").is_file()
    report = ActionAuditJournal.for_read_only_inspection(project).verify()
    assert report.status == "PASS"

    # Existing AGENTS.md is strictly refused (never overwritten).
    with pytest.raises(FileExistsError):
        prepare_agents_md_creation(project, sec_authority, approvals)


def test_sentinel_rail_renders_flow_mode_honestly():
    feed = SentinelFeed()
    body, _title = render_sentinel(feed, {"mode": "flow", "grants": {}}, trusted=False)
    assert "Flow" in body.plain
    assert "unknown" not in body.plain.casefold()


def test_diagnostics_include_real_workspace_onboarding_facts(tmp_path, monkeypatch):
    project = _isolate_env(tmp_path, monkeypatch)
    report = collect_diagnostics(project)
    info = report["workspace_onboarding"]
    assert info["agents_md"] == "absent"
    assert info["memory_policy"] == "unset"
    assert info["isyroot_present"] is False
    assert "agents_md" in info["unconfigured"]


def test_tui_startup_rail_and_workspace_command_flow(tmp_path, monkeypatch, capsys):
    project = configure(tmp_path, monkeypatch)
    UserDefaultsStore().update(new_workspace="recurring", new_workspace_mode="classic", locale="en")

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(120, 40)) as pilot:
            await app.wait_for_ready()
            await pilot.pause()

            # Sidebar Overview Workspace section shows real AGENTS.md, ISyMem & Ledger state.
            assert "AGENTS.md missing" in plain_text(app.query_one("#workspace-agents-label"))
            assert "Knowledge" in plain_text(app.query_one("#workspace-memory-label"))
            assert "Evidence" in plain_text(app.query_one("#workspace-ledger-label"))

            # /workspace opens WorkspaceOnboardingDialog; choosing Memory policy saves policy outside repo.
            task = asyncio.create_task(app._open_workspace_onboarding())
            for _ in range(40):
                await pilot.pause(0.05)
                if isinstance(app.screen, WorkspaceOnboardingDialog):
                    break
            assert isinstance(app.screen, WorkspaceOnboardingDialog)
            assert "1. Instructions" in app.screen.dialog_note()
            assert "5. Evidence" in app.screen.dialog_note()
            app.screen.dismiss_action("onboarding-memory-policy")
            for _ in range(40):
                await pilot.pause(0.05)
                if isinstance(app.screen, MemoryPolicyDialog):
                    break
            assert isinstance(app.screen, MemoryPolicyDialog)
            app.screen.dismiss_action("policy-private")
            await task
            await pilot.pause()
            assert MemoryPolicyStore().get(project) == "private_only"
            assert "Private workspace memory only" in plain_text(app.query_one("#workspace-memory-label"))

            # Explicit AGENTS.md creation through WriteApprovalScreen works and updates rail.
            create_task = asyncio.create_task(app._create_workspace_agents_md())
            for _ in range(40):
                await pilot.pause(0.05)
                if isinstance(app.screen, WriteApprovalScreen):
                    break
            assert isinstance(app.screen, WriteApprovalScreen)
            app.screen.dismiss(True)
            created = await create_task
            await pilot.pause()
            assert created is True
            assert (project / "AGENTS.md").is_file()
            assert "AGENTS.md present" in plain_text(app.query_one("#workspace-agents-label"))

            # Second creation attempt refuses to overwrite.
            again = await app._create_workspace_agents_md()
            assert again is False

    with capsys.disabled():
        asyncio.run(scenario())
