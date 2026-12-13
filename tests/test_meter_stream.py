"""One local SSE exchange per test, with no provider credentials."""
import asyncio
import json

import pytest

from isycode.streaming import StreamError, async_stream_complete


def exchange(monkeypatch, events, status=200):
    monkeypatch.setattr("urllib.request.getproxies", dict)

    async def scenario():
        async def reply(reader, writer):
            headers = await reader.readuntil(b"\r\n\r\n")
            size = next(int(row.split(b":")[1]) for row in headers.lower().splitlines()
                        if row.startswith(b"content-length:"))
            await reader.readexactly(size)
            body = ("".join(f"data: {json.dumps(event)}\n\n" for event in events)
                    + "data: [DONE]\n\n" if status == 200 else json.dumps(events)).encode()
            writer.write(f"HTTP/1.1 {status} Test\r\nContent-Length: {len(body)}\r\n\r\n".encode() + body)
            await writer.drain()
            writer.close()
            await writer.wait_closed()

        async with await asyncio.start_server(reply, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            return await async_stream_complete(f"http://127.0.0.1:{port}/v1", "", "test", [],
                                               include_usage=True, timeout_s=3)
    return asyncio.run(scenario())


@pytest.mark.parametrize("vendor", [False, True])
def test_usage_on_content_is_cumulative_and_survives_empty_trailer(monkeypatch, vendor):
    counts = {"prompt_tokens": 23, "completion_tokens": 7}
    event = {"choices": [{"delta": {"content": "last"}, "finish_reason": "stop"}]}
    if vendor:
        event["x_groq"] = {"usage": counts}
    else:
        event["usage"] = counts
    result = exchange(monkeypatch, [
        {"usage": {"prompt_tokens": 23, "completion_tokens": 2}},
        event, {"choices": [], "usage": {}}, {"usage": None},
    ])
    assert result["text"] == "last"
    assert result["usage"] == counts


def test_partial_usage_frames_merge_without_adding_cumulative_counts(monkeypatch):
    result = exchange(monkeypatch, [
        {"usage": {"prompt_tokens": 13}},
        {"choices": [{"delta": {"content": "go"}}], "usage": {"completion_tokens": 4}},
        {"usage": {"completion_tokens": 6}},
    ])
    assert result["usage"] == {"prompt_tokens": 13, "completion_tokens": 6}


@pytest.mark.parametrize("status,reason,unsupported", [
    (400, "Unknown parameter: stream_options", True),
    (422, "include_usage is not supported", True),
    (400, "invalid messages", False),
    (403, "Unknown parameter: stream_options", False),
    (429, "Unknown parameter: stream_options", False),
])
def test_explicit_stream_option_rejection_only(monkeypatch, status, reason, unsupported):
    with pytest.raises(StreamError) as caught:
        exchange(monkeypatch, {"error": {"message": reason}}, status)
    assert getattr(caught.value, "usage_unsupported", False) is unsupported
    assert reason not in str(caught.value)


def test_rejected_usage_option_reenters_owner_once_and_stays_off(tmp_path, monkeypatch):
    from test_daily_tui import configure

    from isycode.action_runtime import ProviderNetworkOwner
    from isycode.tui import TUIApp

    configure(tmp_path, monkeypatch)
    owner_calls, sends = [], []
    original = ProviderNetworkOwner.execute

    async def record(self, provider, material, send):
        owner_calls.append(material.get("include_usage"))
        return await original(self, provider, material, send)

    async def stream(*args, **kwargs):
        sends.append(kwargs["include_usage"])
        if kwargs["include_usage"]:
            error = StreamError("unsupported option", status=400)
            error.usage_unsupported = True
            raise error
        return {"text": "done", "tool_calls": [], "usage": {}}

    monkeypatch.setattr(ProviderNetworkOwner, "execute", record)
    monkeypatch.setattr("isycode.chat_transport.async_stream_complete", stream)

    async def run():
        app = TUIApp()
        async with app.run_test():
            await app.wait_for_ready()
            await app._run_chat("test")
            await app._run_chat("next")
            assert sends == [True, False, False]
            assert owner_calls == sends
    asyncio.run(run())
