"""Bash as a first-class command: its name, who lets its output go and how it is shown."""
import asyncio
import json
import subprocess
import sys
from types import SimpleNamespace

import pytest

from core import desktop_tools
from core.ide_state import project_state
from core.runtime.base import ToolCall
from core.signature import COMMIT_TRAILER, PR_FOOTER, signed
from core.tool_settings import ToolSettings
from ui.thread import AgentWorker
from ui.tool_details import console_html, details_html, evidence_rows, output_html, plain_console

posix = pytest.mark.skipif(sys.platform == "win32", reason="Bash corre en Linux y macOS")


def ask(mode, switch, kind, answer=False):
    """What the worker does with one approval: (its answer, whether the person was asked)."""
    asked = []

    async def run():
        loop = asyncio.get_running_loop()
        worker = SimpleNamespace(_approval_lock=__import__("threading").Lock(), _cancelled=False, _loop=loop,
                                 _pending_approvals={}, approval_mode=mode, allow_bash_session=switch,
                                 progress=SimpleNamespace(emit=lambda _event: None))

        def emit(call_id, _tool, args, _diff):
            asked.append(args["approval_kind"])
            worker._pending_approvals[call_id].set_result(answer)
        worker.approval_requested = SimpleNamespace(emit=emit)
        call = ToolCall("bash", {}, "1")
        call.approval_kind = kind
        return await AgentWorker._handle_approval(worker, call)
    return asyncio.run(run()), bool(asked)


@pytest.mark.parametrize("mode", ["normal", "ask", "discover", "auto"])
@pytest.mark.parametrize("switch", [False, True])
@pytest.mark.parametrize("kind", ["bash", "share_output"])
def test_only_auto_with_its_switch_skips_the_windows(mode, switch, kind):
    answer, asked = ask(mode, switch, kind)
    free = mode == "auto" and switch
    assert asked is not free
    assert answer == (("conversation" if kind == "bash" else True) if free else False)


@pytest.mark.parametrize("kind", ["browser", "iphone", "subagent"])
def test_bash_session_does_not_authorize_other_actions(kind):
    assert ask("auto", True, kind) == (False, True)


@posix
def test_the_evidence_says_what_happened_with_the_output(tmp_path):
    async def run(bash_answer, share_answer):
        async def approve(preview):
            return bash_answer if preview.approval_kind == "bash" else share_answer
        return await desktop_tools.bash(tmp_path, {"command": "echo hola; exit 3"}, "1", "modelo", approve, lambda: True)

    shared = asyncio.run(run("conversation", True))
    assert (shared.success, shared.returncode, shared.stdout) == (False, 3, "hola\n")
    assert shared.evidence["command"]["approval"] == shared.evidence["command"]["output"] == "conversation"
    kept = asyncio.run(run(True, False))
    assert kept.error_code == "USER_REJECTED" and "hola" not in kept.stdout + kept.stderr
    assert (kept.evidence["command"]["approval"], kept.evidence["command"]["output"]) == ("once", "kept")


@posix
def test_the_old_name_still_works_and_stays_off_if_it_was_off(tmp_path):
    settings = ToolSettings(tmp_path)
    settings.path.parent.mkdir(parents=True)
    settings.path.write_text('{"host_bash": false, "grep": true}')
    assert not settings.enabled("bash")
    settings.set_enabled("bash", True)
    assert json.loads(settings.path.read_text()) == {"bash": True, "grep": True}
    assert "bash" in [tool["name"] for tool in settings.catalog()]

    from core.policy import PolicyEngine
    from core.runtime import RuntimeRegistry
    from core.tool_execution import ToolExecutionService
    service = ToolExecutionService(tmp_path, PolicyEngine(), RuntimeRegistry(tmp_path))
    service.desktop_enabled = True

    async def approve(_preview):
        return True
    result = asyncio.run(service.execute(ToolCall("host_bash", {"command": "echo hola"}, "1"), mode="coder", actor="AGENT",
                                         approve=approve, provider_recipient="modelo"))
    assert result.success and result.stdout == "hola\n"
    assert result.evidence["policy"]["tool"] == "bash" and result.evidence["policy"]["runtime"] == "bash"


@pytest.mark.parametrize("command,expected", [
    ("git push origin feat/x", True), ("cd ../otro && git -C . push -u origin HEAD", True), ("gh pr merge 190 --merge", True),
    ("git commit -m 'x'", False), ("git status; echo push", False), ("ls", False)])
