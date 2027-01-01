"""The snapshot must degrade gracefully on heavy checkouts instead of blocking every command."""
import os
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.runtime import linux as runtime_linux


def _runtime(working_dir):
    runtime = object.__new__(runtime_linux.LinuxCommandRuntime)
    runtime.working_dir = Path(working_dir)
    return runtime


def test_copy_skips_oversized_files_instead_of_aborting(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime_linux, "MAX_SNAPSHOT_BYTES", 1000)
    monkeypatch.setattr(runtime_linux, "MAX_SNAPSHOT_FILES", 15_000)
    for name, payload in {"a.txt": b"x" * 100, "b.bin": b"y" * 900, "c.bin": b"z" * 500}.items():
        (tmp_path / name).write_bytes(payload)
    with tempfile.TemporaryDirectory() as destination:
        files = _runtime(tmp_path)._copy(destination)
        # fwalk order is not guaranteed: exactly two of the three files fit under the
        # 1000-byte ceiling and the third is skipped, never an abort.
        assert len(files) == 2
        total = sum(Path(destination, name).stat().st_size for name in files)
        assert total <= 1000
        assert all(Path(destination, name).is_file() for name in files)


def test_copy_skips_files_over_file_limit_instead_of_aborting(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime_linux, "MAX_SNAPSHOT_BYTES", 128_000_000)
    monkeypatch.setattr(runtime_linux, "MAX_SNAPSHOT_FILES", 2)
    for index in range(5):
        (tmp_path / f"f{index}.txt").write_text(str(index))
    with tempfile.TemporaryDirectory() as destination:
        files = _runtime(tmp_path)._copy(destination)
        assert len(files) == 2
        assert all(Path(destination, name).is_file() for name in files)


def test_copy_never_exceeds_ceilings(tmp_path, monkeypatch):
    # Even a pathological layout must stay inside both ceilings.
    monkeypatch.setattr(runtime_linux, "MAX_SNAPSHOT_BYTES", 1000)
    monkeypatch.setattr(runtime_linux, "MAX_SNAPSHOT_FILES", 10)
    for index in range(50):
        (tmp_path / f"chunk{index}.bin").write_bytes(b"a" * 300)
    with tempfile.TemporaryDirectory() as destination:
        files = _runtime(tmp_path)._copy(destination)
        total = sum(os.path.getsize(os.path.join(root, name))
                    for root, _, names in os.walk(destination) for name in names)
        assert len(files) <= 10
        assert total <= 1000


def test_copy_still_aborts_when_a_file_changes_shape_mid_read(tmp_path, monkeypatch):
    # The SNAPSHOT_CHANGED guard stays: a file replaced by a symlink mid-read aborts.
    monkeypatch.setattr(runtime_linux, "MAX_SNAPSHOT_BYTES", 128_000_000)
    (tmp_path / "code.py").write_text("x")
    runtime = _runtime(tmp_path)
    original_fdopen = os.fdopen

    def swapping(handle, *args, **kwargs):
        if getattr(swapping, "armed", False):
            swapping.armed = False
            victim = Path(tmp_path, "code.py")
            victim.unlink()
            victim.symlink_to("/etc/passwd")
        return original_fdopen(handle, *args, **kwargs)
    swapping.armed = True
    monkeypatch.setattr(os, "fdopen", swapping)
    with tempfile.TemporaryDirectory() as destination:
        with pytest.raises(runtime_linux.CommandError, match="SNAPSHOT_CHANGED"):
            runtime._copy(destination)
