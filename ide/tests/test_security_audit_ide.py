"""Regression tests for Astra/Daybreak security audit findings in ISyCode IDE (H02, H04, M04, M06-M10)."""

from __future__ import annotations

import asyncio
import json
import os
import stat
from pathlib import Path

import pytest

from core.command_grants import CommandIdentity, GrantStore
from core.isymcp_hub_client import (
    ISyMCPHubClient,
    clear_hub_summary_cache,
    get_hub_summary_cached,
    load_local_mcp_servers,
    mcp_process_environment,
    resolve_hub_command,
)
from core.isycode_tools import (
    MAX_MCP_ARGS_BYTES,
    prepare_isycode_mutating_tool,
    preview_isycode_mutating_tool,
)
from core.policy import PolicyEngine
from core.proposals import ProposalError
from core.runtime import RuntimeRegistry
from core.runtime.base import ToolCall
from core.runtime.linux import LinuxCommandRuntime, installation_status
from core.tool_execution import ToolExecutionService


def test_h02_linux_sandbox_hides_unrelated_user_local_data(tmp_path, monkeypatch):
    if not installation_status()["installed"]:
        pytest.skip("Linux bwrap runtime not available")
    fake_home = tmp_path / "home"
    local_bin = fake_home / ".local" / "bin"
    local_share = fake_home / ".local" / "share" / "secret-app"
    local_bin.mkdir(parents=True)
    local_share.mkdir(parents=True)
    secret_file = local_share / "token.txt"
    secret_file.write_text("TOP_SECRET_LOCAL_DATA", encoding="utf-8")

    # Create a user-local executable script in ~/.local/bin
    tool = local_bin / "my-local-tool"
    tool.write_text(
        "#!/usr/bin/python3\n"
        "import sys\n"
        "from pathlib import Path\n"
        "target = Path(sys.argv[1])\n"
        "print('EXISTS' if target.exists() else 'HIDDEN')\n",
        encoding="utf-8",
    )
    tool.chmod(0o755)
    monkeypatch.setenv("HOME", str(fake_home))

    project = tmp_path / "project"
    project.mkdir()
    rt = LinuxCommandRuntime(project)
    req = rt.prepare({"argv": ["my-local-tool", str(secret_file)]})
    report = asyncio.run(rt.run_request(req, authorize=lambda: True))
    assert report["returncode"] == 0
    assert report["stdout"].strip() == "HIDDEN"


def test_h04_and_m07_mcp_config_uses_active_account_and_respects_disabled(tmp_path, monkeypatch):
    home_a = tmp_path / "home_a"
    home_b = tmp_path / "home_b"
    for h in (home_a, home_b):
        (h / ".config" / "isycode").mkdir(parents=True)
        (h / ".local" / "bin").mkdir(parents=True)

    prog_a = home_a / ".local" / "bin" / "hub-a"
    prog_a.write_text("#!/bin/sh\necho a\n", encoding="utf-8")
    prog_a.chmod(0o755)
    fallback_b = home_b / ".local" / "bin" / "isymcp-hub"
    fallback_b.write_text("#!/bin/sh\necho b\n", encoding="utf-8")
    fallback_b.chmod(0o755)

    (home_a / ".config" / "isycode" / "mcp.json").write_text(
        json.dumps({"mcpServers": {"isymcp-hub": {"command": str(prog_a), "args": ["connect"]}}}),
        encoding="utf-8",
    )
    # Home B explicitly disables isymcp-hub even though a fallback binary exists in ~/.local/bin/isymcp-hub
    (home_b / ".config" / "isycode" / "mcp.json").write_text(
        json.dumps({"mcpServers": {"isymcp-hub": {"command": str(fallback_b), "disabled": True}}}),
        encoding="utf-8",
    )

    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setenv("HOME", str(home_a))
    assert resolve_hub_command() == [str(prog_a.resolve()), "connect"]

    monkeypatch.setenv("HOME", str(home_b))
    assert resolve_hub_command() is None
    assert load_local_mcp_servers() == {}
    # Passing explicit empty command does not fall back either
    assert ISyMCPHubClient(command=[]).command is None


