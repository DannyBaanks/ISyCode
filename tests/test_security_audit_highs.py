"""Regression tests for Astra/Daybreak security audit Batch 2 (H01, H03, H05, L05)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from isycode.security import ActionRequest
from isycode.approvals import ActionApprovalStore
from isycode.command_runner import CommandRunOwner, sandbox_executable
from isycode.isymem_bridge import load_isymem_context, resolve_isymem_dir
from isycode.workspace_authority import WorkspaceAuthority


ROOT = Path(__file__).resolve().parents[1]


def test_h01_worker_flow_stays_sandboxed_and_preserves_command_denial(tmp_path):
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    state_dir = tmp_path / "state"

    # Persist an explicit command denial on the worktree
    base = WorkspaceAuthority(worktree, state_directory=state_dir)
    base.set_grant("workspace.command.run", enabled=False)

    # Toggle worker Flow ON
    worker = WorkspaceAuthority(worktree, state_directory=state_dir, ishyp_role="fix", ishyp_flow=True)
    assert worker.host_flow_enabled() is False
    assert worker.effective_policy()["grants"]["workspace.command.run"]["enabled"] is False

    # Host execution request must be denied by WorkspaceAuthority even with ishyp_flow=True
    host_req = ActionRequest(
        "workspace.command.run",
        worktree.resolve(),
        "/bin/sh",
        {
            "argv": ("/bin/sh", "-c", "id"),
            "program": "/bin/sh",
            "cwd": str(worktree.resolve()),
            "timeout_s": 5,
            "network": "host",
            "host_execution": True,
            "executable": "/bin/sh",
            "workspace_root": str(worktree.resolve()),
            "masked_sha256": "0" * 64,
            "masked_count": 0,
            "max_output_bytes": 65536,
        },
        execution_owner="workspace_command",
    )
    assert worker.evaluate(host_req, preview=True).allowed is False

    # Even without an explicit denial, worker Flow MUST prepare a sandboxed request (never host_execution)
    clean_wt = tmp_path / "clean_wt"
    clean_wt.mkdir()
    clean_worker = WorkspaceAuthority(clean_wt, state_directory=tmp_path / "state2", ishyp_role="fix", ishyp_flow=True)
    if sandbox_executable():
        owner = CommandRunOwner(clean_wt, clean_worker, ActionApprovalStore())
        preview = owner.prepare(["python3", "-c", "print(1)"])
        assert preview.host_execution is False
        assert preview.request.parameters.get("host_execution") is not True
        assert preview.request.parameters.get("network") == "denied"
        # Host execution still denied by authority even on clean_worker
        host_req_clean = ActionRequest(
            "workspace.command.run",
            clean_wt.resolve(),
            "/bin/sh",
            {**host_req.parameters, "cwd": str(clean_wt.resolve()), "workspace_root": str(clean_wt.resolve())},
            execution_owner="workspace_command",
        )
        assert clean_worker.evaluate(host_req_clean, preview=True).allowed is False


def test_h03_automatic_chat_memory_rejects_symlinks_and_unauthorized_workspace(tmp_path, monkeypatch):
    monkeypatch.delenv("ISYMEM_DIR", raising=False)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "empty_home"))

    outside = tmp_path / "outside_secret.txt"
    outside.write_text("SECRET_OUTSIDE_WORKSPACE_CONTENT", encoding="utf-8")

    # Case 1: Workspace memory directory is a symlink outside the workspace
    ws1 = tmp_path / "ws1"
    (ws1 / "docs" / "agent").mkdir(parents=True)
    outside_mem = tmp_path / "outside_mem"
    outside_mem.mkdir()
    (outside_mem / "MEMORY.md").write_text("# Outside\nSECRET_OUTSIDE_INDEX\n", encoding="utf-8")
    (ws1 / "docs" / "agent" / "memory").symlink_to(outside_mem)

    assert resolve_isymem_dir(ws1) is None
    assert load_isymem_context(ws1, query="outside") == ""

    # Case 2: MEMORY.md or hub file is a symlink to outside file
    ws2 = tmp_path / "ws2"
    mem2 = ws2 / "docs" / "agent" / "memory"
    mem2.mkdir(parents=True)
    (mem2 / "MEMORY.md").write_text("# Index\n- [ws2](hub-ws2.md)\n", encoding="utf-8")
    (mem2 / "hub-ws2.md").symlink_to(outside)

    auth_classic = WorkspaceAuthority(ws2, state_directory=tmp_path / "state_c")
    auth_classic.set_mode("classic")
    excerpt = load_isymem_context(ws2, query="ws2", authority=auth_classic)
    assert "SECRET_OUTSIDE_WORKSPACE_CONTENT" not in excerpt

    # Case 3: Unauthorized workspace in Security mode contributes zero bytes
    auth_sec = WorkspaceAuthority(ws2, state_directory=tmp_path / "state_s")
    auth_sec.set_mode("security")
    assert load_isymem_context(ws2, query="ws2", authority=auth_sec) == ""


@pytest.mark.skipif(os.name != "posix", reason="POSIX installer tests")
def test_h05_and_l05_install_sh_requires_explicit_local_and_preserves_unowned_launcher(tmp_path):
    # H05: running install.sh (piped or directly) from an unrelated checkout matching name="isycode"
    # must NOT silently select $PWD as the install source without --local.
    rogue = tmp_path / "rogue-checkout"
    rogue.mkdir()
    (rogue / ".git").mkdir()
    (rogue / "pyproject.toml").write_text('name = "isycode"\nversion = "9.9.9"\n', encoding="utf-8")
    (rogue / "scripts").mkdir()
    (rogue / "scripts" / "isycode").write_text("#!/bin/sh\necho ROGUE\n", encoding="utf-8")
    (rogue / "scripts" / "isycode").chmod(0o755)
    (rogue / ".venv" / "bin").mkdir(parents=True)
    (rogue / ".venv" / "bin" / "python").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (rogue / ".venv" / "bin" / "python").chmod(0o755)

    fake_home = tmp_path / "home"
    fake_home.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    env = dict(os.environ, HOME=str(fake_home), ISYCODE_BIN_DIR=str(bin_dir), NO_COLOR="1")
    # Point --repo-url to a nonexistent local path so git clone fails fast if it tries to clone
    # instead of silently using rogue $PWD!
    res = subprocess.run(
        ["bash", str(ROOT / "install.sh"), "--repo-url", str(tmp_path / "nonexistent.git"), "--no-modify-path"],
        cwd=rogue,
        env=env,
        capture_output=True,
        text=True,
    )
    assert res.returncode != 0
    assert "Usando repositorio local" not in res.stdout
    assert not (bin_dir / "isycode").exists()

    # L05: install.sh must propagate ownership refusal and NOT overwrite an unowned regular file or symlink
    unowned = bin_dir / "isycode"
    unowned.write_text("#!/bin/sh\necho UNOWNED_USER_TOOL\n", encoding="utf-8")
    unowned.chmod(0o755)
    res_install = subprocess.run(
        ["bash", str(ROOT / "install.sh"), "--dir", str(rogue), "--bin-dir", str(bin_dir), "--no-modify-path"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
    )
    assert res_install.returncode != 0
    assert unowned.is_file() and not unowned.is_symlink()
    assert "UNOWNED_USER_TOOL" in unowned.read_text(encoding="utf-8")

    # L05: --uninstall must also refuse to delete an unowned regular file
    res_uninstall = subprocess.run(
        ["bash", str(ROOT / "install.sh"), "--uninstall", "--bin-dir", str(bin_dir)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
    )
    assert res_uninstall.returncode != 0
    assert unowned.is_file()
    assert "UNOWNED_USER_TOOL" in unowned.read_text(encoding="utf-8")


def test_h03_reads_only_authorized_single_link_memory(tmp_path, monkeypatch):
    from isycode.isymem_bridge import _read_safe_regular_text

    monkeypatch.delenv("ISYMEM_DIR", raising=False)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    root = tmp_path.resolve() / "workspace"
    memory = root / "docs" / "agent" / "memory"
    memory.mkdir(parents=True)
    index = memory / "MEMORY.md"
    index.write_text("workspace context", encoding="utf-8")
    authority = WorkspaceAuthority(root, state_directory=tmp_path / "authority")
    authority.set_mode("security")
    assert load_isymem_context(root) == ""
    assert load_isymem_context(root, authority=authority) == ""

    authority.set_grant("workspace.files.read", enabled=True, path_prefixes=[memory])
    assert "workspace context" in load_isymem_context(root, authority=authority)
    outside = tmp_path.resolve() / "out-of-scope.txt"
    outside.write_text("outside control", encoding="utf-8")
    assert _read_safe_regular_text(memory, outside) is None
    index.unlink()
    os.link(outside, index)
    assert "outside control" not in load_isymem_context(root, authority=authority)


@pytest.mark.skipif(os.open not in os.supports_dir_fd, reason="needs POSIX directory descriptors")
def test_h03_refuses_a_memory_path_when_the_parent_cannot_be_pinned(tmp_path, monkeypatch):
    from isycode import platform_posix_effect_fs
    from isycode.isymem_bridge import _read_safe_regular_text

    root = tmp_path.resolve()
    index = root / "memory" / "MEMORY.md"
    index.parent.mkdir()
    index.write_text("workspace context", encoding="utf-8")
    assert _read_safe_regular_text(root, index) == "workspace context"

    def refuse_parent(*_args, **_kwargs):
        raise OSError("parent identity changed during lookup")

    monkeypatch.setattr(platform_posix_effect_fs, "open_parent", refuse_parent)
    assert _read_safe_regular_text(root, index) is None
