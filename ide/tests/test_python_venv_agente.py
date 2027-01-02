import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import bash2, desktop_tools


def test_agent_env_apunta_al_python_del_lanzador():
    env = bash2.agent_env({"PATH": "/usr/bin:/bin"})
    assert env["ISYCODE_IDE_PYTHON"] == sys.executable
    assert env["PATH"].split(os.pathsep)[0] == str(Path(sys.executable).parent)
    if sys.prefix != sys.base_prefix:
        assert env["VIRTUAL_ENV"] == sys.prefix


def test_bash_del_agente_ve_el_venv(tmp_path):
    async def approve(_preview):
        return True
    result = asyncio.run(desktop_tools.bash(
        tmp_path, {"command": 'printf %s "$ISYCODE_IDE_PYTHON"; command -v python3'},
        "call-1", "modelo", approve, lambda: True))
    assert result.success, result.stderr
    assert sys.executable in result.stdout
    assert str(Path(sys.executable).parent / "python3") in result.stdout
