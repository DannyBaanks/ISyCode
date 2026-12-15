"""Tests for LinuxCommandRuntime upgrades, ISyCode guided motors, and ISyMCP Hub integration."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import pytest

from core.isycode_motors import build_tool_guide, error_recovery_hint, run_isycode_motor
from core.isymcp_hub_client import ISyMCPHubClient
from core.policy import PolicyEngine
from core.runtime import RuntimeRegistry, ToolCall
from core.runtime.linux import LinuxCommandRuntime, installation_status
from core.tool_execution import ToolExecutionService


def test_linux_runtime_clamps_timeout_above_120(tmp_path):
    if not installation_status()["installed"]:
        pytest.skip("Linux bwrap runtime not available")
    rt = LinuxCommandRuntime(tmp_path)
    req = rt.prepare({"argv": ["python3", "-c", "print(1)"], "timeout": 180})
    assert req.timeout == 120


@pytest.mark.parametrize("live", [False, pytest.param(True, marks=pytest.mark.skipif(
    os.getenv("ISYCODE_IDE_LIVE") != "1", reason="requires local Zig"))])
def test_linux_runtime_allows_user_local_zig(tmp_path, monkeypatch, live):
    if not installation_status()["installed"]:
        pytest.skip("Linux bwrap runtime not available")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    rt = LinuxCommandRuntime(workspace)
    if live:
        zig = Path.home() / ".local/bin/zig"
    else:
        home = tmp_path / "home"
        monkeypatch.setenv("HOME", str(home))
        zig = home / ".local/bin/fixture-zig"
        zig.parent.mkdir(parents=True)
        # Multicall coreutils dispatches by argv[0], so renaming echo
        # to fixture-zig does not produce a working tool on newer Ubuntu.
        zig.write_text('#!/bin/sh\nprintf "%s\\n" "$1"\n', encoding="utf-8")
        zig.chmod(0o700)
    req = rt.prepare({"argv": [str(zig) if live else zig.name, "version"], "timeout": 30})
    assert Path(req.identity.executable) == zig.resolve()
    report = asyncio.run(rt.run_request(req, authorize=lambda: True))
    assert report["returncode"] == 0, report
    assert report["stdout"].strip() != ""


def test_isycode_motor_planner_historian_inspector(tmp_path):
    (tmp_path / "README.md").write_text("# Demo Repo\nRun pytest.", encoding="utf-8")
    (tmp_path / "sample.py").write_text(
        "class ClassicDebugger:\n"
        "    def __init__(self, program: str, max_steps: int = 100):\n"
        "        self.program = program\n\n"
        "def helper(x, y):\n"
        "    return x + y\n",
        encoding="utf-8",
    )

    async def _run():
        plan_res = await run_isycode_motor(tmp_path, {"motor": "planner", "query": "test repo"})
        assert plan_res.success
        plan_data = json.loads(plan_res.stdout)
        assert "README.md" in plan_data["entrypoints_found"]
        assert "python3" in plan_data["sandbox_toolchains"]

        insp_res = await run_isycode_motor(tmp_path, {"motor": "inspector", "target": "sample.py"})
        assert insp_res.success
        insp_data = json.loads(insp_res.stdout)
        assert insp_data["kind"] == "python_ast"
        assert any(
            c["name"] == "ClassicDebugger" and "__init__(self, program, max_steps)" in c["methods"]
            for c in insp_data["classes"]
        )

        sym_res = await run_isycode_motor(tmp_path, {"motor": "inspector", "target": "ClassicDebugger"})
        assert sym_res.success
        sym_data = json.loads(sym_res.stdout)
        assert any(m["file"] == "sample.py" for m in sym_data["matches"])

        hist_res = await run_isycode_motor(tmp_path, {"motor": "historian", "query": "isycode"})
        assert hist_res.success
        hist_data = json.loads(hist_res.stdout)
        assert hist_data["motor"] == "historian"

    asyncio.run(_run())


def test_isycode_motor_planner_omits_linked_entrypoint(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "README.md").write_text("# Safe project\n", encoding="utf-8")
    outside = tmp_path / "outside-package.json"
    outside.write_text('{"credential": "EXTERNAL_PLANNER_SENTINEL"}\n', encoding="utf-8")
    try:
        (workspace / "package.json").symlink_to(outside)
    except OSError:
        pytest.skip("file symlinks are unavailable")

    result = asyncio.run(run_isycode_motor(workspace, {"motor": "planner"}))
    assert result.success
    data = json.loads(result.stdout)
    assert data["entrypoints_preview"]["README.md"] == "# Safe project\n"
    assert "package.json" not in data["entrypoints_found"]
    assert "EXTERNAL_PLANNER_SENTINEL" not in result.stdout


def test_isycode_motor_inspector_omits_linked_sources(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "sample.py").write_text("class WorkspaceSymbol:\n    pass\n", encoding="utf-8")
    (workspace / "broken.py").write_text("def incomplete(\n", encoding="utf-8")
    outside_file = tmp_path / "outside.py"
    outside_file.write_text("class EXTERNAL_FILE_SENTINEL:\n    pass\n", encoding="utf-8")
    outside_dir = tmp_path / "outside-dir"
    outside_dir.mkdir()
    (outside_dir / "nested.py").write_text("class EXTERNAL_DIR_SENTINEL:\n    pass\n", encoding="utf-8")
    try:
        (workspace / "linked.py").symlink_to(outside_file)
        (workspace / "linked-dir").symlink_to(outside_dir, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks are unavailable")

    async def _run():
        direct = await run_isycode_motor(workspace, {"motor": "inspector", "target": "linked.py"})
        safe = await run_isycode_motor(workspace, {"motor": "inspector", "target": "sample.py"})
        broken = await run_isycode_motor(workspace, {"motor": "inspector", "target": "broken.py"})
        safe_symbol = await run_isycode_motor(workspace, {"motor": "inspector", "target": "WorkspaceSymbol"})
        file_symbol = await run_isycode_motor(workspace, {"motor": "inspector", "target": "EXTERNAL_FILE_SENTINEL"})
        dir_symbol = await run_isycode_motor(workspace, {"motor": "inspector", "target": "EXTERNAL_DIR_SENTINEL"})

        assert all(result.success for result in (direct, safe, broken, safe_symbol, file_symbol, dir_symbol))
        assert json.loads(safe.stdout)["kind"] == "python_ast"
        assert "parse_error" in json.loads(broken.stdout)
        assert any(match["file"] == "sample.py" for match in json.loads(safe_symbol.stdout)["matches"])
        assert all(json.loads(result.stdout)["matches"] == [] for result in (direct, file_symbol, dir_symbol))

    asyncio.run(_run())


def test_error_recovery_hints_and_tool_guide():
    assert "isycode_motor" in error_recovery_hint("run_command", "EXECUTABLE_MISSING", "")
    assert "inspector" in error_recovery_hint("run_command", "", "TypeError: missing 1 required positional argument")
    assert "120s" in error_recovery_hint("run_command", "TIMEOUT_LIMIT", "")
    assert "PLAN" in error_recovery_hint("write", "PLAN_MODE_WRITE_DENIED", "")
    guide = build_tool_guide({"available": True, "servers": [{"name": "isymcp", "tools": 45}]})
    assert guide["run_command_timeout_max_s"] == 120
    assert guide["isymcp_hub"]["available"] is True


def test_isycode_mcp_execute_requires_coder_and_approval(tmp_path):
    async def _run():
        svc = ToolExecutionService(tmp_path, PolicyEngine(), RuntimeRegistry(tmp_path))
        res_plan = await svc.execute(
            ToolCall("isycode_mcp_execute", {"server": "isymcp", "tool": "ping", "arguments": {}}, "c1"),
            mode="plan",
            actor="AGENT",
        )
        assert not res_plan.success
        assert res_plan.error_code == "PLAN_MODE_WRITE_DENIED"

        res_no_appr = await svc.execute(
            ToolCall("isycode_mcp_execute", {"server": "isymcp", "tool": "ping", "arguments": {}}, "c2"),
            mode="coder",
            actor="AGENT",
            approve=None,
        )
        assert not res_no_appr.success
        assert res_no_appr.error_code == "APPROVAL_REQUIRED"

    asyncio.run(_run())


@pytest.mark.skipif(os.getenv("ISYCODE_IDE_LIVE") != "1", reason="requires local ISyMCP Hub")
def test_isymcp_hub_live_discover_and_route(tmp_path):
    client = ISyMCPHubClient()
    if not client.available:
        pytest.skip("isymcp-hub binary not available on this host")

    async def _run():
        disc = await client.discover(limit=10)
        assert disc["ok"], disc.get("error")
        data = json.loads(disc["text"])
        assert isinstance(data.get("servers"), list) and len(data["servers"]) > 0

        route = await run_isycode_motor(tmp_path, {"motor": "hub_route", "query": "github"})
        assert route.success
        route_data = json.loads(route.stdout)
        assert route_data["motor"] == "hub_route"

    asyncio.run(_run())


def test_unlimited_turns_default_and_configurable_pref(tmp_path, monkeypatch):
    from core.agent.run import Agent, AgentContext
    from core.agent.providers import ProviderRegistry
    from core.secret_broker import SecretBroker
    from core.ui_preferences import UiPreferences

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    prefs = UiPreferences()
    assert prefs.load()["max_turns"] == 0
    saved = prefs.save(max_turns=35)
    assert saved["max_turns"] == 35
    assert prefs.load()["max_turns"] == 35
    assert prefs.save(max_turns=0)["max_turns"] == 0

    ctx = AgentContext("openai", "gpt-4o", "sys", str(tmp_path))
    assert ctx.max_turns is None
    broker = SecretBroker()
    agent = Agent(ctx, ProviderRegistry(broker), PolicyEngine(), RuntimeRegistry(tmp_path), broker)
    assert agent._turn_limit is None


def test_isycode_rmdir_empty_only_and_gated(tmp_path):
    async def _run():
        svc = ToolExecutionService(tmp_path, PolicyEngine(), RuntimeRegistry(tmp_path))
        empty_dir = tmp_path / "tooltest_dir"
        empty_dir.mkdir()
        non_empty = tmp_path / "full_dir"
        non_empty.mkdir()
        (non_empty / "a.txt").write_text("hi", encoding="utf-8")

        async def _approve(_preview):
            return True

        res_non_empty = await svc.execute(
            ToolCall("isycode_rmdir", {"path": "full_dir"}, "r1"),
            mode="coder", actor="AGENT", approve=_approve,
        )
        assert not res_non_empty.success
        assert res_non_empty.error_code == "DIR_NOT_EMPTY"
        assert non_empty.exists()

        res_ok = await svc.execute(
            ToolCall("isycode_rmdir", {"path": "tooltest_dir"}, "r2"),
            mode="coder", actor="AGENT", approve=_approve,
        )
        assert res_ok.success
        assert not empty_dir.exists()

    asyncio.run(_run())


def test_mcp_discover_and_hub_route_require_user_approval(tmp_path):
    async def _run():
        svc = ToolExecutionService(tmp_path, PolicyEngine(), RuntimeRegistry(tmp_path))
        res_disc = await svc.execute(
            ToolCall("isycode_mcp_discover", {"query": "flowsight"}, "d1"),
            mode="coder", actor="AGENT", approve=None,
        )
        assert not res_disc.success
        assert res_disc.error_code == "APPROVAL_REQUIRED"

        res_route = await svc.execute(
            ToolCall("isycode_motor", {"motor": "hub_route", "query": "flowsight"}, "d2"),
            mode="plan", actor="AGENT", approve=None,
        )
        assert not res_route.success
        assert res_route.error_code == "APPROVAL_REQUIRED"

    asyncio.run(_run())
