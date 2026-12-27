"""Tests for native ISyCode agent tools (git, worktrees, isymem, mcp, file ops) and PLAN notice."""

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path

import pytest

from core.policy import PolicyEngine
from core.runtime import RuntimeRegistry, ToolCall
from core.tool_execution import ToolExecutionService


def _init_repo(tmp_path):
    subprocess.run(["git", "init", str(tmp_path)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(tmp_path), "config", "user.email", "test@isyco.local"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "config", "user.name", "Test"], check=True)
    (tmp_path / "hello.txt").write_text("hola\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "hello.txt"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-m", "init"], check=True, capture_output=True)


def test_isycode_readonly_tools_work_in_plan_mode(tmp_path, monkeypatch):
    _init_repo(tmp_path)
    (tmp_path / "hello.txt").write_text("hola mundo\n", encoding="utf-8")
    mem = tmp_path / "docs" / "agent" / "memory"
    mem.mkdir(parents=True)
    (mem / "hub-demo.md").write_text("---\nname: Demo\nproject: demo\n---\nRegla importante de prueba.\n", encoding="utf-8")

    svc = ToolExecutionService(tmp_path, PolicyEngine(), RuntimeRegistry(tmp_path))

    st = asyncio.run(svc.execute(ToolCall("isycode_git_status", {}, "t1"), mode="plan"))
    assert st.success and "hello.txt" in st.stdout

    df = asyncio.run(svc.execute(ToolCall("isycode_git_diff", {}, "t2"), mode="plan"))
    assert df.success and "+hola mundo" in df.stdout

    lg = asyncio.run(svc.execute(ToolCall("isycode_git_log", {"limit": 5}, "t3"), mode="plan"))
    assert lg.success and "init" in lg.stdout

    wt = asyncio.run(svc.execute(ToolCall("isycode_worktrees", {}, "t4"), mode="plan"))
    assert wt.success and len(json.loads(wt.stdout)["worktrees"]) >= 1

    monkeypatch.setenv("ISYCODE_ISYMEM_CLI", "0")  # this bank belongs to the project itself
    rec = asyncio.run(svc.execute(ToolCall("isycode_isymem_recall", {"query": "importante"}, "t5"), mode="plan"))
    assert rec.success and json.loads(rec.stdout)["found"] >= 1

    mcp = asyncio.run(svc.execute(ToolCall("isycode_mcp_servers", {}, "t6"), mode="plan"))
    assert mcp.success and "hub_8798_active" in json.loads(mcp.stdout)


def _external_memory_bank(tmp_path, monkeypatch):
    bank = tmp_path / "shared-memory"
    bank.mkdir()
    monkeypatch.setenv("ISYCODE_IDE_SHARED_MEMORY", str(bank))
    return bank


def test_external_isymem_binds_approval_to_workspace_root_query_and_provider(tmp_path, monkeypatch):
    workspace = tmp_path / "project"
    workspace.mkdir()
    bank = _external_memory_bank(tmp_path, monkeypatch)
    (bank / "benign-demo.md").write_text(
        "project: demo\nA benign historical note for authorization tests.\n",
        encoding="utf-8",
    )
    service = ToolExecutionService(workspace, PolicyEngine(), RuntimeRegistry(workspace))
    call = ToolCall(
        "isycode_isymem_recall",
        {"query": "benign", "project": "demo", "limit": 2},
        "memory-1",
    )

    missing_recipient = asyncio.run(service.execute(call, mode="plan"))
    assert not missing_recipient.success
    assert missing_recipient.error_code == "MEMORY_PROVIDER_REQUIRED"

    unapproved = asyncio.run(service.execute(
        call, mode="plan", provider_recipient="openai",
    ))
    assert not unapproved.success
    assert unapproved.error_code == "APPROVAL_REQUIRED"

    previews = []

    async def approve(preview):
        previews.append(preview)
        assert preview.approval_kind == "memory_disclosure"
        assert json.dumps(str(workspace)) in preview.prepared_diff
        assert json.dumps(str(bank)) in preview.prepared_diff
        assert 'provider: "openai"' in preview.prepared_diff
        assert 'query: "benign"' in preview.prepared_diff
        assert 'project: "demo"' in preview.prepared_diff
        assert "limit: 2" in preview.prepared_diff
        return True

    recalled = asyncio.run(service.execute(
        call, mode="plan", approve=approve, provider_recipient="openai",
    ))
    payload = json.loads(recalled.stdout)
    assert recalled.success
    assert payload["bank"] == str(bank)
    assert payload["memories"][0]["excerpt"].endswith("authorization tests.")
    assert len(previews) == 1


