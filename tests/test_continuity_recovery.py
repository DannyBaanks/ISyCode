"""ADR 0008: a failed chat step is re-sent automatically, stepped backoff, bounded budget, no repeated effects."""
import asyncio

import pytest

from isycode import continuity_recovery
from isycode.continuity_recovery import POLICIES, plan_recovery
from isycode.providers import ProviderError
from isycode.streaming import StreamError
from isycode.tui import TUIApp
from isycode.user_defaults import UserDefaultsStore
from test_daily_tui import configure


# ── Policy ─────────────────────────────────────────────────────────────
@pytest.mark.parametrize("error, kind", [
    (StreamError("provider closed a truncated chunked stream"), "STREAM"),
    (StreamError("provider connection failed"), "NETWORK"),
    (StreamError("provider request timed out"), "TIMEOUT"),
    (StreamError("provider returned HTTP 503", status=503), "PROVIDER"),
    (StreamError("provider returned HTTP 429", status=429, provider_code="rate_limit_exceeded"), "RATE_LIMIT"),
])
def test_delay_is_stepped_and_the_budget_is_bounded_at_ten_minutes(error, kind):
    policy = POLICIES[kind]
    expected_schedule = policy.schedule()
    assert expected_schedule[:4] == [3.0, 4.0, 4.0, 10.0]
    assert sum(expected_schedule) <= 600.0
    assert sum(expected_schedule) + expected_schedule[-1] > 600.0
    delays = [plan_recovery(error, n).delay_s for n in range(1, policy.max_attempts + 1)]
    assert delays == expected_schedule
    assert all(plan_recovery(error, n).retry for n in range(1, policy.max_attempts + 1))
    exhausted = plan_recovery(error, policy.max_attempts + 1)
    assert not exhausted.retry and exhausted.reason == "recovery budget exhausted"


def test_retry_after_is_honored_within_budget_and_stops_when_too_long():
    error = ProviderError("x", status=429)
    error.retry_after = 11
    decision = plan_recovery(error, 1, elapsed_s=0.0)
    assert decision.retry and decision.delay_s == 11.0
    assert "11s" in TUIApp._provider_failure(error, "Chat")

    error.retry_after = 450
    decision = plan_recovery(error, 2, elapsed_s=150)
    assert decision.retry and decision.delay_s == 450

    too_long = ProviderError("x", status=429)
    too_long.retry_after = 601
    stopped = plan_recovery(too_long, 1, elapsed_s=0.0)
    assert not stopped.retry and "601s" in stopped.reason

    exceeds_remaining = ProviderError("x", status=429)
    exceeds_remaining.retry_after = 30
    stopped_late = plan_recovery(exceeds_remaining, 2, elapsed_s=580.0)
    assert not stopped_late.retry


@pytest.mark.parametrize("error", [
    ProviderError("unknown", transport=True), StreamError("provider returned invalid tool call deltas"),
    ProviderError("x", status=401), ProviderError("x", status=402), ProviderError("x", status=403),
    ProviderError("x", status=400), ProviderError("x", status=404),
    StreamError("quota", status=429, provider_code="insufficient_quota"),
    StreamError("provider URL must be an HTTP(S) URL with a host"),
    StreamError("provider tool arguments exceed 64 KiB"),
    StreamError("provider reported a streaming API error"),          # unknown in-stream error
    PermissionError("authority"),
])
def test_terminal_failures_are_never_retried(error):
    assert not plan_recovery(error, 1).retry


def test_local_denial_and_bad_tls_cert_are_not_connection_failures():
    import ssl
    error = StreamError("provider connection failed")
    error.__cause__ = PermissionError("denied")
    assert not plan_recovery(error, 1).retry

    cert_err = StreamError("provider TLS certificate verification failed")
    cert_err.__cause__ = ssl.SSLCertVerificationError("bad cert")
    assert not plan_recovery(cert_err, 1).retry

    eof_err = StreamError("provider connection failed")
    eof_err.__cause__ = ssl.SSLEOFError("EOF occurred in violation of protocol")
    assert plan_recovery(eof_err, 1).retry


# ── The chat turn ─────────────────────────────────────────────────────
@pytest.fixture
def chat(tmp_path, monkeypatch):
    root = configure(tmp_path, monkeypatch)
    UserDefaultsStore().update(new_workspace="recurring")
    waits = []

    async def no_wait(delay):
        waits.append(delay)

    monkeypatch.setattr(continuity_recovery, "wait_fixed", no_wait)
    return root, waits


