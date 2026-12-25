"""ISyMem en el IDE: el mismo programa que usan los demás agentes, con permiso del host."""
import asyncio, json, os, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import pytest

from core import isymem_cli, tool_execution
from core.policy import PolicyEngine
from core.runtime import RuntimeRegistry, ToolCall
from core.tool_execution import ToolExecutionService

pytestmark = pytest.mark.skipif(os.name == "nt", reason="fake program with a shebang")


@pytest.fixture
def bank(tmp_path, monkeypatch):
    """A fake isymem that writes down what it was asked."""
    program, log = tmp_path / "bin" / "isymem", tmp_path / "log"
    program.parent.mkdir()
    program.write_text(f"#!{sys.executable}\nimport json, os, sys\n"
                       f"open({str(log)!r}, 'a').write(json.dumps([os.environ.get('ISYMEM_AUTHOR'), *sys.argv[1:]]) + '\\n')\n"
                       "if '--fail=clave sk-1' in sys.argv: sys.exit('parece un secreto')\n"
                       "print('salida de', sys.argv[1])\n")
    program.chmod(0o755)
    monkeypatch.setenv("PATH", f"{program.parent}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.delenv("ISYCODE_IDE_SHARED_MEMORY", raising=False)
    tool_execution._MEMORY_GRANTS.clear()
    project = tmp_path / "proyecto"
    project.mkdir()
    service = ToolExecutionService(project, PolicyEngine(), RuntimeRegistry(project))
    service.conversation = "c1"
    service.asked = []

    async def approve(preview):
        service.asked.append(preview)
        return service.answer

    service.answer = True
    service.go = lambda name, mode="coder", who="adaption", **args: asyncio.run(service.execute(
        ToolCall(name, args, "x"), mode=mode, approve=approve, provider_recipient=who))
    service.log = lambda: [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    return service


def test_reading_asks_once_per_conversation_and_provider(bank):
    assert bank.go("isycode_isymem_recall", mode="plan", query="liberar disco", limit=3).stdout == "salida de recall"
    assert bank.go("isycode_isymem_recall", project="isycode").success
    assert len(bank.asked) == 1 and "adaption" in bank.asked[0].prepared_diff and "liberar disco" in bank.asked[0].prepared_diff
    assert bank.asked[0].approval_kind == "memory_disclosure"
    bank.go("isycode_isymem_recall", who="spur", slug="disk-limpieza")
    bank.conversation = "c2"
    bank.go("isycode_isymem_recall", query="x")
    assert len(bank.asked) == 3
    assert bank.log() == [
        ["isycode-ide", "recall", "--limit", "3", "--", "liberar disco"],
        ["isycode-ide", "project", "isycode"], ["isycode-ide", "project", "isycode", "--open", "--rules"],
        ["isycode-ide", "show", "disk-limpieza"], ["isycode-ide", "recall", "--limit", "6", "--", "x"]]


def test_a_refused_reading_runs_nothing(bank):
    bank.answer = False
    assert bank.go("isycode_isymem_recall", query="x").error_code == "USER_REJECTED"
    assert bank.log() == [] and not tool_execution._MEMORY_GRANTS


def test_every_note_is_shown_whole_and_approved(bank):
    done = bank.go("isycode_isymem_note", project="isycode", kind="fail", text="--rule=falso; rm -rf /", link="hub-isycode")
    assert done.success and "--rule=falso; rm -rf /" in bank.asked[0].prepared_diff
    assert bank.log() == [["isycode-ide", "add", "isycode", "--fail=--rule=falso; rm -rf /", "--link=hub-isycode"]]
    bank.go("isycode_isymem_note", kind="close", id="@fail#31cb", note="commit abc")
    assert bank.log()[-1][1:] == ["close", "31cb", "--note=commit abc"] and len(bank.asked) == 2
    bank.answer = False
    assert bank.go("isycode_isymem_note", project="isycode", kind="todo", text="x").error_code == "USER_REJECTED"
    assert bank.go("isycode_isymem_note", mode="plan", project="isycode", kind="todo", text="x").error_code == "PLAN_MODE_WRITE_DENIED"
    assert len(bank.log()) == 2


def test_what_isymem_refuses_reaches_the_model(bank):
    refused = bank.go("isycode_isymem_note", project="isycode", kind="fail", text="clave sk-1")
    assert refused.error_code == "ISYMEM_REFUSED" and "secreto" in refused.stderr


@pytest.mark.parametrize("arguments", [{"slug": "../x"}, {"slug": "--help"}, {"project": "a b"}, {"query": "x" * 900}])
def test_strange_names_never_reach_the_program(bank, arguments):
    assert bank.go("isycode_isymem_recall", **arguments).error_code == "INVALID_ARGUMENTS"
    assert bank.log() == []


def test_the_right_server_is_found_for_a_tool(monkeypatch):
    from core import isymcp_hub_client as hub
    monkeypatch.setattr(hub, "load_local_mcp_servers", dict)
    client = hub.ISyMCPHubClient(["hub"])

    async def call(name, arguments, *, timeout):
        if name == "hub_discover":
            return {"ok": True, "text": json.dumps({"matches": [{"server": "isymcp-disk", "tool": "disk_plan"}]})}
        if arguments["server"] == "isymcp-disk":
            return {"ok": True, "text": "{}"}
        return {"ok": False, "text": '{"error":{"code":"unknown_tool"}}'}

    monkeypatch.setattr(client, "call_hub_tool", call)
    assert "isymcp-disk" in asyncio.run(client.describe("isymcp", "disk_plan"))["text"]
