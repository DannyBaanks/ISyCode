"""Un modelo que se equivoca no tira el trabajo del turno ni le pide permisos sin fin a la persona."""
import asyncio
import json

import pytest

from core.agent.providers import ProviderRegistry
from core.agent.providers.base import CompletionResponse, ProviderError, ProviderEvent
from core.agent.repeats import END, REFUSE, WARN, RepeatGuard
from core.agent.run import Agent, AgentContext
from core.policy import PolicyEngine
from core.runtime import RuntimeRegistry
from core.runtime.base import ExecutionResult, ToolCall
from core.secret_broker import SecretBroker


class Torpe:
    """Contesta según un guion: una excepción, un texto o una lista de llamadas."""
    config = None

    def __init__(self, *script):
        self.script, self.asked = list(script), []

    async def stream_completion(self, messages, tools=None):
        self.asked.append([dict(m) for m in messages])
        step = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        if isinstance(step, Exception):
            raise step
        if isinstance(step, str):
            if step:
                yield ProviderEvent("text", step)
            yield ProviderEvent("completed", response=CompletionResponse(step, None, "stop", None))
        else:
            calls = [ToolCall(name, args, f"c{i}") for i, (name, args) in enumerate(step)]
            yield ProviderEvent("completed", response=CompletionResponse("", calls, "tool_calls", None))

    async def close(self):
        pass

    def build_tool_messages(self, response, results):
        return [{"role": "tool", "tool_call_id": r["tool_call_id"], "content": r["content"]} for r in results]


def _turn(tmp_path, monkeypatch, provider, answer=lambda call: ExecutionResult(True, stdout="hecho")):
    broker = SecretBroker()
    registry = ProviderRegistry(broker, config_path=tmp_path / "config.yaml")
    folder = tmp_path / "proyecto"
    folder.mkdir()
    agent = Agent(AgentContext("falso", "m", "", str(folder), mode="coder"), registry, PolicyEngine(),
                  RuntimeRegistry(folder), broker)
    agent.provider = provider
    monkeypatch.setattr(agent, "_get_provider", lambda: provider)
    ran = []

    async def execute(call):
        ran.append(call)
        return answer(call)
    monkeypatch.setattr(agent, "_execute_tool", execute)

    async def go():
        return "".join([chunk async for chunk in agent.run("hola")])
    return asyncio.run(go()), ran


BROKEN = ProviderError("PROVIDER_TOOL_ARGUMENTS", "roto")
READ = [("navegador", {"accion": "leer", "args": {}})]
CLICK = [("navegador", {"accion": "click", "args": {"ref": "e2@g1"}})]


@pytest.mark.parametrize("bad", [BROKEN, "", '<tool_call>{"name":"navegador","arguments":{}}</tool_call>'])
def test_a_broken_answer_is_asked_again_and_the_work_done_stays(tmp_path, monkeypatch, bad):
    provider = Torpe(READ, bad, "El dato es 42.")
    text, ran = _turn(tmp_path, monkeypatch, provider)
    assert text.endswith("El dato es 42.") and len(ran) == 1
    assert provider.asked[-1][-1]["content"].startswith("[host] ")
    assert any(m["role"] == "tool" for m in provider.asked[-1])


def test_it_gives_up_after_two_corrections(tmp_path, monkeypatch):
    provider = Torpe(BROKEN)
    with pytest.raises(ProviderError):
        _turn(tmp_path, monkeypatch, provider)
    assert len(provider.asked) == 3


def test_the_same_click_on_a_still_page_stops_asking_the_person(tmp_path, monkeypatch):
    provider = Torpe(CLICK)
    with pytest.raises(ProviderError):
        _turn(tmp_path, monkeypatch, provider)
    last = json.loads(provider.asked[-1][-1]["content"])
    assert last["error_code"] == "REPEATED_ACTION"


def test_stopping_also_skips_the_rest_of_the_batch(tmp_path, monkeypatch):
    provider = Torpe(CLICK * END + READ, "Me atoré.")
    _, ran = _turn(tmp_path, monkeypatch, provider)
    assert len(ran) == REFUSE - 1
    assert json.loads(provider.asked[-1][-1]["content"])["error_code"] == "TURN_STOPPED"


def test_explaining_the_tool_protocol_is_not_a_request_to_retry(tmp_path, monkeypatch):
    explanation = "La etiqueta <tool_call> representa una llamada."
    provider = Torpe(explanation)
    text, ran = _turn(tmp_path, monkeypatch, provider)
    assert text == explanation and not ran and len(provider.asked) == 1


def test_only_a_few_of_those_clicks_reach_the_page(tmp_path, monkeypatch):
    provider = Torpe(*[CLICK] * (REFUSE + 1), "Me atoré.")
    text, ran = _turn(tmp_path, monkeypatch, provider)
    assert text.endswith("Me atoré.") and len(ran) == REFUSE - 1
    hints = [m for m in provider.asked[-1] if m["role"] == "tool" and "hint" in json.loads(m["content"])]
    assert len(hints) == REFUSE - WARN


def test_turning_pages_with_the_same_button_is_fine():
    guard = RepeatGuard()
    click = ToolCall("isycode_browser_click", {"ref": "e9@g1"}, "c")
    for page in range(END * 2):
        click = ToolCall("isycode_browser_click", {"ref": f"e9@g{page}"}, "c")
        assert guard.before(click) == 1
        read = ToolCall("isycode_browser_read", {}, "r")
        guard.before(read)
        guard.after(read, ExecutionResult(True, stdout=f"generation: {page} página {page}"))


def test_reading_again_the_same_page_does_not_reset_the_count():
    guard, seen = RepeatGuard(), []
    for turn in range(6):
        seen.append(guard.before(ToolCall("isycode_browser_click", {"ref": f"e9@g{turn}"}, "c")))
        read = ToolCall("isycode_browser_read", {}, "r")
        guard.before(read)
        guard.after(read, ExecutionResult(True, stdout=f"generation: {turn} [e9@g{turn}] igual"))
    assert seen[-1] >= WARN


def test_files_and_commands_are_not_counted():
    guard = RepeatGuard()
    assert [guard.before(ToolCall("bash", {"command": "make"}, "c")) for _ in range(20)] == [0] * 20