def run_app(scenario):
    async def main():
        app = TUIApp()
        async with app.run_test() as pilot:
            await app.wait_for_ready()
            await scenario(app, pilot)
    asyncio.run(main())


def transcript_text(app):
    from isycode.tui import plain_text
    from isycode.tui_widgets import ChatArea
    parts = []
    for widget in app.query_one(ChatArea).walk_children():
        try:
            parts.append(plain_text(widget))
        except Exception:
            pass
    return "\n".join(parts)


def test_interrupted_stream_recovers_without_manual_retry_and_drops_the_partial(chat, monkeypatch, capsys):
    root, waits = chat
    calls = []

    async def complete(provider, messages, **kwargs):
        calls.append(list(messages))
        if len(calls) == 1:
            kwargs["on_chunk"]("content", "HALF-WRITTEN-PARTIAL")
            raise StreamError("provider closed a truncated chunked stream")
        return {"text": "Complete answer.", "tool_calls": [], "usage": {"prompt_tokens": 5, "completion_tokens": 2}}

    monkeypatch.setattr("isycode.tui.provider_complete", complete)

    async def scenario(app, pilot):
        await app._run_chat("Explain the parser")
        await pilot.pause()
        assert len(calls) == 2 and waits == [POLICIES["STREAM"].delay_s]
        assert calls[0] == calls[1]                       # the same step, nothing added
        assert app._history[-1] == {"role": "assistant", "content": "Complete answer."}
        shown = transcript_text(app)
        assert "HALF-WRITTEN-PARTIAL" not in shown        # never committed or kept on screen
        assert "Response recovered after 1 automatic retry" in shown
        assert "Prompt kept" not in shown                 # no manual action needed
        stored = app._chat_session_owner.resume(app._active_chat_session_id)[1]
        assert [m["content"] for m in stored.messages] == ["Explain the parser", "Complete answer."]

    with capsys.disabled():
        run_app(scenario)


