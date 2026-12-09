import asyncio
import json
import os
from pathlib import Path

import pytest

from core.runtime import RuntimeRegistry, ToolCall


def run_tool(root: Path, name: str, arguments: dict):
    runtime = RuntimeRegistry(root).get_available()[0]
    selected = RuntimeRegistry(root).get(runtime)
    return asyncio.run(selected.execute(ToolCall(name, arguments, "test")))


def test_relative_read_and_write(tmp_path):
    result = run_tool(tmp_path, "write", {"path": "hello.py", "content": "hello"})
    assert result.success
    result = run_tool(tmp_path, "read", {"path": "hello.py"})
    assert result.success
    assert result.stdout == "hello"


def test_absolute_path_inside_workspace_is_allowed(tmp_path):
    target = (tmp_path / "nested" / "hello.py").resolve()
    result = run_tool(tmp_path, "write", {"path": str(target), "content": "ok"})
    assert result.success
    assert target.read_text(encoding="utf-8") == "ok"


@pytest.mark.parametrize("path", ["../outside.py", "nested/../../outside.py"])
def test_parent_traversal_is_rejected(tmp_path, path):
    result = run_tool(tmp_path, "write", {"path": path, "content": "escape"})
    assert not result.success
    assert result.error_code == "PATH_OUTSIDE_WORKSPACE"


def test_absolute_path_outside_workspace_is_rejected(tmp_path):
    outside = (tmp_path.parent / "outside.py").resolve()
    result = run_tool(tmp_path, "write", {"path": str(outside), "content": "escape"})
    assert not result.success
    assert result.error_code == "PATH_OUTSIDE_WORKSPACE"
    assert not outside.exists()


def test_nonexistent_read_is_structured_error(tmp_path):
    result = run_tool(tmp_path, "read", {"path": "missing.py"})
    assert not result.success
    assert result.error_code == "FILE_NOT_FOUND"
    assert result.stderr


def test_workspace_root_is_not_a_file(tmp_path):
    result = run_tool(tmp_path, "read", {"path": "."})
    assert not result.success
    assert result.error_code == "PATH_IS_WORKSPACE_ROOT"


def test_glob_traversal_is_rejected(tmp_path):
    result = run_tool(tmp_path, "glob", {"pattern": "../*"})
    assert not result.success
    assert result.error_code == "PATH_OUTSIDE_WORKSPACE"


def test_symlink_escape_is_rejected_when_supported(tmp_path):
    outside = tmp_path.parent / "isyvm-symlink-outside.py"
    outside.write_text("outside", encoding="utf-8")
    link = tmp_path / "link.py"
    try:
        link.symlink_to(outside)
    except (OSError, NotImplementedError):
        outside.unlink(missing_ok=True)
        pytest.skip("symlinks unavailable on this platform")
    result = run_tool(tmp_path, "write", {"path": str(link), "content": "escape"})
    outside.unlink(missing_ok=True)
    assert not result.success
    assert result.error_code == "PATH_OUTSIDE_WORKSPACE"


@pytest.mark.parametrize("path", [".env", ".env.local", "id_ed25519", "cert.pem"])
def test_sensitive_reads_are_denied_before_open(tmp_path, monkeypatch, path):
    target = tmp_path / path
    target.write_text("harmless-placeholder", encoding="utf-8")
    original_open = Path.open

    def guarded_open(candidate, *args, **kwargs):
        if candidate == target:
            raise AssertionError("sensitive file was opened")
        return original_open(candidate, *args, **kwargs)

    monkeypatch.setattr(Path, "open", guarded_open)
    result = run_tool(tmp_path, "read", {"path": path})

    assert not result.success
    assert result.error_code == "SENSITIVE_PATH_DENIED"


def test_discovery_and_search_hide_sensitive_paths(tmp_path):
    protected = tmp_path / ".aws"
    protected.mkdir()
    (protected / "credentials.txt").write_text("unique-placeholder", encoding="utf-8")
    (tmp_path / "server.pem").write_text("unique-placeholder", encoding="utf-8")
    (tmp_path / "app.py").write_text("value = 'unique-placeholder'\n", encoding="utf-8")

    tree = run_tool(tmp_path, "project_tree", {"path": "."})
    assert tree.success
    assert {item["path"] for item in json.loads(tree.stdout)["entries"]} == {"app.py"}

    glob = run_tool(tmp_path, "glob", {"pattern": "[a-z]*"})
    assert glob.success
    assert glob.stdout == "app.py"

    grep = run_tool(tmp_path, "grep", {"pattern": "unique-placeholder", "path": "."})
    assert grep.success
    assert [item["path"] for item in json.loads(grep.stdout)["matches"]] == ["app.py"]


def test_direct_sensitive_search_path_is_denied(tmp_path):
    protected = tmp_path / ".aws"
    protected.mkdir()
    (protected / "credentials.txt").write_text("harmless-placeholder", encoding="utf-8")

    result = run_tool(tmp_path, "grep", {"pattern": "placeholder", "path": ".aws"})

    assert not result.success
    assert result.error_code == "PROJECT_PATH_EXCLUDED"
