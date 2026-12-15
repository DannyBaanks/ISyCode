"""Windows bare launch from a profile containing private ISyCode state."""
import sys
from pathlib import Path

import pytest

from isycode import launcher, workspace_setup
from isycode.config import discover_workspace_identity


@pytest.fixture
def profile(tmp_path, monkeypatch):
    home = tmp_path / "Test Profile"
    home.mkdir()
    monkeypatch.chdir(home)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(workspace_setup, "state_root", lambda: home / ".private")
    return home


@pytest.mark.parametrize("marked", [True, False])
def test_bare_windows_launch(profile, monkeypatch, marked):
    from isycode import tui

    if marked:
        (profile / ".isyroot").touch()
    project = profile / "ISyCode-Trabajo"
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(tui, "TUIApp", discover_workspace_identity)
    monkeypatch.setattr(launcher, "_run_tui", lambda app: app.workspace_root)
    assert launcher.main([]) == project
    assert Path.cwd() == profile
    assert (project / ".isyroot").read_bytes() == b""
    assert launcher.main([]) == project
    assert launcher.main(["tui"]) == discover_workspace_identity(profile).workspace_root
    assert (profile / ".isyroot").exists() == marked


def test_project_or_external_state_unchanged(profile, monkeypatch):
    other = profile / "other"
    other.mkdir()
    monkeypatch.chdir(other)
    assert launcher._home_workspace() is None
    monkeypatch.chdir(profile)
    monkeypatch.setattr(workspace_setup, "state_root", lambda: profile.parent / "state")
    assert launcher._home_workspace() is None
    assert not (profile / "ISyCode-Trabajo").exists()


@pytest.mark.parametrize("content", [None, b"owned"])
def test_preserves_existing_folder(profile, content):
    project = profile / "ISyCode-Trabajo"
    project.mkdir()
    marker = project / ".isyroot"
    if content is not None:
        marker.write_bytes(content)
    with pytest.raises((FileNotFoundError, ValueError)):
        launcher._home_workspace()
    assert (marker.read_bytes() if marker.exists() else None) == content


@pytest.mark.parametrize("location", [".", "ISyCode-Trabajo", "ISyCode-Trabajo/private"])
def test_refuses_private_destination(profile, monkeypatch, location):
    monkeypatch.setattr(workspace_setup, "state_root", lambda: profile / location)
    with pytest.raises(ValueError, match="overlaps"):
        launcher._home_workspace()
    assert not (profile / "ISyCode-Trabajo").exists()
