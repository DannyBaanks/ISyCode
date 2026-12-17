"""Regressions from the 2026-10-08 Hermes audit (findings 1 and 3)."""
import os
import subprocess
import sys

import pytest

from isycode.chat_sessions import ChatSessionStore
from isycode.command_runner import PYTHON, command_bootstrap, sandbox_command


@pytest.mark.skipif(
    not sys.platform.startswith("linux"),
    reason="the command sandbox bootstrap is Linux-only: /proc, libseccomp and bubblewrap",
)
def test_command_bootstrap_runs_isolated_from_workspace_modules(tmp_path):
    args = sandbox_command("/usr/bin/bwrap", tmp_path, "/usr/bin/true", ("true",), ".", (), timeout_s=5)
    at = args.index(PYTHON)
    assert args[at + 1:at + 3] == ["-I", "-c"]
    # `resource` is a builtin in some CPython builds, so it cannot provide a
    # portable negative control for import shadowing. `sitecustomize` is loaded
    # from PYTHONPATH during normal interpreter startup and is ignored by -I.
    marker = tmp_path / "sitecustomize-loaded"
    hook = f"from pathlib import Path\nPath({str(marker)!r}).write_text('loaded')\n"
    (tmp_path / "sitecustomize.py").write_text(hook)
    env = {**os.environ, "PYTHONPATH": str(tmp_path)}
    run = subprocess.run([sys.executable, "-I", "-c", command_bootstrap(5), "/usr/bin/true"],
                         cwd=tmp_path, env=env, capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stderr + run.stdout
    assert not marker.exists()
    # Control: without -I, the workspace's startup hook is imported.
    bare = subprocess.run([sys.executable, "-c", command_bootstrap(5), "/usr/bin/true"],
                          cwd=tmp_path, env=env, capture_output=True, text=True, timeout=30)
    assert bare.returncode == 0
    assert marker.read_text() == "loaded"


def test_session_redaction_covers_single_quoted_keys():
    text = "{'api_key': 'sk-proj-SYNTHETIC1234', 'password': 'hunter2-synthetic'}"
    clean = ChatSessionStore._sanitize_text(text)
    assert "SYNTHETIC1234" not in clean and "hunter2" not in clean
    assert ChatSessionStore._sanitize_text('{"password": "x-synthetic"}').count("x-synthetic") == 0
