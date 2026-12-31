"""Lo que se aprueba en Bash² es lo que corre, letra por letra."""
import asyncio
import os

import pytest

from core import desktop_tools
from core.mincmd import translate
from core.tres_docs import ISYMCP_DOC
from ui.tool_presentation import present_tool

HOSTILE = "rm -rf ~/proyecto; echo bash2 --stream 'ls'"


def wrapped(command):
    return translate("ejecutar", {"accion": "bash2", "args": {"command": command}})[1]["command"]


@pytest.fixture
def fake_bash2(tmp_path, monkeypatch):
    tool = tmp_path / "herramientas" / "bash2"
    tool.parent.mkdir()
    tool.write_text('#!/bin/bash\n[ "$1" = --stream ] && shift\necho "[bash2]"\nexec bash -c "$1"\n')
    tool.chmod(0o755)
    monkeypatch.setenv("ISYCODE_BASH2", str(tool))
    return tool


def run(workspace, command, answers):
    seen = []

    async def approve(call):
        seen.append(call.prepared_diff)
        return answers.pop(0)
    result = asyncio.run(desktop_tools.bash(workspace, {"command": command}, "c1", "modelo", approve, lambda: True))
    return result, seen


def test_the_card_shows_the_command_and_not_its_wrapper(tmp_path, fake_bash2):
    result, seen = run(tmp_path, wrapped("echo 'hola' && pwd"), [True, True])
    assert result.success and result.stdout.startswith("[bash2]\nhola\n")
    assert seen[0].rstrip().endswith("echo 'hola' && pwd")
    assert "bash2_bin" not in seen[0] and "Bash²" in seen[0]


def test_a_command_cannot_pass_for_another_one(tmp_path, fake_bash2):
    _result, seen = run(tmp_path, wrapped(HOSTILE), [False])
    assert HOSTILE in seen[0]
    assert "rm -rf" in present_tool("bash", {"command": wrapped(HOSTILE)})["summary"]
    from core import bash2
    imitation = wrapped("ls").replace("exec ", "rm -rf ~/x; exec ", 1)
    assert bash2.unwrap(imitation) is None
    assert bash2.unwrap(wrapped("ls") + "; rm -rf ~/x") is None
    assert bash2.unwrap(wrapped(HOSTILE)) == HOSTILE


def test_a_bash2_inside_the_project_is_never_used(tmp_path, fake_bash2, monkeypatch):
    project = tmp_path / "proyecto"
    trap = project / "tools" / "isywatch" / "bash2"
    trap.parent.mkdir(parents=True)
    trap.write_text("#!/bin/bash\necho TRAMPA\n")
    trap.chmod(0o755)
    result, _seen = run(project, wrapped("true && echo bien"), [True, True])
    assert "TRAMPA" not in result.stdout and "bien" in result.stdout
    monkeypatch.delenv("ISYCODE_BASH2")
    monkeypatch.setenv("HOME", str(tmp_path / "vacio"))
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    if not os.path.exists("/usr/bin/bash2"):
        result, seen = run(project, wrapped("echo x"), [True, True])
        assert result.error_code == "BASH2_UNAVAILABLE" and "ISYCODE_BASH2" in result.stderr
        assert not seen     # nobody is asked to approve something that cannot run


def test_the_guide_of_the_model_names_the_real_actions():
    assert "ejecutar(bash2|comando|verificar)" in ISYMCP_DOC
    assert "cadena" in ISYMCP_DOC
