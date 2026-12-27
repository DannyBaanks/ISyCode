"""Calls to the model: the real cause, waiting and retrying, pacing, and a context that fits."""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest

import core.agent.run as run_module
from core.agent.providers.base import CompletionResponse, ProviderConfig, ProviderEvent, ToolCall
from core.agent.providers.failures import ProviderHTTPError, http_failure, retry_wait, stream_failure
from core.agent.providers.openai import OpenAIProvider
from core.agent.providers.pace import Pace
from core.conversations import wire_family
from core.mincmd import compact_history, page_lines, translate
from core.model_facts import facts_of, lookup, remember
from core.secret_broker import SecretBroker
from tests.test_swarm2_core import _collect, _make_agent, _SequenceProvider

ADAPTION = ProviderConfig("Adaption", "openai-compatible", "qwen4-35b-a3b", "https://api.prod.adaptionlabs.ai/api/v1")
SPUR = ProviderConfig("SPUR", "openai-compatible", "spur-deepseek-v4", "https://ai.spuric.com/v1")
LIMIT = b'{"error":{"message":"Inference rate limit reached for this user; retry after 60 seconds"}}'


@pytest.mark.parametrize("config, status, body, kind, words", [
    (ADAPTION, 429, LIMIT, "rate", "esperar 60 s"),
    (ADAPTION, 400, LIMIT, "rate", "tokens por minuto de tu cuenta"),          # this gateway sends its limit as a 400
    (SPUR, 402, b'{"error":"purchased credit only"}', "credit", "saldo"),
    (SPUR, 404, b"", "model", "no tiene disponible el modelo spur-deepseek-v4"),
    (SPUR, 401, b"", "key", "clave API"),
    (SPUR, 403, b"", "access", "permiso"),
    (SPUR, 400, b'{"error":{"code":"context_length_exceeded","message":"x"}}', "context", "ya no cabe"),
    (SPUR, 503, b"", "server", "falló"),
])
def test_an_error_says_its_cause(config, status, body, kind, words):
    error = http_failure(config, status, {}, body)
    assert error.kind == kind and words in str(error)


def test_the_body_of_an_error_is_never_shown():
    error = http_failure(SPUR, 400, {}, b'{"error":{"message":"bad key sk-secreto in the prompt: hola"}}')
    assert "secreto" not in str(error) and "hola" not in str(error)


def test_waits_what_the_provider_asks_and_gives_up_on_what_waiting_cannot_fix():
    assert retry_wait(http_failure(ADAPTION, 429, {"retry-after": "60"}, b""), 0) == 60
    assert retry_wait(http_failure(ADAPTION, 429, {"retry-after": "3600"}, b""), 0) is None
    assert retry_wait(http_failure(SPUR, 402, {}, b""), 0) is None
    assert retry_wait(httpx.ReadTimeout(""), 0) == 5
    assert retry_wait(httpx.ReadTimeout(""), 180) is None  # reconnection window used up
    assert stream_failure(SPUR, {"message": "rate limit"}).kind == "rate"


class _Script(_SequenceProvider):
    """Each step is the events of one answer; an exception ends it there."""

    def __init__(self, *steps):
        super().__init__([])
        self.steps = list(steps)

    async def stream_completion(self, messages, tools=None):
        self.seen_messages.append(json.loads(json.dumps(messages)))
        for event in self.steps.pop(0):
            if isinstance(event, Exception):
                raise event
            yield event


def _done(text="", calls=None, usage=None):
    return ProviderEvent("completed", response=CompletionResponse(text, calls, "stop", usage=usage))


@pytest.fixture
def no_waiting(monkeypatch):
    pauses = []

    async def pause(self, seconds, why, **kw):
        pauses.append((seconds, why))
    monkeypatch.setattr(run_module.Agent, "_pause", pause)
    monkeypatch.setattr(run_module, "PACE", Pace())
    return pauses


def test_a_rate_limit_waits_and_the_turn_goes_on(tmp_path, no_waiting):
    limit = http_failure(ADAPTION, 429, {"retry-after": "60"}, LIMIT)
    provider = _Script([limit], [ProviderEvent("text", "listo"), _done("listo")])
    assert asyncio.run(_collect(_make_agent(tmp_path, provider).run("hola"))) == "listo"
    assert no_waiting[0][0] == 60 and "límite" in no_waiting[0][1]