def test_historian_requires_the_same_external_memory_approval(tmp_path, monkeypatch):
    workspace = tmp_path / "project"
    workspace.mkdir()
    bank = _external_memory_bank(tmp_path, monkeypatch)
    (bank / "benign-history.md").write_text(
        "A benign historian fixture for the selected provider.\n",
        encoding="utf-8",
    )
    service = ToolExecutionService(workspace, PolicyEngine(), RuntimeRegistry(workspace))
    call = ToolCall("isycode_motor", {"motor": "historian", "query": "benign"}, "history-1")

    denied = asyncio.run(service.execute(
        call, mode="plan", provider_recipient="anthropic",
    ))
    assert not denied.success
    assert denied.error_code == "APPROVAL_REQUIRED"

    async def approve(preview):
        assert preview.approval_kind == "memory_disclosure"
        assert 'provider: "anthropic"' in preview.prepared_diff
        assert json.dumps(str(bank)) in preview.prepared_diff
        assert 'query: "benign"' in preview.prepared_diff
        assert 'project: ""' in preview.prepared_diff
        assert "limit: 6" in preview.prepared_diff
        return True

    allowed = asyncio.run(service.execute(
        call, mode="plan", approve=approve, provider_recipient="anthropic",
    ))
    payload = json.loads(allowed.stdout)
    assert allowed.success
    assert payload["isymem"]["bank"] == str(bank)
    assert payload["isymem"]["found"] == 1


def test_isymem_rejects_linked_markdown_before_disclosure(tmp_path, monkeypatch):
    workspace = tmp_path / "project"
    workspace.mkdir()
    bank = _external_memory_bank(tmp_path, monkeypatch)
    outside = tmp_path / "outside.md"
    outside.write_text("benign linked content must not be recalled\n", encoding="utf-8")
    try:
        (bank / "linked.md").symlink_to(outside)
    except OSError:
        pytest.skip("This platform cannot create a file symlink fixture")
    service = ToolExecutionService(workspace, PolicyEngine(), RuntimeRegistry(workspace))

    result = asyncio.run(service.execute(
        ToolCall("isycode_isymem_recall", {"query": "benign"}, "memory-link"),
        mode="plan",
        provider_recipient="openai",
    ))

    assert not result.success
    assert result.error_code == "MEMORY_ROOT_UNSAFE"
    assert "linked content" not in result.stdout


def test_isycode_mutating_tools_denied_in_plan_and_approved_in_coder(tmp_path):
    svc = ToolExecutionService(tmp_path, PolicyEngine(), RuntimeRegistry(tmp_path))

    # Denied in PLAN
    denied = asyncio.run(svc.execute(ToolCall("isycode_mkdir", {"path": "sub"}, "m1"), mode="plan"))
    assert not denied.success and denied.error_code == "PLAN_MODE_WRITE_DENIED"

    async def approve_yes(_preview):
        return True

    # Allowed in CODER with approval
    mk = asyncio.run(svc.execute(ToolCall("isycode_mkdir", {"path": "sub/nested"}, "m2"), mode="coder", approve=approve_yes))
    assert mk.success and (tmp_path / "sub" / "nested").is_dir()

    (tmp_path / "a.txt").write_text("x", encoding="utf-8")
    mv = asyncio.run(svc.execute(ToolCall("isycode_move_file", {"src": "a.txt", "dst": "sub/b.txt"}, "m3"), mode="coder", approve=approve_yes))
    assert mv.success and (tmp_path / "sub" / "b.txt").is_file() and not (tmp_path / "a.txt").exists()

    dl = asyncio.run(svc.execute(ToolCall("isycode_delete_file", {"path": "sub/b.txt"}, "m4"), mode="coder", approve=approve_yes))
    assert dl.success and not (tmp_path / "sub" / "b.txt").exists()

    # Outside workspace always denied
    esc = asyncio.run(svc.execute(ToolCall("isycode_delete_file", {"path": "../outside.txt"}, "m5"), mode="coder", approve=approve_yes))
    assert not esc.success and esc.error_code == "PATH_OUTSIDE_WORKSPACE"


