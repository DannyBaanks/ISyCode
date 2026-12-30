"""The efforts each provider publishes: read, kept, chosen and really sent. No account is used."""
from __future__ import annotations

import asyncio
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core import efforts
from core.agent.providers.failures import ProviderHTTPError
from core.agent.providers.registry import ProviderRegistry
from core.model_profiles import ModelProfileStore
from core.provider_service import ProviderService
from core.secret_broker import SecretBroker
from core.subscriptions import SubscriptionService

FIXTURES = Path(__file__).parent / "fixtures" / "efforts"


def recorded(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def ids(provider, model):
    known = efforts.lookup(provider, model)
    return known.state, known.ids(), known.default


# -- reading ------------------------------------------------------------------

@pytest.mark.parametrize("file, model, expected", [
    ("codex_model_list.json", "gpt-6.3-astra", ("levels", ("low", "medium", "high", "xhigh", "max", "ultra", "persistent"), "low")),
    ("codex_model_list.json", "gpt-5.5", ("levels", ("low", "medium", "high", "xhigh"), "medium")),
    ("anthropic_models.json", "claude-opus-5-5", ("levels", ("low", "medium", "high", "xhigh", "max"), "")),
    ("anthropic_models.json", "claude-opus-4-6", ("levels", ("low", "medium", "high", "max"), "")),
    ("anthropic_models.json", "claude-haiku-4-5", ("none", (), "")),
    ("openrouter_models.json", "openai/gpt-6-astra", ("levels", ("none", "low", "medium", "high", "xhigh"), "medium")),
    ("openrouter_models.json", "x/obligado", ("levels", ("low", "high"), "high")),
    ("openrouter_models.json", "x/sin-lista", ("silent", (), "")),
    ("openrouter_models.json", "x/sin-seleccion", ("none", (), "")),
    ("openrouter_models.json", "meta-llama/llama-4", ("silent", (), "")),
    ("xai_models.json", "grok-420-reasoning", ("levels", ("low", "medium", "high", "xhigh"), "high")),
    ("xai_models.json", "grok-4-fast", ("silent", (), "")),
    ("deepseek_models.json", "deepseek-v4-pro", ("levels", ("low", "high", "max"), "high")),
    ("mistral_models.json", "mistral-large-4", ("levels", ("none", "high"), "")),
    ("mistral_models.json", "magistral-medium", ("none", (), "")),
    ("mistral_models.json", "codestral", ("silent", (), "")),
    ("venice_models.json", "zai-org-glm-5-1", ("levels", ("none", "low", "medium", "high"), "low")),
    ("venice_models.json", "venice-uncensored", ("none", (), "")),
    ("vercel_models.json", "anthropic/claude-sonnet-5", ("levels", ("low", "medium", "high", "xhigh", "max"), "")),
    ("vercel_models.json", "x/solo-interruptor", ("none", (), "")),
    ("lmstudio_models.json", "google/gemma-4-26b-a4b", ("levels", ("off", "on"), "on")),
    ("lmstudio_models.json", "deepseek/deepseek-r1", ("none", (), "")),
    ("sin_niveles_models.json", "gpt-6-astra", ("silent", (), "")),
    ("sin_niveles_models.json", "kimi-k3.1-pro", ("silent", (), "")),
])
def test_each_provider_is_read_as_it_publishes(file, model, expected):
    data = recorded(file)
    efforts.remember("p", data.get("data") or data.get("models"))
    assert ids("p", model) == expected


def test_nothing_is_known_before_asking():
    assert ids("p", "claude-opus-5-5") == ("unknown", (), "")
    assert efforts.to_send("p", "claude-opus-5-5", "") == ""


def test_words_nobody_foresaw_keep_the_order_and_the_note_of_the_provider():
    efforts.remember("p", [{"model": "m", "defaultReasoningEffort": "tibio", "supportedReasoningEfforts": [
        {"reasoningEffort": "helado", "description": "Casi nada"}, {"reasoningEffort": "tibio"}, {"reasoningEffort": "volcánico"},
        {"reasoningEffort": "ardiente"}, {"reasoningEffort": "<b>x</b>"}, {"reasoningEffort": 7}, "roto", None]}])
    known = efforts.lookup("p", "m")
    assert known.ids() == ("helado", "tibio", "ardiente")  # what could not travel safely is left out
    assert (known.levels[0].note, known.levels[2].label, known.default) == ("Casi nada", "Ardiente", "tibio")


@pytest.mark.parametrize("item", [
    {"id": "m", "reasoning_efforts": "high"}, {"id": "m", "capabilities": ["reasoning"]}, {"id": "m", "effort": "high"},
    {"id": "m", "reasoning": "yes"}, {"id": "m", "capabilities": {"effort": True}}, {"id": "m", "thinking": True},
])
def test_other_shapes_say_nothing_and_break_nothing(item):
    efforts.remember("p", [item, None, "x", {"id": 3}])
    assert ids("p", "m")[0] == "silent"


def test_a_broken_cache_is_the_same_as_none():
    efforts._path().parent.mkdir(parents=True, exist_ok=True)
    for text in ("{", "[]", '{"p": []}', '{"p": {"models": {"m": {"levels": "x"}}}}'):
        efforts._path().write_text(text, encoding="utf-8")
        efforts._read.cache_clear()
        assert not efforts.lookup("p", "m").levels
    efforts.remember("p", recorded("deepseek_models.json")["data"])
    assert efforts.lookup("p", "deepseek-v4-pro").levels


# -- a provider of our own ------------------------------------------------------

class Peer:
    """A local HTTP server with recorded answers. It keeps what it is sent."""

    def __init__(self):
        self.answers: dict[str, tuple[int, object]] = {}
        self.sent: list[tuple[str, dict]] = []
        peer = self

        class Handler(BaseHTTPRequestHandler):
            def _answer(self):
                size = int(self.headers.get("content-length") or 0)
                body = json.loads(self.rfile.read(size)) if size else {}
                path = self.path.split("?")[0]
                peer.sent.append((path, body))
                status, answer = peer.answers.get(path, (404, {}))
                if callable(answer):
                    answer = answer(body)
                data = answer if isinstance(answer, bytes) else json.dumps(answer).encode()
                self.send_response(status)
                self.send_header("content-type", "text/event-stream" if isinstance(answer, bytes) else "application/json")
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = _answer

            def log_message(self, *_args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.root = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def body(self, path):
        return next(body for sent, body in reversed(self.sent) if sent == path)

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def peer():
    peer = Peer()
    yield peer
    peer.close()


@pytest.fixture
def registry():
    return ProviderRegistry(SecretBroker())


def choose(provider, model, level):
    ModelProfileStore().set_field(provider, model, "reasoning_effort", level)


async def drain(provider):
    try:
        return [event async for event in provider.stream_completion([{"role": "user", "content": "hola"}])]
    finally:
        await provider.close()


STREAM = b'data: {"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'


def test_the_list_the_ide_already_asks_for_brings_the_efforts(peer, registry):
    peer.answers["/v1/models"] = (200, recorded("openrouter_models.json"))
    registry.add("OR", "openai-compatible", "openai/gpt-6-astra", endpoint=peer.root + "/v1", api_key="k")
    report = asyncio.run(ProviderService(registry).inspect("OR"))
    assert report.state == "catalog_available"
    assert ids("OR", "openai/gpt-6-astra")[1] == ("none", "low", "medium", "high", "xhigh")


def test_the_choice_belongs_to_one_model_and_travels_in_every_request(peer, registry):
    peer.answers.update({"/v1/models": (200, recorded("openrouter_models.json")), "/v1/chat/completions": (200, STREAM)})
    registry.add("OR", "openai-compatible", "openai/gpt-6-astra", endpoint=peer.root + "/v1", api_key="k")
    asyncio.run(ProviderService(registry).load_efforts("OR", "openai/gpt-6-astra"))
    choose("OR", "openai/gpt-6-astra", "xhigh")
    for _ in range(2):
        asyncio.run(drain(registry.get("OR", "openai/gpt-6-astra")))
        assert peer.body("/v1/chat/completions")["reasoning_effort"] == "xhigh"
    asyncio.run(drain(registry.get("OR", "x/obligado")))
    assert "reasoning_effort" not in peer.body("/v1/chat/completions")
    ModelProfileStore().clear_field("OR", "openai/gpt-6-astra", "reasoning_effort")
    asyncio.run(drain(registry.get("OR", "openai/gpt-6-astra")))
    assert "reasoning_effort" not in peer.body("/v1/chat/completions")


def test_a_level_that_the_provider_took_away_is_not_sent(registry):
    registry.add("OR", "openai-compatible", "x/obligado", endpoint="https://example.com/v1", api_key="k")
    choose("OR", "x/obligado", "high")
    efforts.remember("OR", recorded("openrouter_models.json")["data"])
    assert registry.get_config("OR").reasoning_effort == "high"
    efforts.remember("OR", [{"id": "x/obligado", "reasoning": {"supported_efforts": ["medium", "low"]}}])
    assert registry.get_config("OR").reasoning_effort == ""
    efforts.remember("OR", [{"id": "x/obligado", "reasoning": {"mandatory": True}}])
    assert registry.get_config("OR").reasoning_effort == ""


def test_what_was_written_by_hand_still_travels_when_the_provider_is_silent(registry):
    registry.add("NV", "nvidia", "some/model", api_key="k")
    choose("NV", "some/model", "high")
    assert registry.get_config("NV").reasoning_effort == "high"
    efforts.remember("NV", [{"id": "some/model"}])
    assert registry.get_config("NV").reasoning_effort == "high"


@pytest.mark.parametrize("model, level, wire", [("gpt-oss", "high", "high"), ("gemma4", "false", False), ("gemma4", "true", True)])
def test_ollama_is_asked_model_by_model_and_gets_its_own_values(peer, registry, model, level, wire):
    cards = recorded("ollama_show.json")
    peer.answers.update({"/api/show": (200, lambda body: cards[body["model"]]),
                         "/api/chat": (200, b'{"message":{"content":"ok"},"done":true}\n')})
    registry.add("Ollama", "ollama", model, endpoint=peer.root)
    known = asyncio.run(ProviderService(registry).load_efforts("Ollama", model))
    assert level in known.ids()
    choose("Ollama", model, level)
    asyncio.run(drain(registry.get("Ollama")))
    assert peer.body("/api/chat")["think"] is wire if isinstance(wire, bool) else peer.body("/api/chat")["think"] == wire
    for other, state in (("llama3.1", "none"), ("viejo", "silent")):
        assert asyncio.run(ProviderService(registry).load_efforts("Ollama", other)).state == state
    assert efforts.lookup("Ollama", model).state == "levels"  # one answer does not erase another


def test_lm_studio_is_read_from_its_own_list(peer, registry):
    peer.answers.update({"/v1/models": (200, {"data": [{"id": "google/gemma-4-26b-a4b"}]}),
                         "/api/v1/models": (200, recorded("lmstudio_models.json"))})
    registry.add("LM", "openai-compatible", "google/gemma-4-26b-a4b", endpoint=peer.root + "/v1", auth="none")
    asyncio.run(ProviderService(registry).inspect("LM"))
    assert ids("LM", "google/gemma-4-26b-a4b") == ("levels", ("off", "on"), "on")


def test_without_network_the_last_answer_stays(peer, registry):
    peer.answers["/v1/models"] = (200, recorded("xai_models.json"))
    registry.add("xAI", "openai-compatible", "grok-420-reasoning", endpoint=peer.root + "/v1", api_key="k", timeout=2)
    service = ProviderService(registry)
    before = asyncio.run(service.load_efforts("xAI", "grok-420-reasoning"))
    for failure in ((500, {}), (401, {}), (200, b"<html>")):
        peer.answers["/v1/models"] = failure
        with pytest.raises(ValueError):
            asyncio.run(service.load_efforts("xAI", "grok-420-reasoning"))
        assert efforts.lookup("xAI", "grok-420-reasoning") == before
    registry.add("Ollama", "ollama", "gpt-oss", endpoint="http://127.0.0.1:9")
    with pytest.raises(httpx.HTTPError):
        asyncio.run(service.load_efforts("Ollama", "gpt-oss"))
    assert efforts.lookup("Ollama", "gpt-oss").state == "unknown"


def test_anthropic_gets_it_inside_output_config(peer, registry):
    events = [
        ("message_start", {"message": {"id": "m", "type": "message", "role": "assistant", "model": "claude-opus-5-5", "content": [],
                                       "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}}}),
        ("content_block_start", {"index": 0, "content_block": {"type": "text", "text": ""}}),
        ("content_block_delta", {"index": 0, "delta": {"type": "text_delta", "text": "ok"}}),
        ("content_block_stop", {"index": 0}),
        ("message_delta", {"delta": {"stop_reason": "end_turn", "stop_sequence": None}, "usage": {"output_tokens": 1}}),
        ("message_stop", {})]
    peer.answers["/v1/messages"] = (200, b"".join(
        f"event: {name}\ndata: {json.dumps({'type': name, **data})}\n\n".encode() for name, data in events))
    registry.add("Claude", "anthropic", "claude-opus-5-5", endpoint=peer.root + "/v1", api_key="k")
    efforts.remember("Claude", recorded("anthropic_models.json")["data"])
    choose("Claude", "claude-opus-5-5", "max")
    asyncio.run(drain(registry.get("Claude")))
    assert peer.body("/v1/messages")["output_config"] == {"effort": "max"}
    ModelProfileStore().clear_field("Claude", "claude-opus-5-5", "reasoning_effort")
    asyncio.run(drain(registry.get("Claude")))
    assert "output_config" not in peer.body("/v1/messages")


def test_an_older_anthropic_sdk_still_carries_it(registry):
    from core.agent.providers.anthropic import _effort
    registry.add("Claude", "anthropic", "m", api_key="k")
    choose("Claude", "m", "low")
    config = registry.get_config("Claude")
    assert _effort(config, {"output_config": 1}) == {"output_config": {"effort": "low"}}
    assert _effort(config, {}) == {"extra_body": {"output_config": {"effort": "low"}}}


def test_gemini_written_by_hand_goes_as_its_thinking_level(peer, registry):
    done = b'data: {"candidates":[{"content":{"parts":[{"text":"ok"}]},"finishReason":"STOP"}]}\n\n'
    peer.answers["/v1beta/models/gemini-3-pro:streamGenerateContent"] = (200, done)
    registry.add("G", "google", "gemini-3-pro", endpoint=peer.root + "/v1beta", api_key="k")
    choose("G", "gemini-3-pro", "low")
    asyncio.run(drain(registry.get("G")))
    sent = peer.body("/v1beta/models/gemini-3-pro:streamGenerateContent")
    assert sent["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "low"}


def test_a_refused_effort_is_named_with_the_way_out(peer, registry):
    peer.answers["/v1/chat/completions"] = (400, {"error": {"message": "model m does not support reasoning_effort high"}})
    registry.add("X", "openai-compatible", "m", endpoint=peer.root + "/v1", api_key="k")
    choose("X", "m", "high")
    with pytest.raises(ProviderHTTPError) as failure:
        asyncio.run(drain(registry.get("X")))
    assert failure.value.kind == "effort"
    assert "«high»" in failure.value.public_message and "Automático" in failure.value.public_message


# -- the official CLIs ------------------------------------------------------------

CODEX = r'''#!/usr/bin/python3
import json, os, sys
for line in sys.stdin:
    request = json.loads(line)
    method = request.get('method')
    if method == 'initialize': result = {'codexHome': os.environ['CODEX_HOME'], 'userAgent': 'fixture'}
    elif method == 'account/read': result = {'account': {'type': 'chatgpt', 'planType': 'plus'}}
    elif method == 'model/list': result = json.load(open(CATALOG))
    elif method == 'thread/start': result = {'thread': {'id': 'thread', 'environments': []}}
    elif method == 'turn/start':
        open(SENT, 'w').write(json.dumps(request['params']))
        result = {'turn': {'id': 'turn'}}
    else: continue
    print(json.dumps({'id': request['id'], 'result': result}), flush=True)
    if method == 'turn/start':
        print(json.dumps({'id': 'server-call', 'method': 'item/tool/call', 'params': {
            'threadId': 'thread', 'turnId': 'turn', 'callId': 'c', 'tool': 'write', 'arguments': {}}}), flush=True)
'''
CLAUDE = r'''#!/usr/bin/python3
import json, sys
open(SENT, 'a').write(json.dumps(sys.argv[1:]) + '\n')
if 'auth' in sys.argv: print(json.dumps({'loggedIn': True, 'authMethod': 'claude.ai'}))
elif 'stream-json' in sys.argv:
    assert json.loads(sys.stdin.readline())['request'] == {'subtype': 'initialize'}
    print('not json'); print(json.dumps({'type': 'system'})); print(json.dumps(json.load(open(CATALOG))))
else:
    sys.stdin.read(); print(json.dumps({'structured_output': {'text': 'ok', 'tool_calls': []}}))
'''


def cli(tmp_path, kind, script, catalog):
    sent = tmp_path / "sent"
    path = tmp_path / "cli"
    path.write_text(script.replace("CATALOG", repr(str(FIXTURES / catalog))).replace("SENT", repr(str(sent))))
    path.chmod(0o755)
    SubscriptionService().configure(kind, str(path))
    return sent


def test_codex_publishes_them_and_gets_the_choice_in_its_turn(tmp_path, registry):
    sent = cli(tmp_path, "codex-subscription", CODEX, "codex_model_list.json")
    registry.add("Codex", "codex-subscription", "gpt-6.3-astra")
    known = asyncio.run(ProviderService(registry).load_efforts("Codex", "gpt-6.3-astra"))
    assert known.ids()[-1] == "persistent" and known.levels[-1].note == "Keep working on long-running tasks"
    choose("Codex", "gpt-6.3-astra", "ultra")
    tool = {"type": "function", "function": {"name": "write", "parameters": {"type": "object"}}}

    async def turn():
        provider = registry.get("Codex")
        try:
            return [event async for event in provider.stream_completion([{"role": "user", "content": "x"}], [tool])]
        finally:
            await provider.close()

    asyncio.run(turn())
    assert json.loads(sent.read_text())["effort"] == "ultra"
    ModelProfileStore().clear_field("Codex", "gpt-6.3-astra", "reasoning_effort")
    asyncio.run(turn())
    assert "effort" not in json.loads(sent.read_text())


def test_claude_cli_publishes_them_in_its_greeting_and_gets_the_flag(tmp_path, registry):
    sent = cli(tmp_path, "claude-subscription", CLAUDE, "claude_initialize.json")
    registry.add("Claude", "claude-subscription", "opus")
    service = ProviderService(registry)
    assert asyncio.run(service.load_efforts("Claude", "opus")).ids() == ("low", "medium", "high", "xhigh", "max")
    resolved = next(row["resolvedModel"] for row in recorded("claude_initialize.json")["response"]["response"]["models"] if row["value"] == "opus")
    assert efforts.lookup("Claude", resolved).state == "levels"  # the alias and what it points to
    choose("Claude", "opus", "xhigh")
    asyncio.run(drain(registry.get("Claude")))
    argv = json.loads(sent.read_text().splitlines()[-1])
    assert argv[argv.index("--effort") + 1] == "xhigh"
    ModelProfileStore().clear_field("Claude", "opus", "reasoning_effort")
    asyncio.run(drain(registry.get("Claude")))
    assert "--effort" not in json.loads(sent.read_text().splitlines()[-1])