def test_a_cut_answer_continues_without_repeating(tmp_path, no_waiting):
    provider = _Script([ProviderEvent("text", "uno "), httpx.ReadError("")],
                       [ProviderEvent("text", "dos"), _done("dos")])
    assert asyncio.run(_collect(_make_agent(tmp_path, provider).run("cuenta"))) == "uno dos"
    assert provider.seen_messages[1][-2] == {"role": "assistant", "content": "uno "}


def test_a_model_that_never_answers_is_not_asked_twice(tmp_path, no_waiting):
    with pytest.raises(httpx.ReadTimeout):
        asyncio.run(_collect(_make_agent(tmp_path, _Script([httpx.ReadTimeout("")])).run("hola")))
    provider = _Script([ProviderEvent("text", "a"), httpx.ReadTimeout("")], [ProviderEvent("text", "b"), _done("b")])
    assert asyncio.run(_collect(_make_agent(tmp_path, provider).run("hola"))) == "ab"


def test_no_credit_is_told_at_once(tmp_path, no_waiting):
    provider = _Script([http_failure(SPUR, 402, {}, b"")])
    with pytest.raises(ProviderHTTPError, match="saldo"):
        asyncio.run(_collect(_make_agent(tmp_path, provider).run("hola")))
    assert no_waiting == []


def test_a_conversation_that_no_longer_fits_is_shortened_and_sent_again(tmp_path, no_waiting):
    provider = _Script([http_failure(SPUR, 413, {}, b"")], [ProviderEvent("text", "ok"), _done("ok")])
    history = [{"role": "user", "content": "mira"}]
    for number in range(20):
        history += [{"role": "assistant", "content": None, "tool_calls": [
                        {"id": f"c{number}", "type": "function", "function": {"name": "read", "arguments": "{}"}}]},
                    {"role": "tool", "tool_call_id": f"c{number}", "content": "dato " * 2000}]
    history.append({"role": "assistant", "content": "visto"})
    agent = _make_agent(tmp_path, provider, history=history)
    assert asyncio.run(_collect(agent.run("sigue"))) == "ok"
    first, second = (len(json.dumps(messages)) for messages in provider.seen_messages)
    assert second < first * 0.6


def test_pace_learns_the_cap_from_a_refusal_and_waits_for_room():
    now = [0.0]
    pace = Pace(clock=lambda: now[0])
    pace.sent(ADAPTION, 45_000)
    now[0] = 10
    pace.sent(ADAPTION, 46_000)
    assert pace.delay(ADAPTION, 46_000) == 0  # nothing is assumed before a refusal
    pace.refused(ADAPTION, 46_000)
    now[0] = 15
    assert 40 < pace.delay(ADAPTION, 46_000) < 50  # when the first 45k leave the minute
    assert pace.budget(ADAPTION) < 30_000
    assert pace.delay(SPUR, 46_000) == 0


def test_a_small_refusal_teaches_nothing():
    pace = Pace(clock=lambda: 0.0)
    pace.sent(SPUR, 200)
    pace.refused(SPUR, 200)
    assert pace.ceiling(SPUR) is None


# -- the wire ---------------------------------------------------------------------------

def _provider(handler, config=ADAPTION):
    broker = SecretBroker()
    broker.get = lambda _name: "clave-de-prueba"
    provider = OpenAIProvider(config, broker)
    provider.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return provider


async def _events(provider):
    try:
        return [event async for event in provider.stream_completion([{"role": "user", "content": "hola"}])]
    finally:
        await provider.close()


def test_a_server_without_usage_still_answers():
    seen = []

    def handler(request):
        body = json.loads(request.content)
        seen.append("stream_options" in body)
        if seen[-1]:
            return httpx.Response(400, json={"error": {"message": "unknown field stream_options"}})
        chunk = {"choices": [{"delta": {"content": "hola"}, "finish_reason": "stop"}]}
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              text=f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n")
    events = asyncio.run(_events(_provider(handler)))
    assert seen == [True, False] and events[-1].response.content == "hola"


