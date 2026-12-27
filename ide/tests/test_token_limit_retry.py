"""PROVIDER_TOKEN_LIMIT: el parcial se conserva y el loop reintenta."""
import asyncio
import json

import httpx

from core.agent.providers.base import ProviderConfig
from core.agent.providers.openai import OpenAIProvider
from core.mincmd import RESULT_LIMIT, compact_payload


class Credentials:
    def get(self, name):
        return "fixture-key"
    def clear(self):
        pass
    def inject_into_headers(self, name, headers):
        headers["Authorization"] = "Bearer fixture"
        return headers


def test_length_finish_preserves_partial_without_executing_tools():
    async def run():
        provider = OpenAIProvider(
            ProviderConfig("Adaption", "openai-compatible", "qwen4-35b-a3b", "https://fixture/v1"),
            Credentials())
        await provider.client.aclose()
        frames = [
            {"choices": [{"delta": {"reasoning_content": "pensando…"}, "finish_reason": None}]},
            {"choices": [{"delta": {"content": "parcial util"}, "finish_reason": "length"}],
             "usage": {"completion_tokens": 16384}},
        ]
        body = "\n".join("data: " + json.dumps(f) for f in frames) + "\ndata: [DONE]"
        provider.client = httpx.AsyncClient(
            transport=httpx.MockTransport(lambda request: httpx.Response(200, text=body)))
        try:
            events = [e async for e in provider.stream_completion(
                [{"role": "user", "content": "hola"}])]
            response = events[-1].response
            assert response.finish_reason == "length"
            assert response.content == "parcial util"
            assert not response.tool_calls
        finally:
            await provider.close()
    asyncio.run(run())


def test_result_limit_raised_but_still_capped():
    assert RESULT_LIMIT == 12000
    out = compact_payload({"stdout": "x" * 30000, "stderr": ""})
    assert len(out["stdout"]) < 13000
    assert "omit" in out["stdout"].lower() or "trunc" in out["stdout"].lower()
