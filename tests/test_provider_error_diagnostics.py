import asyncio
import json
import pytest
import time
from isycode.provider_errors import classify_provider_error, error_signals, rate_limit_as_400
from isycode.streaming import StreamError, async_stream_complete

@pytest.mark.parametrize("status, code, expected", [(401, None, "APIKEY"), (402, None, "QUOTA"), (429, "insufficient_quota", "QUOTA"), (429, "rate_limit_exceeded", "RATE_LIMIT"), (404, "model_not_found", "MODEL"), (503, None, "PROVIDER")])
def test_exact_classification_without_secret_body(status, code, expected):
    exc = StreamError("fictional-secret", status, provider_code=code)
    detail = classify_provider_error(exc)
    assert detail["error_kind"] == expected
    assert "fictional-secret" not in json.dumps(detail)


ADAPTION = "api.prod.adaptionlabs.ai"
LIMIT_400 = json.dumps({"error": {"type": "invalid_request_error",
                                  "message": "Rate limit exceeded for this user. Retry after 42 seconds."}})


@pytest.mark.parametrize("host, status, body, expected", [
    (ADAPTION, 400, LIMIT_400, (True, 42.0)),
    (ADAPTION, 400, '{"message": "Too many requests"}', (True, None)),
    (ADAPTION, 400, '{"error": {"message": "max_tokens is too large"}}', (False, None)),
    (ADAPTION, 401, LIMIT_400, (False, None)),
    (ADAPTION, 400, b"", (False, None)),
    ("api.openai.com", 400, LIMIT_400, (False, None)),
    ("adaptionlabs.ai.example.com", 400, LIMIT_400, (False, None)),
])
def test_only_adaption_may_send_its_rate_limit_as_http_400(host, status, body, expected):
    assert rate_limit_as_400(host, status, body) == expected


@pytest.mark.parametrize("host_is_adaption", [True, False])
@pytest.mark.parametrize("sync", [True, False])
def test_adaption_400_rate_limit_waits_and_any_other_400_stops(monkeypatch, host_is_adaption, sync):
    import http.server
    import threading
    from isycode import provider_errors
    from isycode.continuity_recovery import plan_recovery
    from isycode.streaming import stream_complete

    class Limited(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            body = LIMIT_400.encode()
            self.send_response(400)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    if host_is_adaption:
        monkeypatch.setattr(provider_errors, "_RATE_LIMIT_AS_400_HOSTS", frozenset({"127.0.0.1"}))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Limited)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{server.server_port}/v1"
        with pytest.raises(StreamError) as caught:
            if sync:
                stream_complete(url, "", "fixture", [], timeout_s=5)
            else:
                asyncio.run(async_stream_complete(url, "", "fixture", [], timeout_s=5))
    finally:
        server.shutdown()
        server.server_close()
    decision = plan_recovery(caught.value, 1)
    assert caught.value.status == 400
    assert (decision.retry, decision.kind) == ((True, "RATE_LIMIT") if host_is_adaption else (False, "REQUEST"))
    if host_is_adaption:
        assert decision.delay_s == 42


