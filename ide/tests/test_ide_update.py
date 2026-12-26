"""The button updates the checkout this IDE runs from, asking first and keeping local work."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from core.ide_update import CHECKOUT, update_ide

REPO = Path(__file__).resolve().parents[2]


def _git(folder, *args):
    return subprocess.run(["git", "-c", "user.name=f", "-c", "user.email=f@f", *args], cwd=folder,
                          check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def copies(tmp_path):
    origin, mine = tmp_path / "ISyCode.git", tmp_path / "mine"
    origin.mkdir()
    _git(origin, "init", "-q", "-b", "main")
    (origin / "src/isycode").mkdir(parents=True)
    (origin / "ide").mkdir()
    (origin / "src/isycode/updater.py").write_bytes((REPO / "src/isycode/updater.py").read_bytes())
    (origin / ".gitignore").write_text("__pycache__/\n")
    (origin / "ide/pyproject.toml").write_text("[project]\nname='x'\n")
    _git(origin, "add", "-A")
    _git(origin, "commit", "-qm", "uno")
    _git(tmp_path, "clone", "-q", str(origin), str(mine))
    pip = []

    def runner(argv, **options):
        if argv[0] == sys.executable:
            pip.append(argv)
            return subprocess.CompletedProcess(argv, 0, "", "")
        return subprocess.run(argv, **options)
    options = {"root": mine, "command_runner": runner, "allow_local_remotes": True, "official_repository": str(origin)}
    return origin, mine, pip, options


def _publish(origin):
    (origin / "ide/nuevo.py").write_text("x = 1\n")
    _git(origin, "add", "-A")
    _git(origin, "commit", "-qm", "dos")


def test_points_at_the_checkout_of_this_ide():
    assert CHECKOUT == REPO


def test_checking_changes_nothing_and_updating_uses_this_environment(copies):
    origin, mine, pip, options = copies
    assert update_ide(check_only=True, **options)[0] == "current"
    _publish(origin)
    status, words = update_ide(check_only=True, **options)
    assert status == "available" and "dos" in words and "isycode actualizar" not in words
    assert not (mine / "ide/nuevo.py").exists() and not pip
    assert update_ide(check_only=False, **options)[0] == "updated"
    assert (mine / "ide/nuevo.py").exists()
    assert pip == [[sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "-e", str(mine / "ide")]]


def test_own_commits_survive_with_a_union(copies):
    origin, mine, _pip, options = copies
    _publish(origin)
    (mine / "ide/mio.py").write_text("y = 1\n")
    _git(mine, "add", "-A")
    _git(mine, "commit", "-qm", "mío")
    assert update_ide(check_only=True, **options)[0] == "available"
    assert update_ide(check_only=False, **options)[0] == "updated"
    assert (mine / "ide/nuevo.py").exists() and (mine / "ide/mio.py").exists()


def test_a_copy_without_git_says_so(tmp_path):
    status, words = update_ide(check_only=True, root=tmp_path)
    assert status == "blocked" and "Git" in words


def test_sparse_install_reports_missing_engine(tmp_path):
    (tmp_path / ".git").mkdir()
    status, message = update_ide(check_only=True, root=tmp_path)
    assert status == "blocked" and "src/isycode/updater.py" in message
