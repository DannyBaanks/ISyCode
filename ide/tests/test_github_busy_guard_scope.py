"""The agent guard blocks only the folder that agent is working in."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ui.panels.github import GitHubPanel
from ui.main_window import MainWindow


def test_guarded_passes_the_folder_to_the_busy_guard():
    panel = GitHubPanel.__new__(GitHubPanel)
    seen = []

    def guard(folder=None):
        seen.append(folder)
        return folder == "/repo/a"

    panel.busy_guard = guard
    panel._selected_folder = "/repo/b"
    assert panel._guarded() is False
    assert panel._guarded("/repo/a") is True
    assert seen == ["/repo/b", "/repo/a"]


def test_guarded_accepts_a_legacy_no_argument_guard():
    panel = GitHubPanel.__new__(GitHubPanel)
    panel.busy_guard = lambda: True
    panel._selected_folder = None
    assert panel._guarded() is True


def test_agent_guard_only_blocks_the_working_folder(tmp_path):
    work = tmp_path / "PITON"
    other = tmp_path / "claude-dash"
    work.mkdir()
    other.mkdir()
    dummy = SimpleNamespace(
        _agent_busy=lambda: True,
        _host_tool_busy=lambda: False,
        controller=SimpleNamespace(working_dir=work),
    )
    assert MainWindow._agent_busy_for(dummy, str(work)) is True
    assert MainWindow._agent_busy_for(dummy, str(other)) is False
    assert MainWindow._agent_busy_for(dummy, str(work / "sub")) is True


def test_agent_guard_is_off_when_no_turn_runs(tmp_path):
    work = tmp_path / "PITON"
    work.mkdir()
    dummy = SimpleNamespace(
        _agent_busy=lambda: False,
        _host_tool_busy=lambda: False,
        controller=SimpleNamespace(working_dir=work),
    )
    assert MainWindow._agent_busy_for(dummy, str(work)) is False