def test_quota_code_and_retry_after_survive_actual_http_error():
    async def scenario():
        async def serve(reader, writer):
            headers = await reader.readuntil(b"\r\n\r\n")
            length = next(int(line.split(b":", 1)[1]) for line in headers.split(b"\r\n") if line.lower().startswith(b"content-length:"))
            await reader.readexactly(length)
            body = json.dumps({"error": {"code": "insufficient_quota", "message": "Bearer secret-do-not-echo"}}).encode()
            writer.write(b"HTTP/1.1 429 Too Many Requests\r\nRetry-After: 7\r\nContent-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body)
            await writer.drain()
            writer.close()
            await writer.wait_closed()
        server = await asyncio.start_server(serve, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        async with server:
            with pytest.raises(StreamError) as caught:
                await async_stream_complete(f"http://127.0.0.1:{port}/v1", "", "fixture", [], timeout_s=2)
        detail = classify_provider_error(caught.value)
        assert detail["error_kind"] == "QUOTA" and detail["retry_after_s"] == 7
        assert "secret-do-not-echo" not in str(caught.value)
    asyncio.run(scenario())


def test_subagent_failure_reopens_selector_before_any_new_request(tmp_path, monkeypatch):
    from test_daily_tui import configure
    from isycode.tui import TUIApp, plain_text
    from isycode.providers import save_provider_selection
    from isycode.subagent_screen import SubagentModelScreen
    root = configure(tmp_path, monkeypatch)
    from isycode.workspace_authority import WorkspaceAuthority
    WorkspaceAuthority(root).set_grant("provider.request", enabled=True, network_hosts=["integrate.api.nvidia.com"])
    monkeypatch.setenv("NVIDIA_NIM_API_KEY", "fixture-not-real")
    save_provider_selection("nvidia", "child-model")
    calls = []
    async def complete(*args, **kwargs):
        calls.append(True)
        if len(calls) == 1:
            raise StreamError("safe failure", 429, provider_code="insufficient_quota")
        return {"text": "Recovered child", "tool_calls": []}
    monkeypatch.setattr("isycode.tui.provider_complete", complete)
    async def wait_screen(app, pilot, error):
        # A failed child reopens the selector after the provider owner denies or
        # receipts the request; both are journaled and run off the loop, so the
        # round trip is not bounded by a frame count on a loaded runner.
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            await pilot.pause(.05)
            if isinstance(app.screen, SubagentModelScreen) and bool(app.screen.error) == error:
                await app.screen.ready.wait()
                await pilot.pause(.1)
                return
        pytest.fail(f"selector did not reopen: calls={len(calls)}, screen={type(app.screen).__name__}, running={app._subagent_running}, title={app._child_title}")
    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(100, 40)) as pilot:
            await pilot.pause()
            task = asyncio.create_task(app._run_subagent("inspect"))
            await wait_screen(app, pilot, False)
            await pilot.click("#child-launch")
            await wait_screen(app, pilot, True)
            assert app.screen.error["error_kind"] == "QUOTA"
            assert len(calls) == 1 and not task.done()
            assert "billing restriction" in plain_text(app.screen.query_one("#child-error"))
            await pilot.click("#child-launch")
            result = await asyncio.wait_for(task, 5)
            assert result["status"] == "completed" and len(calls) == 2
    asyncio.run(scenario())


@pytest.mark.parametrize("body, expected", [
    (b"data: " + b"x" * (2 * 1024 * 1024), "exceeds 1 MiB"),
    (b'data: {"error": {"code": "invalid_api_key", "message": "Bearer secret-do-not-echo"}}\n\n', "streaming API error"),
])
def test_sync_stream_has_the_async_bounds_and_error_events(body, expected):
    """Hermes audit 2026-10-08, finding 8: the sync SSE path lacked the async hardening."""
    import http.server
    import threading
    from isycode.streaming import stream_complete

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with pytest.raises(StreamError, match=expected) as caught:
            stream_complete(f"http://127.0.0.1:{server.server_port}/v1", "", "fixture", [], timeout_s=5)
        assert "secret-do-not-echo" not in str(caught.value)
    finally:
        server.shutdown()


def test_sync_stream_reports_the_status_when_the_error_page_never_arrives(monkeypatch):
    """A provider that hangs up mid-error-page still answered with a status."""
    import urllib.error

    from isycode import streaming

    class HungUp(urllib.error.HTTPError):
        def __init__(self):
            super().__init__("http://provider.invalid/v1", 503, "Service Unavailable", {}, None)

        def read(self, *_args):
            raise ConnectionResetError(54, "Connection reset by peer")

    class Opener:
        def open(self, request, timeout=None):
            raise HungUp()

    monkeypatch.setattr(streaming, "review_destination", lambda base_url: object())
    monkeypatch.setattr(streaming, "open_reviewed", lambda reviewed, handler: Opener())
    with pytest.raises(StreamError) as caught:
        streaming.stream_complete("http://provider.invalid/v1", "token", "fixture", [])
    assert caught.value.status == 503
