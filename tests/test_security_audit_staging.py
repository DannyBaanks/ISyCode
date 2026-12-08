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


@pytest.mark.parametrize("case", ("missing_write", "missing_delete", "disabled", "empty",
                                  "outside", "inside", "mixed", "invalid_policy"))
def test_m03_effect_authorization_checks_the_live_file_grants(tmp_path, case):
    root = tmp_path / "workspace"
    allowed = root / "allowed"
    allowed.mkdir(parents=True)
    authority = WorkspaceAuthority(root, state_directory=tmp_path / "authority")
    authority.set_mode("security")
    owner = CommandRunOwner(root, authority, ActionApprovalStore())

    write = {"kind": "add", "path": "allowed/new.txt"}
    delete = {"kind": "delete", "path": "allowed/old.txt"}
    if case == "missing_write":
        changes = [write]
    elif case == "missing_delete":
        changes = [delete]
    elif case == "disabled":
        authority.set_grant("workspace.files.write", enabled=False)
        changes = [write]
    elif case == "empty":
        authority.set_grant("workspace.files.write", enabled=True, path_prefixes=[])
        changes = [write]
    elif case == "outside":
        authority.set_grant("workspace.files.write", enabled=True, path_prefixes=[allowed])
        changes = [{"kind": "modify", "path": "another/file.txt"}]
    elif case == "inside":
        authority.set_grant("workspace.files.write", enabled=True, path_prefixes=[allowed])
        authority.set_grant("workspace.files.delete", enabled=True, path_prefixes=[allowed])
        changes = [write, delete]
    elif case == "mixed":
        authority.set_grant("workspace.files.write", enabled=True, path_prefixes=[allowed])
        changes = [write, delete]
    else:
        authority.policy_path.write_text("invalid JSON", encoding="utf-8")
        changes = [write]

    reason = owner._revoked_effect(changes)
    assert (reason is None) == (case == "inside")
    if case == "mixed":
        assert "workspace.files.delete" in reason


@pytest.mark.skipif(not Path("/proc/self/fd").is_dir(), reason="Linux descriptor accounting")
def test_m01_copy_releases_descriptors_after_success_and_errors(tmp_path, monkeypatch):
    from isycode import staging

    source = tmp_path / "source"
    (source / "nested").mkdir(parents=True)
    (source / "nested" / "note.txt").write_text("ordinary text", encoding="utf-8")
    descriptors = Path("/proc/self/fd")
    before = len(list(descriptors.iterdir()))
    for index in range(3):
        target = tmp_path / f"copy-{index}"
        target.mkdir()
        staging._copy_tree(source, target, [1024])
        assert (target / "nested" / "note.txt").read_text(encoding="utf-8") == "ordinary text"
    assert len(list(descriptors.iterdir())) == before

    class FailedScan:
        def __enter__(self):
            return self

        def __iter__(self):
            raise OSError("iteration failed")

        def __exit__(self, *_args):
            pass

    with monkeypatch.context() as patch:
        patch.setattr(staging.os, "scandir", lambda _fd: FailedScan())
        target = tmp_path / "scan-error"
        target.mkdir()
        with pytest.raises(OSError, match="iteration failed"):
            staging._copy_tree(source, target, [1024])
    assert len(list(descriptors.iterdir())) == before

    target = tmp_path / "read-error"
    target.mkdir()
    with pytest.raises(staging.StagingError, match="staging budget"):
        staging._copy_tree(source, target, [0])
    assert len(list(descriptors.iterdir())) == before


@pytest.mark.parametrize("verified_backend", (False, True))
def test_m02_stage_checks_the_real_file_descriptor(tmp_path, monkeypatch, verified_backend):
    from isycode import staging

    if not verified_backend and staging.use_verified_fs():
        pytest.skip("POSIX descriptor-relative copy unavailable")
    if verified_backend and os.name != "nt" and not Path("/proc/self/fd").is_dir():
        pytest.skip("handle-path verification unavailable")
    monkeypatch.setattr(staging, "use_verified_fs", lambda: verified_backend)
    source = tmp_path.resolve() / "source"
    target = tmp_path.resolve() / "target"
    source.mkdir()
    target.mkdir()
    sample = source / "sample.txt"
    sample.write_text("ordinary text", encoding="utf-8")
    staging._copy_tree(source, target, [1024])
    assert (target / sample.name).read_bytes() == sample.read_bytes()
    (target / sample.name).unlink()

    for location in (tmp_path.resolve(), source):
        control = location / ".env"
        control.write_text("synthetic boundary marker", encoding="utf-8")
        os.link(control, source / "alias.txt")
        with pytest.raises(staging.StagingError, match="link count"):
            staging._copy_tree(source, target, [1024])
        assert not (target / "alias.txt").exists()
        (source / "alias.txt").unlink()
        control.unlink()

    alternate = tmp_path / "alternate.txt"
    alternate.write_text("other ordinary text", encoding="utf-8")
    fd = os.open(alternate, os.O_RDONLY)
    mismatch_target = target / "mismatch.txt"
    with pytest.raises(staging.StagingError, match="identity"):
        staging._copy_regular_file(fd, sample.stat(), mismatch_target, [1024])
    with pytest.raises(OSError):
        os.fstat(fd)
    assert not mismatch_target.exists()


def test_verified_staging_uses_file_identity_from_path_stat(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from isycode import staging
    from isycode.winfs import VerifiedFS

    source = tmp_path.resolve() / "source"
    destination = tmp_path.resolve() / "copy"
    source.mkdir()
    destination.mkdir()
    sample = source / "notes.txt"
    sample.write_text("ordinary text", encoding="utf-8")
    # On Windows, os.DirEntry.stat omits the device, inode and link count.
    with os.scandir(source) as entries:
        entry = next(entries)
    metadata = SimpleNamespace(st_dev=0, st_ino=0, st_nlink=0)
    windows_entry = SimpleNamespace(
        name=entry.name,
        path=entry.path,
        is_dir=entry.is_dir,
        is_file=entry.is_file,
        stat=lambda **_options: metadata,
    )
    with monkeypatch.context() as patch:
        patch.setattr(staging.os, "scandir", lambda _path: iter([windows_entry]))
        fs = VerifiedFS(source, final_path=lambda _fd: str(sample))
        staging._copy_tree_verified(fs, source, destination, [1024])
    assert (destination / sample.name).read_bytes() == sample.read_bytes()