def test_git_reads_exclude_sensitive_files_but_keep_ordinary_diffs(tmp_path):
    _init_repo(tmp_path)
    (tmp_path / ".env").write_text("TOKEN=harmless-old\n", encoding="utf-8")
    (tmp_path / "ID_ED25519").write_text("harmless-old\n", encoding="utf-8")
    key_dir = tmp_path / "bundle.key"
    key_dir.mkdir()
    (key_dir / "material.txt").write_text("harmless-old\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", ".env", "ID_ED25519", "bundle.key/material.txt"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-m", "fixtures"], check=True, capture_output=True)
    (tmp_path / ".env").write_text("TOKEN=harmless-new\n", encoding="utf-8")
    (tmp_path / "ID_ED25519").write_text("harmless-new\n", encoding="utf-8")
    (key_dir / "material.txt").write_text("nested-harmless-new\n", encoding="utf-8")
    (tmp_path / "hello.txt").write_text("ordinary-visible-change\n", encoding="utf-8")
    svc = ToolExecutionService(tmp_path, PolicyEngine(), RuntimeRegistry(tmp_path))

    status = asyncio.run(svc.execute(ToolCall("isycode_git_status", {}, "s1"), mode="plan"))
    diff = asyncio.run(svc.execute(ToolCall("isycode_git_diff", {}, "s2"), mode="plan"))
    direct = asyncio.run(svc.execute(ToolCall("isycode_git_diff", {"path": ".env"}, "s3"), mode="plan"))

    assert status.success and "hello.txt" in status.stdout
    assert all(name not in status.stdout for name in (".env", "ID_ED25519", "bundle.key"))
    assert diff.success and "ordinary-visible-change" in diff.stdout
    assert all(value not in diff.stdout for value in ("harmless-new", "ID_ED25519", "bundle.key"))
    assert not direct.success and direct.error_code == "SENSITIVE_PATH_DENIED"


def test_inspector_and_attachment_preview_deny_sensitive_files(tmp_path):
    (tmp_path / ".env.local").write_text("TOKEN=harmless-placeholder\n", encoding="utf-8")
    protected = tmp_path / ".aws"
    protected.mkdir()
    (protected / "credentials.py").write_text("def hidden_placeholder():\n    pass\n", encoding="utf-8")
    (tmp_path / "module.py").write_text("def ordinary():\n    return 'visible'\n", encoding="utf-8")
    svc = ToolExecutionService(tmp_path, PolicyEngine(), RuntimeRegistry(tmp_path))

    sensitive_write = asyncio.run(svc.execute(ToolCall(
        "write", {"path": ".env", "content": "TOKEN=changed\n"}, "w-sensitive"
    ), mode="coder"))

    motor_denied = asyncio.run(svc.execute(ToolCall(
        "isycode_motor", {"motor": "inspector", "target": ".env.local"}, "m-sensitive"
    ), mode="plan"))
    attachment_denied = asyncio.run(svc.execute(ToolCall(
        "isycode_attachment_inspect", {"path": ".env.local"}, "a-sensitive"
    ), mode="plan"))
    motor_search = asyncio.run(svc.execute(ToolCall(
        "isycode_motor", {"motor": "inspector", "target": "hidden_placeholder"}, "m-search"
    ), mode="plan"))
    motor_allowed = asyncio.run(svc.execute(ToolCall(
        "isycode_motor", {"motor": "inspector", "target": "module.py"}, "m-ordinary"
    ), mode="plan"))
    attachment_allowed = asyncio.run(svc.execute(ToolCall(
        "isycode_attachment_inspect", {"path": "module.py"}, "a-ordinary"
    ), mode="plan"))
    resident_scan = asyncio.run(svc.execute(ToolCall(
        "resident_scan", {}, "resident-sensitive"
    ), mode="plan"))

    assert not sensitive_write.success and sensitive_write.error_code == "SENSITIVE_PATH_DENIED"
    assert not (tmp_path / ".env").exists()
    assert not motor_denied.success and motor_denied.error_code == "SENSITIVE_PATH_DENIED"
    assert not attachment_denied.success and attachment_denied.error_code == "SENSITIVE_PATH_DENIED"
    assert motor_search.success and json.loads(motor_search.stdout)["matches"] == []
    assert motor_allowed.success and "ordinary" in motor_allowed.stdout
    assert attachment_allowed.success and "def ordinary" in attachment_allowed.stdout
    assert resident_scan.success
    resident_files = json.loads(resident_scan.stdout)["files_added"]
    assert "module.py" in resident_files and ".aws/credentials.py" not in resident_files
