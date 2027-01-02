"""Tests for ISyCode's universal install scripts (install.sh and install.ps1)."""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
posix_installer = pytest.mark.skipif(
    os.name != "posix",
    reason="install.sh requires a POSIX environment",
)


@posix_installer
def test_install_sh_syntax():
    """install.sh passes bash syntax validation."""
    script = ROOT / "install.sh"
    assert script.is_file(), "install.sh must exist at repo root"
    result = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True)
    assert result.returncode == 0, f"Syntax error in install.sh: {result.stderr}"


@posix_installer
def test_install_sh_help():
    """install.sh --help displays usage and available options."""
    script = ROOT / "install.sh"
    result = subprocess.run([str(script), "--help"], capture_output=True, text=True)
    assert result.returncode == 0
    assert "ISyCode — Instalador Universal" in result.stdout
    assert "-d, --dir" in result.stdout
    assert "-b, --branch" in result.stdout
    assert "--bin-dir" in result.stdout
    assert "--uninstall" in result.stdout


@posix_installer
def test_install_sh_unknown_flag():
    """install.sh fails with code 1 and error message on unknown flags."""
    script = ROOT / "install.sh"
    result = subprocess.run([str(script), "--unknown-flag-xyz"], capture_output=True, text=True)
    assert result.returncode != 0
    assert "Opción no reconocida" in result.stderr