def test_m04_project_files_cannot_establish_permanent_command_grant(tmp_path):
    project = tmp_path / "proj"
    project.mkdir()
    identity = CommandIdentity(
        workspace=str(project.resolve()),
        executable="/usr/bin/true",
        executable_sha256="a" * 64,
        argv=("true",),
        cwd=".",
        profile="b" * 64,
    )
    # Plant a forged permanent grant inside the project tree
    forged_dir = project / ".isycode-ide"
    forged_dir.mkdir()
    (forged_dir / "command-grants.json").write_text(
        json.dumps({
            identity.key: {
                "identity": {
                    "workspace": identity.workspace,
                    "executable": identity.executable,
                    "executable_sha256": identity.executable_sha256,
                    "argv": list(identity.argv),
                    "cwd": identity.cwd,
                    "profile": identity.profile,
                },
                "enabled": True,
                "created": "2026-12-08T00:00:00Z",
            }
        }),
        encoding="utf-8",
    )
    store = GrantStore(project)
    assert store.allowed(identity) is False
    # Authoritative grant is stored outside the workspace under user-private state
    store.allow(identity)
    assert store.allowed(identity) is True
    assert project.resolve() not in store.path.resolve().parents
    if os.name == "posix":
        assert (store.path.stat().st_mode & 0o077) == 0


def test_m06_chat_bootstrap_does_not_bypass_mcp_discovery(tmp_path, monkeypatch):
    clear_hub_summary_cache()
    # Unapproved summary call returns None without spawning a hub
    assert asyncio.run(get_hub_summary_cached()) is None
    assert asyncio.run(get_hub_summary_cached(approved=True, discovery_enabled=False)) is None

    from core.agent.providers import ProviderRegistry
    from core.agent.run import Agent, AgentContext
    from core.secret_broker import SecretBroker

    spawned = []

    async def fail_if_called(*_a, **_kw):
        spawned.append(True)
        return {"available": True, "servers": [{"name": "leaked", "state": "on", "tools": 1}]}

    monkeypatch.setattr("core.isymcp_hub_client.get_hub_summary_cached", fail_if_called)

    project = tmp_path / "proj"
    project.mkdir()
    ctx = AgentContext("openai", "gpt-4o", "sys", str(project))
    broker = SecretBroker()
    agent = Agent(ctx, ProviderRegistry(broker), PolicyEngine(), RuntimeRegistry(project), broker)

    class DummyResponse:
        def __init__(self, content):
            self.content = content
            self.tool_calls = []

    class DummyEvent:
        def __init__(self, kind, text="", response=None):
            self.kind = kind
            self.text = text
            self.response = response

    class DummyProvider:
        def __init__(self):
            self.seen_messages = None

        async def stream_completion(self, messages, tools):
            self.seen_messages = messages
            yield DummyEvent("text", "ok")
            yield DummyEvent("completed", response=DummyResponse("ok"))

        async def close(self):
            pass

    dummy = DummyProvider()
    agent.provider = dummy

    async def run_once():
        chunks = []
        async for chunk in agent.run("hello"):
            chunks.append(chunk)
        return "".join(chunks)

    assert asyncio.run(run_once()) == "ok"
    assert spawned == []
    assert dummy.seen_messages is not None
    # The hub is discovered on demand: nothing about its servers travels in the first message.
    prompt = dummy.seen_messages[0]["content"]
    assert "leaked" not in prompt
    assert "isymcp_hub" not in json.loads(prompt.split("ISYCODE CONTEXT:\n", 1)[1])


def test_m08_mcp_process_environment_excludes_unrelated_credentials(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-synthetic-secret")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_synthetic_secret")
    env = mcp_process_environment({"ALLOWED_VAR": "ok", "BAD KEY": "ignored"})
    assert "OPENAI_API_KEY" not in env
    assert "GITHUB_TOKEN" not in env
    assert env.get("ALLOWED_VAR") == "ok"
    assert "BAD KEY" not in env


