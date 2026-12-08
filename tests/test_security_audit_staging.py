"""Regression tests for Astra/Daybreak security audit Batch 3 (M01, M02, M03)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from isycode.approvals import ActionApprovalStore
from isycode.command_runner import CommandRunOwner, sensitive_entries
from isycode.staging import Staging, _remove_empty_deleted_directories
from isycode.workspace_authority import WorkspaceAuthority


def test_m01_empty_dir_cleanup_never_traverses_symlinked_ancestor(tmp_path):
    if os.name != "posix":
        pytest.skip("POSIX dir_fd rmdir test")
    ws = tmp_path / "ws"
    ws.mkdir()
    outside = tmp_path / "outside"
    victim_dir = outside / "empty_leaf"
    victim_dir.mkdir(parents=True)

    # Ancestor 'parent' inside workspace is replaced with a symlink to 'outside'
    (ws / "parent").symlink_to(outside)

    staging = Staging(
        original=ws,
        root=tmp_path / "staged",
        baseline={"parent/empty_leaf": ("dir",)},
    )
    changes = [{"kind": "delete", "path": "parent/empty_leaf"}]
    _remove_empty_deleted_directories(staging, changes, refused=[])
    assert victim_dir.is_dir(), "symlinked ancestor must not allow rmdir outside workspace"


def test_m02_scoped_staging_masks_hardlinks_to_outside_and_sibling_secrets(tmp_path):
    if os.name != "posix":
        pytest.skip("POSIX hardlink test")
    outside_secret = tmp_path / "outside_secret.txt"
    outside_secret.write_text("OUTSIDE_SECRET", encoding="utf-8")

    ws = tmp_path / "ws"
    (ws / "sub").mkdir(parents=True)
    (ws / ".env").write_text("API_KEY=secret\n", encoding="utf-8")
    # Hardlink inside narrowed scope pointing to workspace root .env
    os.link(ws / ".env", ws / "sub" / "env_alias.txt")
    # Hardlink inside narrowed scope pointing outside workspace
    os.link(outside_secret, ws / "sub" / "ext_alias.txt")
    # Internal non-sensitive hardlink pair (both links accounted for inside ws)
    (ws / "sub" / "notes.txt").write_text("normal", encoding="utf-8")
    os.link(ws / "sub" / "notes.txt", ws / "notes_copy.txt")

    all_masks = dict(sensitive_entries(ws))
    assert "sub/env_alias.txt" in all_masks
    assert "sub/ext_alias.txt" in all_masks
    assert "sub/notes.txt" not in all_masks

    auth = WorkspaceAuthority(ws, state_directory=tmp_path / "state")
    owner = CommandRunOwner(ws, auth, ActionApprovalStore())
    scoped = dict(owner._scope_masks("sub"))
    assert "sub/env_alias.txt" in scoped
    assert "sub/ext_alias.txt" in scoped
    assert "sub/notes.txt" not in scoped


def test_m03_command_promotion_rejects_empty_file_grant(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    auth = WorkspaceAuthority(ws, state_directory=tmp_path / "state")
    auth.set_mode("security")
    # Enabled write/delete grants with empty path_prefixes must deny every path
    auth.set_grant("workspace.files.write", enabled=True, path_prefixes=[])
    auth.set_grant("workspace.files.delete", enabled=True, path_prefixes=[])

    owner = CommandRunOwner(ws, auth, ActionApprovalStore())
    refusal_write = owner._revoked_effect([{"kind": "write", "path": "a.txt"}])
    assert refusal_write is not None and "outside" in refusal_write

    refusal_delete = owner._revoked_effect([{"kind": "delete", "path": "b.txt"}])
    assert refusal_delete is not None and "outside" in refusal_delete