@posix_installer
def test_install_sh_uninstall_workflow(tmp_path: Path):
    """--uninstall cleanly removes the launcher executable symlink."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    target_cmd = bin_dir / "isycode"

    script = ROOT / "install.sh"
    env = dict(os.environ, ISYCODE_BIN_DIR=str(bin_dir), HOME=str(tmp_path))

    # Case 1: uninstall when command does not exist
    res1 = subprocess.run([str(script), "--uninstall"], env=env, capture_output=True, text=True)
    assert res1.returncode == 0
    assert "No se encontró ningún enlace" in res1.stdout

    # Case 2: uninstall when symlink exists
    target_cmd.symlink_to(ROOT / "scripts" / "isycode")
    assert target_cmd.is_symlink()
    res2 = subprocess.run([str(script), "--uninstall"], env=env, capture_output=True, text=True)
    assert res2.returncode == 0
    assert "Se eliminó el enlace ejecutable" in res2.stdout
    assert not target_cmd.exists()


@posix_installer
def test_install_sh_reuses_clean_verified_checkout(tmp_path: Path):
    """A clean, verified existing checkout can be reused without cloning."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()

    # Create a mock target repo structure
    repo_copy = tmp_path / "mock-repo"
    repo_copy.mkdir()
    (repo_copy / "pyproject.toml").write_text('name = "isycode"\nversion = "1.0.0"\n', encoding="utf-8")
    scripts_dir = repo_copy / "scripts"
    scripts_dir.mkdir()
    isycode_script = scripts_dir / "isycode"
    isycode_script.write_text("#!/bin/sh\necho isycode-mock\n", encoding="utf-8")
    isycode_script.chmod(0o755)

    # Fake venv python
    venv_bin = repo_copy / ".venv" / "bin"
    venv_bin.mkdir(parents=True)
    python_bin = venv_bin / "python"
    python_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    python_bin.chmod(0o755)

    subprocess.run(["git", "init", "-q", str(repo_copy)], check=True)
    subprocess.run(["git", "-C", str(repo_copy), "remote", "add", "origin",
                    "git@github.com:DannyBaanks/ISyCode.git"], check=True)
    (repo_copy / ".gitignore").write_text(".venv/\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo_copy), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo_copy), "-c", "user.name=Installer Test",
                    "-c", "user.email=test@example.invalid", "commit", "-qm", "fixture"], check=True)

    script = ROOT / "install.sh"
    env = dict(os.environ, ISYCODE_BIN_DIR=str(bin_dir), HOME=str(tmp_path), NO_COLOR="1")

    # Run installer pointing to the mock repo as --dir and --bin-dir
    result = subprocess.run(
        [str(script), "--dir", str(repo_copy), "--bin-dir", str(bin_dir), "--no-modify-path"],
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, f"Installer failed: {result.stderr}\n{result.stdout}"
    assert "Entorno virtual y dependencias listas" in result.stdout
    assert "Comando enlazado en:" in result.stdout
    assert (bin_dir / "isycode").exists()


def test_install_ps1_content():
    """install.ps1 exists and defines expected PowerShell parameters and commands."""
    ps1 = ROOT / "install.ps1"
    assert ps1.is_file(), "install.ps1 must exist at repo root"
    content = ps1.read_text(encoding="utf-8")
    assert "param(" in content
    assert "$Dir" in content
    assert "$Branch" in content
    assert "$Uninstall" in content
    assert "ISyCode" in content


@posix_installer
@pytest.mark.parametrize("shell", ("bash", "pwsh"))
@pytest.mark.parametrize(("origin", "dirty", "local", "accepted"), (
    (None, False, False, False),
    ("https://github.com/other/isycode.git", False, False, False),
    ("https://github.com/other/isycode.git", False, True, False),
    ("ssh://git@github.com/DannyBaanks/ISyCode.git", False, False, True),
    ("git@github.com:DannyBaanks/ISyCode.git", True, False, False),
    ("git@github.com:DannyBaanks/ISyCode.git", True, True, True),
))
def test_installers_verify_existing_source_before_package_install(tmp_path, shell, origin, dirty, local, accepted):
    interpreter = shutil.which(shell)
    if interpreter is None:
        pytest.skip(f"{shell} unavailable")
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / "pyproject.toml").write_text('name = "isycode"\n', encoding="utf-8")
    launcher_dir = checkout / "scripts"
    launcher_dir.mkdir()
    launcher = launcher_dir / "isycode"
    launcher.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    launcher.chmod(0o755)
    (checkout / ".gitignore").write_text(".venv/\n", encoding="utf-8")
    preserved = checkout / "notes.txt"
    preserved.write_text("original", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(checkout)], check=True)
    git = ["git", "-C", str(checkout)]
    if origin is not None:
        subprocess.run([*git, "remote", "add", "origin", origin], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "-c", "user.name=Installer Test", "-c", "user.email=test@example.invalid",
                    "commit", "-qm", "fixture"], check=True)
    expected = "local notes" if dirty else "original"
    preserved.write_text(expected, encoding="utf-8")

    tools = tmp_path / "bin"
    tools.mkdir()
    marker = tmp_path / "package-install"
    # Run the real scripts and Git. Substitute only the package installer so
    # successful cases stay offline and demonstrate the dispatch decision.
    package_step = '#!/bin/sh\ncase "$*" in *install*) touch "$INSTALL_MARKER";; esac\nexit 0\n'
    if shell == "bash":
        uv = tools / "uv"
        uv.write_text(package_step, encoding="utf-8")
        uv.chmod(0o755)
        (checkout / ".venv" / "bin").mkdir(parents=True)
        command = [interpreter, str(ROOT / "install.sh"), "--dir", str(checkout),
                   "--no-modify-path", *(["--local"] if local else [])]
    else:
        venv = checkout / ".venv" / "Scripts"
        venv.mkdir(parents=True)
        # A trusted venv since acf_5d037487: without a pyvenv.cfg whose
        # home points outside the checkout, install.ps1 discards the planted
        # environment instead of dispatching the package install to it.
        (checkout / ".venv" / "pyvenv.cfg").write_text(
            "home = /usr/bin\n", encoding="utf-8")
        for name in ("python.exe", "isycode.exe"):
            binary = venv / name
            binary.write_text(package_step, encoding="utf-8")
            binary.chmod(0o755)
        command = [interpreter, "-NoProfile", "-NonInteractive", "-File", str(ROOT / "install.ps1"),
                   "-Dir", str(checkout), "-NoModifyPath", *(["-Local"] if local else [])]

    home = tmp_path / "home"
    home.mkdir()
    env = dict(os.environ, HOME=str(home), USERPROFILE=str(home), NO_COLOR="1",
               POWERSHELL_TELEMETRY_OPTOUT="1", INSTALL_MARKER=str(marker),
               PATH=str(tools) + os.pathsep + os.environ["PATH"], ISYCODE_BIN_DIR=str(tools))
    env.pop("ISYCODE_REPO_URL", None)
    env.pop("ISYCODE_DIR", None)
    result = subprocess.run(command, cwd=checkout if local else tmp_path, env=env,
                            capture_output=True, text=True, timeout=30, check=False)
    assert (result.returncode == 0) == accepted, result.stdout + result.stderr
    assert marker.exists() == accepted
    assert preserved.read_text(encoding="utf-8") == expected
    if accepted and local:
        assert "local explícito" in result.stdout