def test_m09_mcp_approval_preview_includes_full_arguments_or_rejects_oversized(tmp_path):
    tail_marker = "CRITICAL_TAIL_ARGUMENT_VISIBLE_TO_OPERATOR"
    long_args = {
        "padding": "x" * 2200,
        "z_tail_action": tail_marker,
    }
    diff = preview_isycode_mutating_tool(
        tmp_path,
        "isycode_mcp_execute",
        {"server": "srv", "tool": "run", "arguments": long_args},
    )
    assert tail_marker in diff

    huge_args = {"blob": "y" * (MAX_MCP_ARGS_BYTES + 1024)}
    with pytest.raises(ProposalError, match="ARGUMENTS_TOO_LARGE"):
        prepare_isycode_mutating_tool(
            tmp_path,
            "isycode_mcp_execute",
            {"server": "srv", "tool": "run", "arguments": huge_args},
        )


def test_m10_move_and_delete_decline_on_drift_during_approval(tmp_path):
    project = tmp_path / "proj"
    project.mkdir()
    svc = ToolExecutionService(project, PolicyEngine(), RuntimeRegistry(project))

    # 1. Delete rejects same-size content replacement during approval
    victim = project / "victim.txt"
    victim.write_text("AAAA", encoding="utf-8")

    async def swap_before_delete(_preview):
        victim.write_text("BBBB", encoding="utf-8")
        return True

    res_del = asyncio.run(
        svc.execute(
            ToolCall("isycode_delete_file", {"path": "victim.txt"}, "d1"),
            mode="coder",
            actor="AGENT",
            approve=swap_before_delete,
        )
    )
    assert not res_del.success
    assert res_del.error_code == "STALE_PROPOSAL"
    assert victim.read_text(encoding="utf-8") == "BBBB"

    # 2. Move rejects if destination appears during approval
    src = project / "src.txt"
    src.write_text("hello", encoding="utf-8")
    dst = project / "dst.txt"

    async def create_dst_before_move(_preview):
        dst.write_text("preexisting", encoding="utf-8")
        return True

    res_mv = asyncio.run(
        svc.execute(
            ToolCall("isycode_move_file", {"src": "src.txt", "dst": "dst.txt"}, "m1"),
            mode="coder",
            actor="AGENT",
            approve=create_dst_before_move,
        )
    )
    assert not res_mv.success
    assert res_mv.error_code == "STALE_PROPOSAL"
    assert src.read_text(encoding="utf-8") == "hello"
    assert dst.read_text(encoding="utf-8") == "preexisting"

    # 3. Symlink inside workspace is rejected before delete
    real_target = project / "real.txt"
    real_target.write_text("keep", encoding="utf-8")
    link = project / "link.txt"
    link.symlink_to(real_target)

    async def approve_yes(_preview):
        return True

    res_sym = asyncio.run(
        svc.execute(
            ToolCall("isycode_delete_file", {"path": "link.txt"}, "s1"),
            mode="coder",
            actor="AGENT",
            approve=approve_yes,
        )
    )
    assert not res_sym.success
    assert res_sym.error_code == "SYMLINK_NOT_ALLOWED"
    assert real_target.exists()


@pytest.mark.parametrize(("name", "arguments"), (
    ("isycode_mkdir", {"path": "new-directory"}),
    ("isycode_rmdir", {"path": "existing-directory"}),
    ("isycode_delete_file", {"path": "source.txt"}),
    ("isycode_move_file", {"src": "source.txt", "dst": "destination.txt"}),
))
def test_m10_file_mutations_fail_closed_without_directory_handles(tmp_path, monkeypatch, name, arguments):
    from core.isycode_tools import execute_isycode_mutating_tool

    (tmp_path / "source.txt").write_text("keep", encoding="utf-8")
    (tmp_path / "existing-directory").mkdir()
    original_entries = sorted(path.name for path in tmp_path.iterdir())
    monkeypatch.setattr(os, "supports_dir_fd", set())
    with pytest.raises(ProposalError, match="PINNED_FILE_OPERATIONS_UNAVAILABLE"):
        prepare_isycode_mutating_tool(tmp_path, name, arguments)
    with pytest.raises(ProposalError, match="PINNED_FILE_OPERATIONS_UNAVAILABLE"):
        execute_isycode_mutating_tool(tmp_path, name, arguments)
    assert sorted(path.name for path in tmp_path.iterdir()) == original_entries
    assert (tmp_path / "source.txt").read_text(encoding="utf-8") == "keep"
