"""Regression: poisoned saved wire (tool name) must not reach Adaption."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx

from core.agent.diagnostics import agent_failure
from core.agent.providers.base import sanitize_openai_messages
from core.agent.providers.registry import validate_config
from core.conversations import ConversationStore


def test_sanitize_strips_tool_name_and_unknown_fields():
    msgs = [
        {"role": "user", "content": "hola", "name": "danny"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "1"}], "reasoning": "x"},
        {"role": "tool", "tool_call_id": "1", "name": "read", "tool_name": "read", "content": "ok"},
    ]
    clean = sanitize_openai_messages(msgs)
    assert clean[0] == {"role": "user", "content": "hola"}
    assert clean[1] == {"role": "assistant", "content": "", "tool_calls": [{"id": "1"}]}
    assert clean[2] == {"role": "tool", "tool_call_id": "1", "content": "ok"}


def test_clean_wire_dedupes_consecutive_user():
    hist = [{"role": "user", "content": "continua"}] * 3 + [{"role": "assistant", "content": "va"}]
    assert ConversationStore._clean_wire(hist) == hist[2:]


def test_legacy_max_tokens_bumped():
    cfg = validate_config("Adaption", {"provider": "openai-compatible", "model": "qwen4-35b-a3b",
        "endpoint": "https://api.prod.adaptionlabs.ai/api/v1", "max_tokens": 4096})
    assert cfg["max_tokens"] == 16384


def test_http_error_names_rejected_field():
    request = httpx.Request("POST", "https://example.invalid/v1/chat/completions")
    response = httpx.Response(400, request=request, json={"error": {"param": "messages.6.name", "code": "invalid_request"}})
    failure = agent_failure(httpx.HTTPStatusError("400", request=request, response=response))
    assert failure["code"] == "PROVIDER_HTTP_400"
    assert "messages.6.name" in failure["message"]
