"""OpenAI-compatible tool messages must not carry `name` (strict gateways 400)."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.agent.providers.base import BaseProvider, CompletionResponse, ToolCall
from core.agent.providers.google import GoogleProvider
from core.agent.providers.ollama import OllamaProvider


class _Broker:
    def __init__(self):
        self.key = "fixture"

    def get(self, _name):
        return self.key

    def inject_into_headers(self, _name, headers):
        return headers


def _response():
    return CompletionResponse(
        "done",
        [ToolCall(id="call_1", name="read", arguments={"path": "a.py"})],
        "tool_calls",
        None,
    )


def _results():
    return [{"tool_call_id": "call_1", "name": "read", "content": "print(1)"}]


def test_openai_wire_tool_messages_have_no_name_field():
    messages = BaseProvider.build_tool_messages(None, _response(), _results())
    assistant, tool = messages
    assert assistant["role"] == "assistant" and assistant["tool_calls"]
    assert tool == {"role": "tool", "tool_call_id": "call_1", "content": "print(1)"}
    assert "name" not in tool


def test_run_loop_no_longer_injects_tool_name():
    source = (Path(__file__).resolve().parents[1] / "core" / "agent" / "run.py").read_text(
        encoding="utf-8")
    assert 'msg["name"] = call_name' not in source


def test_provider_specific_wires_keep_their_own_tool_pairing():
    from core.agent.providers.base import ProviderConfig
    from unittest.mock import patch

    with patch("httpx.AsyncClient"):
        config = ProviderConfig(name="g", provider_type="google", model="m",
                                endpoint="https://example.invalid", timeout=30.0,
                                max_tokens=100, temperature=0.7, auth="api_key")
        google = GoogleProvider(config, _Broker())
        google_msgs = google.build_tool_messages(_response(), _results())
        assert google_msgs[1]["name"] == "read"

        config_o = ProviderConfig(name="o", provider_type="ollama", model="m",
                                  endpoint="http://127.0.0.1:11434", timeout=30.0,
                                  max_tokens=100, temperature=0.7, auth="none")
        ollama = OllamaProvider(config_o, _Broker())
        assert ollama.build_tool_messages(_response(), _results())[1]["tool_name"] == "read"
