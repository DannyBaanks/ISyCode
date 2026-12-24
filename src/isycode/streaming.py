#!/usr/bin/env python3
"""ISyCode streaming — SSE client for OpenAI-compatible chat completions.

Shows tokens as they arrive so a 10-20s Nemotron round-trip feels alive
instead of frozen. Does NOT modify IsyMotron's Provider; reuses its
config (base_url, api_key, model) for the SSE request.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import json
import math
import re
import socket
import ssl
import threading
import time
from urllib.parse import urlparse
import urllib.request
import urllib.error
from typing import Callable

from isycode.egress import EgressDenied, open_reviewed, review_destination
from isycode.turn_control import TransportRetry, tool_arguments_complete

import os

def _default_stream_timeout() -> float:
    raw = os.environ.get("ISYCODE_STREAM_TIMEOUT_S", "").strip()
    if not raw:
        return 300.0
    try:
        value = float(raw)
        return value if math.isfinite(value) and value > 0 else 300.0
    except ValueError:
        return 300.0

DEFAULT_STREAM_TIMEOUT_S = _default_stream_timeout()
MAX_STREAM_RESPONSE_BYTES = 16 * 1024 * 1024
MAX_STREAM_EVENTS = 10_000
MAX_STREAM_TOOL_CALLS = 64
MAX_TOOL_ARGUMENT_BYTES = 64 * 1024
MAX_TOOL_NAME_BYTES = 1024
_HEADER_NAME_RE = re.compile(r"^[A-Za-z0-9-]+$")
_RESERVED_HEADERS = frozenset({
    "host", "authorization", "content-type", "content-length",
    "accept", "accept-encoding", "connection", "transfer-encoding",
})


def _validated_extra_headers(extra_headers: dict[str, str] | None) -> list[tuple[str, str]]:
    """Validate optional request headers against CRLF/control injection and reserved names."""
    if not extra_headers:
        return []
    validated: list[tuple[str, str]] = []
    for raw_name, raw_value in extra_headers.items():
        if (not isinstance(raw_name, str) or not isinstance(raw_value, str)
                or not _HEADER_NAME_RE.fullmatch(raw_name)
                or raw_name.casefold() in _RESERVED_HEADERS
                or len(raw_name) > 64 or len(raw_value) > 512
                or any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_value)):
            raise StreamError("provider request contains an invalid HTTP header")
        validated.append((raw_name, raw_value))
    return validated


class _RejectRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Streaming requests carry bearer credentials; never follow redirects."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _collect_usage(usage: dict, event: dict) -> None:
    """SSE counters are snapshots, including on frames carrying a choice."""
    counters = event.get("usage")
    if not counters and isinstance(event.get("x_groq"), dict):
        counters = event["x_groq"].get("usage")
    if isinstance(counters, dict) and counters:
        # Preserve split counters without accumulating unbounded metadata
        # across frames. Other fields belong to the newest snapshot.
        previous = {k: usage[k] for k in (
            "prompt_tokens", "completion_tokens", "input_tokens", "output_tokens",
            "cache_read_input_tokens", "cache_creation_input_tokens") if k in usage}
        usage.clear()
        usage.update(previous)
        usage.update(counters)


class StreamError(Exception):
    def __init__(self, message: str, status: int | None = None, *, provider_code: str | None = None,
                 retry_after: float | None = None, context_limit: int | None = None,
                 prompt_tokens: int | None = None, rate_limited: bool = False):
        super().__init__(message)
        self.status = status
        self.provider_code = provider_code
        self.retry_after = retry_after
        self.context_limit = context_limit
        self.prompt_tokens = prompt_tokens
        # The transport recognised a rate limit that this provider sends as HTTP 400.
        self.rate_limited = rate_limited
        self.transport = status is None


class _CompletionBudget:
    """Aggregate response and wall-clock budget shared by both transports."""

    def __init__(self, timeout_s: float | None) -> None:
        if (not isinstance(timeout_s, (int, float)) or isinstance(timeout_s, bool)
                or not math.isfinite(timeout_s) or timeout_s <= 0):
            raise StreamError("provider request timeout must be a finite positive number")
        self.deadline = time.monotonic() + float(timeout_s)
        self.response_bytes = 0
        self.events = 0

    def remaining(self) -> float:
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise StreamError("provider request exceeded its completion deadline")
        return remaining

    def note_bytes(self, count: int) -> None:
        self.response_bytes += count
        if self.response_bytes > MAX_STREAM_RESPONSE_BYTES:
            raise StreamError("provider response exceeds aggregate byte limit")
        self.remaining()

    def note_event(self) -> None:
        self.events += 1
        if self.events > MAX_STREAM_EVENTS:
            raise StreamError("provider response exceeds SSE event limit")
        self.remaining()


def _response_socket(response):
    current = response
    for _ in range(3):
        stream = getattr(current, "fp", None)
        raw = getattr(stream, "raw", None)
        sock = getattr(raw, "_sock", None)
        if sock is not None:
            return sock
        if stream is None:
            break
        current = stream
    return None


@contextmanager
def _sync_deadline(response, budget: _CompletionBudget):
    """Interrupt a blocking urllib read when the absolute deadline expires."""
    sock = _response_socket(response)
    if sock is None:
        # Test doubles need not expose CPython's HTTPResponse socket. The
        # production opener always returns one and is guarded by the timer.
        yield
        return

    def expire() -> None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    timer = threading.Timer(budget.remaining(), expire)
    timer.daemon = True
    timer.start()
    try:
        yield
    finally:
        timer.cancel()


def _sync_readline(response, limit: int, budget: _CompletionBudget) -> bytes:
    """Read one line with the socket idle timeout inside the absolute timer."""
    sock = _response_socket(response)
    if sock is None or not callable(getattr(sock, "settimeout", None)):
        raise StreamError("provider response cannot enforce a completion deadline")
    try:
        sock.settimeout(budget.remaining())
        line = response.readline(limit)
    except (TimeoutError, OSError) as exc:
        raise StreamError("provider request timed out") from exc
    budget.note_bytes(len(line))
    return line



async def _upgrade_client_tls(writer: asyncio.StreamWriter, context: ssl.SSLContext,
                              host: str) -> None:
    """Upgrade a CONNECT stream without turning certificate checks off.

    The chat transport no longer opens a proxy tunnel. This stays so a later
    reviewed tunnel cannot replace the handshake with an unverified socket.
    """
    if callable(getattr(writer, "start_tls", None)):
        await writer.start_tls(context, server_hostname=host)
        return
    # Python 3.10 exposes loop.start_tls but has no StreamWriter upgrade API.
    # Keep this compatibility bridge here; never replace certificate validation.
    await writer.drain()
    protocol = writer._protocol
    transport = await asyncio.get_running_loop().start_tls(
        writer.transport, protocol, context, server_side=False, server_hostname=host)
    if transport is None:
        raise StreamError("provider TLS upgrade failed")
    writer._transport = transport
    protocol._stream_writer = writer
    protocol._transport = transport
    protocol._over_ssl = True

def detect_unexecuted_tool_request(text: str) -> str | None:
    """Recognize a provider's plain-text imitation of a shell tool call.

    The chat transport currently sends no tool schemas and has no execution
    dispatcher. A model can still print the JSON shape it has seen elsewhere;
    callers use this detector to avoid presenting or persisting that as an
    executed action.
    """
    candidate = text.strip()
    fenced = re.fullmatch(r"```(?:json)?\s*\n?(.*?)\n?```", candidate,
                          flags=re.IGNORECASE | re.DOTALL)
    if fenced:
        candidate = fenced.group(1).strip()
    try:
        payload = json.loads(candidate)
    except (TypeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    tool = payload.get("tool")
    args = payload.get("args")
    if (isinstance(tool, str) and tool.casefold() in {"bash", "shell", "terminal", "exec"}
            and isinstance(args, list) and len(args) <= 256
            and all(isinstance(arg, str) for arg in args)):
        return tool.casefold()
    return None


def stream_complete(
    base_url: str,
    api_key: str,
    model: str,
    messages: list[dict],
    max_tokens: int | None = None,
    temperature: float = 0.2,
    token_limit_field: str = "max_tokens",
    reasoning_effort: str | None = None,
    temperature_supported: bool = True,
    timeout_s: float | None = DEFAULT_STREAM_TIMEOUT_S,
    on_chunk: Callable[[str, str], None] | None = None,
    chat_template_kwargs: dict | None = None,
    extra_headers: dict[str, str] | None = None,
) -> dict:
    """Stream a chat completion. Returns collected result.

    on_chunk(kind, text) is called per delta, kind is 'content' or
    'reasoning'. Returns dict with full text, reasoning, token counts,
    finish_reason, latency.
    """
    body = {
        "model": model,
        "messages": messages,
        "stream": True,
    }
    if max_tokens is not None:
        body[token_limit_field] = max_tokens
    if temperature_supported:
        body["temperature"] = temperature
    if reasoning_effort is not None:
        body["reasoning_effort"] = reasoning_effort
    if chat_template_kwargs is not None:
        body["chat_template_kwargs"] = chat_template_kwargs
    headers_map = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "text/event-stream",
    }
    for h_name, h_value in _validated_extra_headers(extra_headers):
        headers_map[h_name] = h_value
    req = urllib.request.Request(
        f"{base_url.rstrip('/')}/chat/completions",
        data=json.dumps(body).encode(),
        method="POST",
        headers=headers_map,
    )
    content_parts: list[str] = []
    reasoning_parts: list[str] = []
    finish_reason: str | None = None
    usage: dict = {}
    t0 = time.time()
    budget = _CompletionBudget(timeout_s)
    try:
        reviewed = review_destination(base_url)
    except EgressDenied as exc:
        raise StreamError(str(exc)) from exc
    try:
        resp = open_reviewed(reviewed, _RejectRedirectHandler()).open(
            req, timeout=budget.remaining())
    except urllib.error.HTTPError as e:
        from isycode.provider_errors import (
            error_signals, parse_context_overflow_limit, rate_limit_as_400)
        try:
            with _sync_deadline(e, budget):
                body = e.read(65536)
                budget.note_bytes(len(body))
        except (urllib.error.URLError, OSError):
            # The provider hung up while its error page was coming in. The
            # status is still the fact the human needs; the async path below
            # already treats a missing body that way.
            body = b""
        code, retry = error_signals(body, {"retry-after": e.headers.get("Retry-After", "")})
        ctx_limit, prompt_toks = (
            parse_context_overflow_limit(body)
            if (code == "context_length_exceeded" or e.code in {400, 413}) else (None, None)
        )
        limited, wait = rate_limit_as_400(urlparse(base_url).hostname, e.code, body)
        raise StreamError(f"provider returned HTTP {e.code}", status=e.code, provider_code=code,
                          retry_after=retry if retry is not None else wait, context_limit=ctx_limit,
                          prompt_tokens=prompt_toks, rate_limited=limited) from e
    except (urllib.error.URLError, OSError) as e:
        raise StreamError(f"stream unreachable: {e}")
    try:
        with _sync_deadline(resp, budget):
            while True:
                # Same bounds as async_stream_complete: one SSE line is at most 1 MiB.
                raw_line = _sync_readline(resp, 1024 * 1024 + 1, budget)
                if not raw_line:
                    break
                if len(raw_line) > 1024 * 1024:
                    raise StreamError("provider SSE frame exceeds 1 MiB")
                line = raw_line.decode(errors="replace").strip()
                if not line.startswith("data:"):
                    continue
                budget.note_event()
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    evt = json.loads(data)
                except json.JSONDecodeError:
                    continue
                if not isinstance(evt, dict):
                    continue
                if "error" in evt:
                    # Providers may fail after HTTP 200; never echo their body.
                    from isycode.provider_errors import error_signals, parse_context_overflow_limit
                    serialized = json.dumps(evt)
                    code, _ = error_signals(serialized)
                    ctx_limit, prompt_toks = (
                        parse_context_overflow_limit(serialized)
                        if code == "context_length_exceeded" else (None, None)
                    )
                    raise StreamError("provider reported a streaming API error", provider_code=code,
                                      context_limit=ctx_limit, prompt_tokens=prompt_toks)
                choices = evt.get("choices")
                if choices is None:
                    choices = []
                if not isinstance(choices, list):
                    raise StreamError("provider returned invalid completion choices")
                _collect_usage(usage, evt)
                if not choices:
                    continue
                choice = choices[0]
                if not isinstance(choice, dict):
                    raise StreamError("provider returned an invalid completion choice")
                delta = choice.get("delta")
                if delta is None:
                    delta = {}
                if not isinstance(delta, dict):
                    raise StreamError("provider returned an invalid completion delta")
                if choice.get("finish_reason"):
                    finish_reason = choice["finish_reason"]
                c = delta.get("content")
                if c:
                    content_parts.append(c)
                    if on_chunk:
                        on_chunk("content", c)
                r = delta.get("reasoning_content")
                if r:
                    reasoning_parts.append(r)
                    if on_chunk:
                        on_chunk("reasoning", r)
    finally:
        resp.close()
    return {
        "text": "".join(content_parts),
        "reasoning": "".join(reasoning_parts),
        "finish_reason": finish_reason,
        "usage": usage,
        "latency_s": time.time() - t0,
    }


async def async_stream_complete(
    base_url: str,
    api_key: str,
    model: str,
    messages: list[dict],
    max_tokens: int | None = None,
    token_limit_field: str = "max_tokens",
    reasoning_effort: str | None = None,
    temperature_supported: bool = True,
    timeout_s: float | None = DEFAULT_STREAM_TIMEOUT_S,
    on_chunk: Callable[[str, str], None] | None = None,
    tools: list[dict] | None = None,
    include_usage: bool = False,
    chat_template_kwargs: dict | None = None,
    provider_name: str = "",
    extra_headers: dict[str, str] | None = None,
) -> dict:
    """Stream a completion over an asyncio-owned socket that its task can cancel."""
    parsed = urlparse(base_url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise StreamError("provider URL must be an HTTP(S) URL with a host")
    if parsed.username or parsed.password:
        raise StreamError("provider URL must not contain embedded credentials")
    if any(char in api_key for char in "\r\n"):
        raise StreamError("provider credential contains invalid HTTP header characters")
    validated_extra = _validated_extra_headers(extra_headers)
    started = time.monotonic()
    budget = _CompletionBudget(timeout_s)
    try:
        # Resolve off the event loop: a cold or contended resolver must not
        # freeze the TUI before the request's first byte.
        reviewed = await asyncio.to_thread(review_destination, base_url)
    except EgressDenied as exc:
        raise StreamError(str(exc)) from exc

    body = {"model": model, "messages": messages, "stream": True}
    if include_usage:
        body["stream_options"] = {"include_usage": True}
    if tools:
        body["tools"] = tools
        body["tool_choice"] = "auto"
    if max_tokens is not None:
        body[token_limit_field] = max_tokens
    if temperature_supported:
        body["temperature"] = 0.2
    if reasoning_effort is not None:
        body["reasoning_effort"] = reasoning_effort
    if chat_template_kwargs is not None:
        body["chat_template_kwargs"] = chat_template_kwargs
    payload = json.dumps(body).encode("utf-8")
    host = parsed.hostname.encode("idna").decode("ascii")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    host_header = f"[{host}]" if ":" in host else host
    if parsed.port:
        host_header = f"{host_header}:{port}"
    request_path = parsed.path.rstrip("/") + "/chat/completions"
    if parsed.query:
        request_path += "?" + parsed.query
    if any(char in request_path for char in "\r\n "):
        raise StreamError("provider URL contains invalid request-target characters")

    async def bounded(awaitable):
        """Wait within the completion deadline without changing cancellation.

        Python 3.10's ``asyncio.wait_for`` can report a cancelled read as
        ``TimeoutError``. ``asyncio.wait`` leaves ``CancelledError`` alone.
        """
        inner = asyncio.ensure_future(awaitable)
        try:
            done, _pending = await asyncio.wait({inner}, timeout=budget.remaining())
        except asyncio.CancelledError:
            inner.cancel()
            raise
        except BaseException:
            inner.cancel()
            raise
        if inner not in done:
            inner.cancel()
            raise asyncio.TimeoutError()
        return inner.result()

    tls = ssl.create_default_context() if parsed.scheme == "https" else None
    # The peer is the address review_destination accepted. The Host header and
    # the TLS name stay the configured hostname. An ambient proxy is not used.
    peer = reviewed.ips[0]

    async def connect_once():
        # Retries stay here, before request bytes. A lost response is not retried.
        return await bounded(asyncio.open_connection(
            peer, reviewed.port, ssl=tls, server_hostname=host if tls else None))

    try:
        reader, writer = await TransportRetry().attempt(connect_once)
    except asyncio.CancelledError:
        raise
    except (ConnectionRefusedError, TimeoutError, asyncio.TimeoutError, OSError) as exc:
        raise StreamError("provider connection failed") from exc
    content: list[str] = []
    reasoning: list[str] = []
    usage: dict = {}
    tool_calls: dict[int, dict] = {}
    finish_reason = None
    line_buffer = bytearray()
    stream_done = False

    def consume_sse_line(raw_line: bytes) -> bool:
        nonlocal finish_reason, stream_done
        line = raw_line.decode("utf-8", errors="replace").strip()
        if not line.startswith("data:"):
            return False
        budget.note_event()
        data = line[5:].strip()
        if data == "[DONE]":
            stream_done = True
            return True
        try:
            event = json.loads(data)
        except json.JSONDecodeError:
            return False
        if not isinstance(event, dict):
            return False
        if "error" in event:
            # Providers may fail after sending HTTP 200. Never echo their body:
            # it can contain credentials or private request/transcript data.
            from isycode.provider_errors import error_signals, parse_context_overflow_limit
            serialized = json.dumps(event)
            code, _ = error_signals(serialized)
            ctx_limit, prompt_toks = (
                parse_context_overflow_limit(serialized)
                if code == "context_length_exceeded" else (None, None)
            )
            raise StreamError("provider reported a streaming API error", provider_code=code,
                              context_limit=ctx_limit, prompt_tokens=prompt_toks)
        choices = event.get("choices")
        if choices is None:
            choices = []
        if not isinstance(choices, list):
            raise StreamError("provider returned invalid completion choices")
        _collect_usage(usage, event)
        if not choices:
            return False
        choice = choices[0]
        if not isinstance(choice, dict):
            raise StreamError("provider returned an invalid completion choice")
        if choice.get("finish_reason"):
            finish_reason = choice["finish_reason"]
        delta = choice.get("delta")
        if delta is None:
            delta = {}
        if not isinstance(delta, dict):
            raise StreamError("provider returned an invalid completion delta")
        if isinstance(delta.get("content"), str):
            content.append(delta["content"])
            if on_chunk:
                on_chunk("content", delta["content"])
        if isinstance(delta.get("reasoning_content"), str):
            reasoning.append(delta["reasoning_content"])
            if on_chunk:
                on_chunk("reasoning", delta["reasoning_content"])
        items = delta.get("tool_calls")
        if items is None:
            items = []
        if not isinstance(items, list):
            raise StreamError("provider returned invalid tool call deltas")
        for item in items:
            if not isinstance(item, dict):
                raise StreamError("provider returned an invalid tool call delta")
            index = item.get("index")
            if (type(index) is not int or index < 0
                    or index >= MAX_STREAM_TOOL_CALLS):
                raise StreamError("provider returned an invalid tool call index")
            if index not in tool_calls and index != len(tool_calls):
                raise StreamError("provider returned a sparse tool call index")
            call = tool_calls.setdefault(index, {
                "id": "", "type": "function", "function": {"name": "", "arguments": ""},
            })
            if isinstance(item.get("id"), str):
                call["id"] = item["id"][:160]
            function = item.get("function")
            if function is None:
                function = {}
            if not isinstance(function, dict):
                raise StreamError("provider returned an invalid tool function delta")
            if isinstance(function.get("name"), str):
                call["function"]["name"] += function["name"]
                if len(call["function"]["name"].encode("utf-8")) > MAX_TOOL_NAME_BYTES:
                    raise StreamError("provider tool name exceeds 1 KiB")
            if isinstance(function.get("arguments"), str):
                call["function"]["arguments"] += function["arguments"]
                if (len(call["function"]["arguments"].encode("utf-8"))
                        > MAX_TOOL_ARGUMENT_BYTES):
                    raise StreamError("provider tool arguments exceed 64 KiB")
        return False

    async def consume_bytes(data: bytes) -> bool:
        budget.note_bytes(len(data))
        line_buffer.extend(data)
        while True:
            newline = line_buffer.find(b"\n")
            if (newline < 0 and len(line_buffer) > 1024 * 1024) or newline > 1024 * 1024:
                raise StreamError("provider SSE frame exceeds 1 MiB")
            if newline < 0:
                return False
            raw_line = bytes(line_buffer[:newline])
            del line_buffer[:newline + 1]
            if consume_sse_line(raw_line):
                return True

    try:
        extra_block = "".join(f"{name}: {value}\r\n" for name, value in validated_extra)
        writer.write(
            f"POST {request_path} HTTP/1.1\r\n"
            f"Host: {host_header}\r\n"
            f"Authorization: Bearer {api_key}\r\n"
            "Content-Type: application/json\r\n"
            "Accept: text/event-stream\r\n"
            "Accept-Encoding: identity\r\n"
            "Connection: close\r\n"
            f"{extra_block}"
            f"Content-Length: {len(payload)}\r\n\r\n".encode("ascii") + payload)
        await bounded(writer.drain())
        status_line = await bounded(reader.readline())
        if not status_line:
            raise StreamError("provider closed a truncated response")
        try:
            status_parts = status_line.decode("latin-1").strip().split(" ", 2)
            version, status_text = status_parts[:2]
            status = int(status_text)
        except (ValueError, TypeError):
            raise StreamError("provider returned an invalid HTTP status line")
        if not version.startswith("HTTP/"):
            raise StreamError("provider returned an invalid HTTP status line")
        headers: dict[str, str] = {}
        header_bytes = 0
        while True:
            header_line = await bounded(reader.readline())
            header_bytes += len(header_line)
            if header_bytes > 65536:
                raise StreamError("provider response headers are too large")
            if header_line in {b"\r\n", b"\n", b""}:
                break
            if b":" in header_line:
                key, value = header_line.decode("latin-1").split(":", 1)
                headers[key.strip().casefold()] = value.strip()
        if provider_name and headers:
            try:
                from isycode.provider_quotas import record_http_rate_limits
                record_http_rate_limits(provider_name, headers, model=model)
            except Exception:
                pass
        if status != 200:
            from isycode.provider_errors import error_signals
            error_body = b""
            async def read_error_body() -> bytes:
                if "chunked" in headers.get("transfer-encoding", "").casefold():
                    # A quota code can span multiple chunks. Keep the same
                    # aggregate byte limit and outer read deadline.
                    body = bytearray()
                    while len(body) < 65536:
                        line = await reader.readline()
                        if not line:
                            break
                        size = int(line.split(b";", 1)[0].strip(), 16)
                        if size <= 0:
                            break
                        body.extend(await reader.readexactly(min(size, 65536 - len(body))))
                        if len(body) == 65536 or await reader.readexactly(2) != b"\r\n":
                            break
                    return bytes(body)
                if "content-length" in headers:
                    return await reader.readexactly(min(max(0, int(headers["content-length"])), 65536))
                return await reader.read(65536)

            try:
                # wait_for, not asyncio.timeout: the latter is Python 3.11+.
                error_body = await asyncio.wait_for(
                    read_error_body(), min(3.0, budget.remaining()))
            except (ValueError, OSError, asyncio.TimeoutError, asyncio.IncompleteReadError):
                pass
            code, retry = error_signals(error_body, headers)
            from isycode.provider_errors import parse_context_overflow_limit, rate_limit_as_400
            ctx_limit, prompt_toks = (
                parse_context_overflow_limit(error_body)
                if (code == "context_length_exceeded" or status in {400, 413}) else (None, None)
            )
            limited, wait = rate_limit_as_400(parsed.hostname, status, error_body)
            failure = StreamError(f"provider returned HTTP {status}", status=status, provider_code=code,
                                  retry_after=retry if retry is not None else wait, context_limit=ctx_limit,
                                  prompt_tokens=prompt_toks, rate_limited=limited)
            if (include_usage and status in {400, 422} and code in {None, "invalid_request_error"}
                    and re.search(rb"\b(stream_options|include_usage)\b", error_body, re.I)
                    and re.search(rb"unknown|unsupported|not supported|unrecognized|not permitted|extra_forbidden",
                                  error_body, re.I)):
                failure.usage_unsupported = True
            raise failure

        async def read_chunked() -> None:
            while True:
                size_line = await bounded(reader.readline())
                if not size_line:
                    raise StreamError("provider closed a truncated chunked stream")
                try:
                    size = int(size_line.split(b";", 1)[0].strip(), 16)
                except ValueError as error:
                    raise StreamError("provider returned an invalid chunked stream") from error
                if size == 0:
                    while await bounded(reader.readline()) not in {b"\r\n", b"\n", b""}:
                        pass
                    return
                remaining = size
                while remaining:
                    data = await bounded(reader.read(min(65536, remaining)))
                    if not data:
                        raise StreamError("provider closed a truncated chunked stream")
                    remaining -= len(data)
                    if await consume_bytes(data):
                        return
                await bounded(reader.readexactly(2))

        transfer_encoding = headers.get("transfer-encoding", "").casefold()
        if "chunked" in transfer_encoding:
            await read_chunked()
        elif "content-length" in headers:
            try:
                remaining = int(headers["content-length"])
            except ValueError as error:
                raise StreamError("provider returned an invalid content length") from error
            if remaining < 0 or remaining > MAX_STREAM_RESPONSE_BYTES:
                raise StreamError("provider response exceeds aggregate byte limit")
            while remaining:
                data = await bounded(reader.read(min(65536, remaining)))
                if not data:
                    raise StreamError("provider closed a truncated response")
                remaining -= len(data)
                if await consume_bytes(data):
                    break
        else:
            while True:
                data = await bounded(reader.read(65536))
                if not data or await consume_bytes(data):
                    break
        if not stream_done and not finish_reason:
            raise StreamError("provider closed an incomplete completion stream")
        executable: list[dict] = []
        # [DONE] is the end of the frame. A finish reason without it, a length
        # stop, or arguments that are not one JSON object are not a tool call.
        if stream_done and finish_reason not in {"length", "content_filter"}:
            for index in sorted(tool_calls):
                call = tool_calls[index]
                raw = (call.get("function") or {}).get("arguments")
                if tool_arguments_complete(raw):
                    executable.append(call)
        return {
            "text": "".join(content), "reasoning": "".join(reasoning),
            "finish_reason": finish_reason, "usage": usage,
            "tool_calls": executable,
            "latency_s": time.monotonic() - started,
        }
    except asyncio.TimeoutError as error:
        raise StreamError("provider request timed out") from error
    except asyncio.IncompleteReadError as error:
        raise StreamError("provider closed a truncated chunked stream") from error
    except PermissionError:
        raise
    except (ConnectionError, ssl.SSLError, OSError) as error:
        if isinstance(error, ssl.SSLCertVerificationError):
            raise StreamError("provider TLS certificate verification failed") from error
        raise StreamError("provider connection failed") from error
    finally:
        writer.close()
        try:
            await asyncio.wait_for(writer.wait_closed(), timeout=1.0)
        except (asyncio.TimeoutError, OSError):
            pass