def test_completed_tool_effects_are_not_dispatched_again(chat, monkeypatch, capsys):
    root, waits = chat
    (root / "notes.txt").write_text("tool-result-marker\n")
    calls = []

    async def complete(provider, messages, **kwargs):
        calls.append(True)
        if len(calls) == 1:
            return {"text": "", "tool_calls": [{"id": "r1", "function": {
                "name": "workspace_read", "arguments": '{"path":"notes.txt"}'}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 2}}
        if len(calls) == 2:
            raise StreamError("provider connection failed")
        assert any(m.get("role") == "tool" and "tool-result-marker" in str(m.get("content"))
                   for m in messages)             # the earlier result is reused, not re-run
        return {"text": "Done.", "tool_calls": [], "usage": {"prompt_tokens": 5, "completion_tokens": 2}}

    monkeypatch.setattr("isycode.tui.provider_complete", complete)

    async def scenario(app, pilot):
        dispatched = []
        original = app._dispatch_chat_tool

        async def counting(call, *args, **kwargs):
            dispatched.append(call["id"])
            return await original(call, *args, **kwargs)

        app._dispatch_chat_tool = counting
        await app._run_chat("Read notes.txt")
        assert dispatched == ["r1"] and len(calls) == 3
        assert waits == [POLICIES["NETWORK"].delay_s]
        assert app._history[-1]["content"] == "Done."

    with capsys.disabled():
        run_app(scenario)


def test_terminal_failure_is_not_retried_and_keeps_the_prompt(chat, monkeypatch, capsys):
    root, waits = chat
    calls = []

    async def complete(provider, messages, **kwargs):
        calls.append(True)
        raise ProviderError("bad key", status=401)

    monkeypatch.setattr("isycode.tui.provider_complete", complete)

    async def scenario(app, pilot):
        from isycode.tui_composer import PromptArea
        await app._run_chat("Hello")
        assert len(calls) == 1 and waits == []
        assert app.query_one(PromptArea).text == "Hello"

    with capsys.disabled():
        run_app(scenario)


@pytest.mark.parametrize("dns", [False, True, "private"])
def test_provider_failure_clears_previous_speed_without_replaying(chat, monkeypatch, dns):
    from isycode import egress
    from isycode.codex_connector import CodexTurnError
    from isycode.tui_composer import PromptArea
    from isycode.localization import configure_locale
    _, waits = chat
    calls = []

    async def complete(*args, **kwargs):
        calls.append(True)
        raise CodexTurnError({"codexErrorInfo": "usageLimitExceeded"})

    def denied(*args):
        if dns == "private":
            raise egress.EgressDenied("provider host resolved to an unexpected private address")
        raise egress.EgressDenied("provider host did not resolve")

    async def scenario(app, pilot):
        configure_locale("es")
        try:
            app._throughput.note({"completion_tokens": 11}, 2)
            if dns:
                monkeypatch.setattr(egress, "review_destination", denied)
            await app._run_chat("Hola")
            await pilot.pause()
            assert len(calls) == (0 if dns else 1)
            if dns is True:
                assert waits == POLICIES["NETWORK"].schedule()
            else:
                assert not waits
            assert app._throughput.last_rate is None and not app._throughput.measuring
            assert "5.5 t/s" not in app._usage_status_text()
            assert ("El DNS" if dns else "Agotaste la cuota de Codex") in transcript_text(app)
            assert app.query_one(PromptArea).text == "Hola"
            if dns == "private":
                assert "dirección no pública" in transcript_text(app)
                await pilot.press("H", "o", "l", "a")
                assert app.query_one(PromptArea).text == "Hola"
        finally:
            configure_locale("en")

    monkeypatch.setattr("isycode.tui.provider_complete", complete)
    run_app(scenario)


def test_directory_reload_survives_a_screen_without_the_rail(chat, capsys):
    import threading
    from textual.screen import ModalScreen
    from textual.widgets import Static

    class Cover(ModalScreen[None]):
        def compose(self):
            yield Static("cover")

    async def scenario(app, pilot):
        await asyncio.wait_for(app.wait_for_ready(), 10)
        assert app._workspace is not None
        started = threading.Event()
        release = threading.Event()
        original_owner = app._workspace_read_owner

        def owner():
            current = original_owner()
            execute = current.execute

            def blocked(action, payload):
                if action == "workspace.files.list":
                    started.set()
                    if not release.wait(5):
                        raise TimeoutError("directory list was not released")
                return execute(action, payload)

            current.execute = blocked
            return current

        app._workspace_read_owner = owner
        load = asyncio.create_task(app._load_directory(str(app._workspace_root)))
        assert await asyncio.to_thread(started.wait, 5)
        app.push_screen(Cover())
        await pilot.pause()
        release.set()
        await asyncio.wait_for(load, 5)
        app.pop_screen()

    with capsys.disabled():
        run_app(scenario)


def test_escape_while_waiting_cancels_recovery(chat, monkeypatch, capsys):
    root, _ = chat
    calls = []
    waiting = asyncio.Event()

    async def complete(provider, messages, **kwargs):
        calls.append(True)
        raise StreamError("provider connection failed")

    async def long_wait(delay):
        waiting.set()
        await asyncio.sleep(60)

    monkeypatch.setattr("isycode.tui.provider_complete", complete)
    monkeypatch.setattr(continuity_recovery, "wait_fixed", long_wait)

    async def scenario(app, pilot):
        turn = asyncio.create_task(app._run_chat("Hello"))
        await asyncio.wait_for(waiting.wait(), 10)
        app.action_escape_to_chat()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(turn, 10)
        await pilot.pause()
        assert len(calls) == 1                    # no attempt after the user stopped it

    with capsys.disabled():
        run_app(scenario)


def test_steering_queued_during_recovery_is_applied_at_the_retried_step(chat, monkeypatch, capsys):
    root, _ = chat
    calls = []

    async def complete(provider, messages, **kwargs):
        calls.append([m.get("content") for m in messages if m.get("role") == "user"])
        if len(calls) == 1:
            raise StreamError("provider connection failed")
        return {"text": "ok", "tool_calls": [], "usage": {"prompt_tokens": 1, "completion_tokens": 1}}

    monkeypatch.setattr("isycode.tui.provider_complete", complete)

    async def scenario(app, pilot):
        async def steer_then_continue(delay):
            app._pending_steering.append("also check the tests")

        monkeypatch.setattr(continuity_recovery, "wait_fixed", steer_then_continue)
        await app._run_chat("Fix the parser")
        assert len(calls) == 2
        assert "also check the tests" in calls[1][-1] and "also check the tests" not in str(calls[0])
        assert app._pending_steering == []

    with capsys.disabled():
        run_app(scenario)


def test_each_turn_starts_with_a_fresh_budget(chat, monkeypatch, capsys):
    root, waits = chat
    calls = []
    budget = POLICIES["NETWORK"].max_attempts

    async def complete(provider, messages, **kwargs):
        calls.append(True)
        if len(calls) <= 1 + budget + 1:          # turn 1 exhausts; turn 2 fails once
            raise StreamError("provider connection failed")
        return {"text": "ok", "tool_calls": [], "usage": {"prompt_tokens": 1, "completion_tokens": 1}}

    monkeypatch.setattr("isycode.tui.provider_complete", complete)

    async def scenario(app, pilot):
        await app._run_chat("first")
        assert len(calls) == 1 + budget
        assert f"Recovery stopped after {budget} automatic attempts" in transcript_text(app)
        await app._run_chat("second")
        assert app._history[-1]["content"] == "ok"
        assert len(calls) == 1 + budget + 2

    with capsys.disabled():
        run_app(scenario)


def test_retries_do_not_leave_orphaned_message_clocks(chat, monkeypatch, capsys):
    root, waits = chat
    attempts = 0

    async def complete(provider, messages, **kwargs):
        nonlocal attempts
        attempts += 1
        if attempts <= 2:
            kwargs["on_chunk"]("content", f"partial attempt {attempts}")
            raise StreamError("provider connection failed")
        kwargs["on_chunk"]("content", "final answer")
        return {"text": "final answer", "tool_calls": [], "usage": {"prompt_tokens": 1, "completion_tokens": 1}}

    monkeypatch.setattr("isycode.tui.provider_complete", complete)

    async def scenario(app, pilot):
        from isycode.tui_widgets import ChatArea
        await app._run_chat("hello")
        clocks = list(app.query_one(ChatArea).query(".message-clock"))
        assert len(clocks) == 1

    with capsys.disabled():
        run_app(scenario)


def test_transient_dns_and_rate_limit_recover_with_stepped_backoff(chat, monkeypatch, capsys):
    from isycode import egress
    _, waits = chat
    dns_calls = 0
    api_calls = 0

    def flaky_dns(url):
        nonlocal dns_calls
        dns_calls += 1
        if dns_calls <= 2:
            raise egress.EgressDenied("provider host did not resolve")
        return egress.ReviewedDestination("integrate.api.nvidia.com", 443, ("93.184.216.34",), "https")

    async def flaky_complete(provider, messages, **kwargs):
        nonlocal api_calls
        api_calls += 1
        if api_calls <= 2:
            raise StreamError("provider returned HTTP 429", status=429, provider_code="rate_limit_exceeded")
        return {"text": "Recovered cleanly.", "tool_calls": [], "usage": {"prompt_tokens": 5, "completion_tokens": 2}}

    monkeypatch.setattr(egress, "review_destination", flaky_dns)
    monkeypatch.setattr("isycode.tui.provider_complete", flaky_complete)

    async def scenario(app, pilot):
        await app._run_chat("Keep going")
        await pilot.pause()
        assert dns_calls == 5 and api_calls == 3
        assert waits == [3.0, 4.0, 4.0, 10.0]
        assert app._history[-1] == {"role": "assistant", "content": "Recovered cleanly."}

    with capsys.disabled():
        run_app(scenario)


def test_multistep_http_error_shows_real_http_status_not_transport_error(chat, monkeypatch, capsys):
    root, waits = chat
    (root / "notes.txt").write_text("ok\n")
    calls = []

    async def complete(provider, messages, **kwargs):
        calls.append(True)
        if len(calls) == 1:
            kwargs["on_chunk"]("content", "Checking notes.")
            return {"text": "Checking notes.", "tool_calls": [{"id": "r1", "function": {
                "name": "workspace_read", "arguments": '{"path":"notes.txt"}'}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 2}}
        raise StreamError("provider returned HTTP 400", status=400)

    monkeypatch.setattr("isycode.tui.provider_complete", complete)

    async def scenario(app, pilot):
        await app._run_chat("Read notes")
        await pilot.pause()
        shown = transcript_text(app)
        assert not waits
        assert "HTTP 400" in shown
        assert "transport error before the first answer" not in shown

    with capsys.disabled():
        run_app(scenario)


def test_multistep_workspace_read_image_http_400_falls_back_to_text(chat, monkeypatch, capsys):
    import base64
    root, waits = chat
    png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII="
    )
    (root / "shot.png").write_bytes(png)
    calls = []

    async def complete(provider, messages, **kwargs):
        calls.append(list(messages))
        if len(calls) == 1:
            kwargs["on_chunk"]("content", "Opening image.")
            return {"text": "Opening image.", "tool_calls": [{"id": "img1", "function": {
                "name": "workspace_read_image", "arguments": '{"path":"shot.png"}'}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 2}}
        if len(calls) == 2:
            assert any(isinstance(m.get("content"), list) for m in messages)
            raise StreamError("provider returned HTTP 400", status=400)
        assert not any(isinstance(m.get("content"), list) for m in messages)
        return {"text": "Continued without image.", "tool_calls": [], "usage": {"prompt_tokens": 5, "completion_tokens": 2}}

    monkeypatch.setattr("isycode.tui.provider_complete", complete)

    async def scenario(app, pilot):
        await app._run_chat("Inspect shot.png")
        await pilot.pause()
        assert len(calls) == 3 and not waits
        assert "Continued without image." in app._history[-1]["content"]

    with capsys.disabled():
        run_app(scenario)


def test_only_pending_images_travel_across_retries_tools_and_followups(chat, monkeypatch):
    from isycode import image_attachments
    from test_image_attachments import PNG

    _, waits = chat
    monkeypatch.setattr(image_attachments, "accepts_images", lambda *_: True)
    sent = []

    async def complete(provider, messages, **kwargs):
        sent.append(list(messages))
        if len(sent) == 1:
            raise StreamError("provider returned HTTP 429", status=429)
        if len(sent) <= 6:
            return {"text": "The screenshot shows a terminal." if len(sent) == 2 else "",
                    "tool_calls": [{"id": f"list-{len(sent)}", "function": {
                        "name": "workspace_list", "arguments": '{"path":"."}'}}]}
        return {"text": "Done.", "tool_calls": []}

    monkeypatch.setattr("isycode.tui.provider_complete", complete)

    async def scenario(app, pilot):
        images = app._image_attachments
        label = images.capture("image/png", PNG)
        prompt = f"{label} Inspect the screenshot."
        await app._run_chat(prompt)
        await app._run_chat("Continue.")
        await app._run_chat(prompt)
        assert waits == [3.0]
        assert [images.validate_request(step)[0] for step in sent] == [1, 1, 0, 0, 0, 0, 0, 0, 1]
        assert any("Inspect the screenshot." in m["content"] for m in sent[6] if m["role"] == "user")
        assert any("shows a terminal" in (m.get("content") or "") for m in sent[6])
        assert sum(m.get("content") == prompt for m in app._history) == 2

    run_app(scenario)


def test_resume_reusing_tool_result_does_not_reattach_delivered_image(chat, monkeypatch):
    from isycode import image_attachments
    from test_image_attachments import PNG

    root, _ = chat
    (root / "shot.png").write_bytes(PNG)
    monkeypatch.setattr(image_attachments, "accepts_images", lambda *_: True)
    sent = []

    async def complete(provider, messages, **kwargs):
        sent.append(list(messages))
        if len(sent) in (1, 4):
            return {"text": "", "tool_calls": [{"id": "img", "function": {
                "name": "workspace_read_image", "arguments": '{"path":"shot.png"}'}}]}
        if len(sent) == 2:
            return {"text": "I saw the screenshot.", "tool_calls": [{"id": "list", "function": {
                "name": "workspace_list", "arguments": '{"path":"."}'}}]}
        if len(sent) == 3:
            raise ProviderError("request rejected", status=401)
        return {"text": "Done.", "tool_calls": []}

    monkeypatch.setattr("isycode.tui.provider_complete", complete)

    async def scenario(app, pilot):
        await app._run_chat("Review shot.png")
        resume = app._interrupted_turn
        assert resume and "img" in resume.executed_tools
        await app._run_chat(resume.prompt, resume=resume)
        assert [app._image_attachments.validate_request(step)[0] for step in sent] == [0, 1, 0, 0, 0]
        assert any("I saw the screenshot." in str(m.get("content") or "") for m in sent[-1])
        assert app._history[-1]["content"] == "Done."

    run_app(scenario)


@pytest.mark.parametrize("limit", ["requests", "bytes"])
def test_long_image_turn_continues_with_tool_results_after_budget(chat, monkeypatch, limit):
    from isycode import image_attachments
    from test_image_attachments import PNG

    root, waits = chat
    (root / "shot.png").write_bytes(PNG)
    monkeypatch.setattr(image_attachments, "accepts_images", lambda *_: True)
    allowed = image_attachments.MAX_TURN_IMAGE_REQUESTS
    if limit == "bytes":
        allowed = 1
        monkeypatch.setattr(image_attachments, "MAX_TURN_IMAGE_PAYLOAD_BYTES",
                            image_attachments.ImageAttachments._payload_size("image/png", PNG))
    sent = []

    async def complete(provider, messages, **kwargs):
        sent.append(list(messages))
        if len(sent) <= allowed:
            return {"text": "", "tool_calls": [{"id": f"read-{len(sent)}", "function": {
                "name": "workspace_read_image", "arguments": '{"path":"shot.png"}'}}]}
        return {"text": "Inspection finished.", "tool_calls": []}

    monkeypatch.setattr("isycode.tui.provider_complete", complete)

    async def scenario(app, pilot):
        label = app._image_attachments.capture("image/png", PNG)
        await app._run_chat(f"{label} Inspect the directory.")
        assert len(sent) == allowed + 1 and not waits
        assert all(app._image_attachments.validate_request(step)[0] == 1 for step in sent[:-1])
        final = sent[-1]
        assert any("turn image limit" in m["content"] for m in final if m["role"] == "user")
        assert app._image_attachments.validate_request(final) == (0, 0)
        assert any("Inspect the directory." in m["content"] for m in final if m["role"] == "user")
        assert [m["tool_call_id"] for m in final if m["role"] == "tool"] == [
            f"read-{i}" for i in range(1, allowed + 1)]
        assert app._history[-1]["content"] == "Inspection finished."

    run_app(scenario)


def test_async_stream_midstream_eof_and_chunked_eof_are_retryable(monkeypatch):
    from isycode.streaming import async_stream_complete
    monkeypatch.setattr("urllib.request.getproxies", dict)

    async def scenario(raw_response: bytes):
        async def handler(reader, writer):
            try:
                headers = await reader.readuntil(b"\r\n\r\n")
                length = next(int(line.split(b":", 1)[1]) for line in headers.split(b"\r\n")
                              if line.lower().startswith(b"content-length:"))
                await reader.readexactly(length)
                if raw_response:
                    writer.write(raw_response)
                    await writer.drain()
            finally:
                writer.close()
                await writer.wait_closed()

        server = await asyncio.start_server(handler, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        async with server:
            with pytest.raises(StreamError) as caught:
                await async_stream_complete(f"http://127.0.0.1:{port}/v1", "", "fixture", [], timeout_s=2)
            return caught.value

    empty_eof = asyncio.run(scenario(b""))
    assert plan_recovery(empty_eof, 1).retry

    chunked_eof = asyncio.run(scenario(
        b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n5\r\ndata:\r\n"
    ))
    assert plan_recovery(chunked_eof, 1).retry

    chunks = (b'{"error":', b'{"code":"insufficient_quota"}}')
    quota = asyncio.run(scenario(
        b"HTTP/1.1 429 Too Many Requests\r\nTransfer-Encoding: chunked\r\n\r\n"
        + b"".join(b"%x\r\n%s\r\n" % (len(part), part) for part in chunks)
        + b"0\r\n\r\n"
    ))
    assert quota.provider_code == "insufficient_quota"
    assert not plan_recovery(quota, 1).retry


@pytest.mark.parametrize("status", [400, 401, 402, 403, 404])
def test_terminal_http_status_cannot_become_retryable_from_body(status):
    error = StreamError("rejected", status=status, provider_code="rate_limit_exceeded")
    assert not plan_recovery(error, 1).retry


def test_server_wait_longer_than_an_hour_is_not_discarded():
    from isycode.provider_errors import error_signals
    _, retry = error_signals(b"", {"retry-after": "7200"})
    error = StreamError("busy", status=429, retry_after=retry)
    assert not plan_recovery(error, 1).retry

def test_retry_after_http_date_respects_remaining_budget(monkeypatch):
    from email.utils import formatdate

    from isycode.provider_errors import error_signals

    now = 1_800_000_000
    monkeypatch.setattr("time.time", lambda: now)
    _, retry = error_signals(b"", {"retry-after": formatdate(now + 450, usegmt=True)})
    error = StreamError("busy", status=503, retry_after=retry)
    assert plan_recovery(error, 1).delay_s == 450
    assert not plan_recovery(error, 2, elapsed_s=160).retry