def test_null_tool_calls_and_fragments_without_index_are_read():
    chunks = [{"choices": [{"delta": {"content": "voy", "tool_calls": None}}]},
              {"choices": [{"delta": {"tool_calls": [{"id": "c1", "function": {"name": "read", "arguments": '{"path": '}}]}}]},
              {"choices": [{"delta": {"tool_calls": [{"function": {"arguments": '"a.py"}'}}]}, "finish_reason": "tool_calls"}]}]
    text = "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks) + "data: [DONE]\n\n"
    events = asyncio.run(_events(_provider(lambda request: httpx.Response(200, text=text))))
    call = events[-1].response.tool_calls[0]
    assert (call.name, call.arguments) == ("read", {"path": "a.py"})


# -- context ------------------------------------------------------------------------------

def test_compaction_never_touches_what_the_person_wrote():
    said = "instrucción importante " * 2000
    messages = [{"role": "system", "content": "s"}, {"role": "user", "content": said}]
    for number in range(12):
        messages += [{"role": "assistant", "content": None, "tool_calls": [
                          {"id": f"c{number}", "type": "function", "function": {"name": "read", "arguments": '{"path": "a.py"}'}}]},
                     {"role": "tool", "tool_call_id": f"c{number}", "content": f"línea {number}\n" * 3000}]
    messages.append({"role": "user", "content": "sigue"})
    short = compact_history(messages, 20_000)
    short = short[0] if isinstance(short, tuple) else short
    assert [m["content"] for m in short if m["role"] == "user"] == [said, "sigue"]
    assert len(json.dumps(short)) < len(json.dumps(messages)) / 2
    for message in short:
        for call in message.get("tool_calls") or []:
            json.loads(call["function"]["arguments"])


def test_a_long_file_is_read_by_pages():
    text = "\n".join(f"línea {number}" for number in range(1, 5001))
    first = page_lines(text, 1, 400)
    assert "línea 400" in str(first) and "línea 401" not in str(first)
    assert "línea 4000" in str(page_lines(text, 3990, 20))


def test_arguments_written_as_text_are_understood():
    name, args = translate("leer", {"accion": "archivo", "args": '{"path": "a.py"}'})[:2]
    assert args["path"] == "a.py" and name == "read"


def test_providers_with_the_same_format_share_the_steps():
    assert wire_family("openai") == wire_family("openai-compatible") == wire_family("nvidia")
    assert wire_family("google") != wire_family("openai")


# -- what the provider publishes ------------------------------------------------------------

def test_window_and_prices_come_from_the_provider_list(tmp_path, monkeypatch):
    monkeypatch.setattr("core.model_facts.state_home", lambda: tmp_path)
    remember("Adaption", [{"id": "qwen4-35b-a3b", "max_input_tokens": 1_048_576, "max_output_tokens": 1_048_576}])
    remember("SPUR", [{"id": "spur-glm-5-3", "context_length": 1_048_576,
                       "pricing": {"prompt": "0.0000000665", "completion": "0.00000133"}}])
    assert lookup("Adaption", "qwen4-35b-a3b")["context"] == 1_048_576
    assert lookup("SPUR", "spur-glm-5-3")["price_out"] == pytest.approx(1.33)
    assert facts_of({"id": "x", "context_length": "mucho"}) == {}


def test_an_output_as_large_as_the_window_is_not_proposed():
    from core.model_profiles import parse_models_api
    row = {"id": "m", "max_input_tokens": 1_048_576, "max_output_tokens": 1_048_576}
    assert set(parse_models_api({"data": [row]}, "m", "https://x/models")) == {"context_window"}


def test_tool_call_is_kept_when_only_the_next_answer_fails(tmp_path, no_waiting):
    (tmp_path / "a.txt").write_text("dato", encoding="utf-8")
    provider = _Script([_done("", [ToolCall("c1", "read", {"path": "a.txt"})])], [http_failure(SPUR, 402, {}, b"")])
    agent = _make_agent(tmp_path, provider)
    with pytest.raises(ProviderHTTPError):
        asyncio.run(_collect(agent.run("lee a.txt")))
    assert any(message.get("role") == "tool" for message in agent.messages)