def test_which_commands_talk_to_github(command, expected):
    assert desktop_tools.talks_to_github(command) is expected


def test_conversations_never_enter_the_repository(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / ".isycode-ide").mkdir()
    (project_state(tmp_path) / "conversations.sqlite3").write_text("privado")
    assert subprocess.run(["git", "-C", str(tmp_path), "status", "--porcelain"], capture_output=True, text=True).stdout == ""


def test_the_signature_goes_once_at_the_end():
    assert COMMIT_TRAILER.startswith("Co-Authored-By: ISyCode IDE <")
    assert signed("- cambio\n") == "- cambio\n\n" + PR_FOOTER
    assert signed(signed("- cambio")) == signed("- cambio") and signed("") == PR_FOOTER


def test_the_console_keeps_colours_and_drops_the_rest():
    text = "\x1b[1;31mFAILED\x1b[0m <b>\x1b[2K\x1b]0;titulo\x07 fin\r\n10%\r50%\r100%\n\x1b[38;5;82mverde\x1b[38;2;1;2;3mrgb\x07"
    shown = console_html(text)
    assert "FAILED</span> &lt;b&gt; fin" in shown and "font-weight:600" in shown and "titulo" not in shown
    assert "100%" in shown and "50%" not in shown and "#010203" in shown and "\x1b" not in shown and "\x07" not in shown
    assert plain_console(text).split("\n") == ["FAILED <b> fin", "100%", "verdergb"]
    assert console_html("\x1b[38;5m\x1b[38;2;1m\x1b[999999999999mx\x1b[") .endswith("x")  # cut sequences


def test_the_output_reads_as_json_or_diff_when_it_is():
    assert output_html('{"a":[1,"<x>"]}') == '{\n  &quot;a&quot;: [\n    1,\n    &quot;&lt;x&gt;&quot;\n  ]\n}'
    assert output_html("{no json}") == "{no json}"
    diff = output_html("--- a/x\n+++ b/x\n@@ -1 +1 @@\n-uno\n+dos <i>")
    assert diff.count("<span") == 5 and "+dos &lt;i&gt;" in diff
    assert "líneas antes" in output_html("\n".join(map(str, range(2000))))


def test_the_evidence_is_told_in_words_and_loses_nothing():
    evidence = {"actor": "AGENT", "events": "recorded", "command": {"cwd": "/x", "seconds": 1.5, "approval": "once", "output": "reviewed"},
                "policy": {"allowed": True, "mode": "coder", "tool": "bash", "runtime": "bash", "reason": "r"},
                "verification": {"status": "NOT_DEMONSTRATED", "reason": "r"}, "nuevo": {"dato": ["a", 2]}}
    before = json.dumps(evidence)
    rows = {label: value for label, value, _tone in evidence_rows(evidence)}
    assert rows["Quién"] == "El agente, en modo Coder" and rows["Dónde corrió"].startswith("Bash en tu PC")
    assert rows["Tu permiso"] == "Aprobado una vez" and rows["Su salida"] == "La revisaste y se mandó al modelo"
    assert "no demuestra" in rows["Verificación"] and rows["nuevo · dato"] == "a, 2"
    assert json.dumps(evidence) == before
    for odd in (None, {}, {"policy": "x", "command": [1], "verification": None}, {"actor": 3, "changeset": {"paths": ["a.py"], "status": "applied"}}):
        evidence_rows(odd)


def test_the_card_shows_the_console_and_the_json_on_request(qtbot):
    from ui.panels.chat import ToolCard
    card = ToolCard("bash", {"command": "seq 9"})
    qtbot.addWidget(card)
    card.set_result(True, "\n".join(map(str, range(1, 10))), "", {"actor": "AGENT"}, returncode=0)
    assert card.header_label.text() == "[>_] EXECUTE · Bash" and card.args_label.text() == "$ seq 9"
    assert "3 líneas más" in card.console.text() and not card.console.isHidden() and card.details.isHidden()
    card._toggle_expand()
    shown = card.detail_area.toPlainText()
    assert "$ seq 9" in shown and "El agente" in shown and '"actor"' not in shown and card.console.isHidden()
    card.raw_button.setChecked(True)
    assert json.loads(card.detail_area.toPlainText())["evidence"] == {"actor": "AGENT"}
    assert "<script" not in details_html("bash", {"command": "<script>"}, done=True, stdout="<script>", evidence={"<script>": "<script>"})
