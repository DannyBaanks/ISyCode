"""Native Anthropic Messages API transport for ISyCode's chat loop.

The rest of ISyCode keeps OpenAI-shaped chat messages; this module converts
them to the Messages API, streams through the official ``anthropic`` SDK, and
returns the same ``{"text", "tool_calls"}`` shape as the OpenAI transport.
It is only a transport: ProviderNetworkOwner still authorizes and receipts
every request, and tools still run through their own owners.

Thinking blocks produced during a tool loop are returned in
``anthropic_content`` and must be replayed unchanged on the next request of
the same turn. Earlier turns are sent as plain text, and in-turn context
trimming can edit history, so requests set ``prefix_mismatch_behavior`` to
``drop_block``: an invalidated thinking block is dropped instead of failing.
"""
from __future__ import annotations

import json
from typing import Any, Callable

from isycode.providers import ProviderError
from isycode.streaming import StreamError

DEFAULT_MODEL = "claude-opus-5-5"
ANTHROPIC_BASE_URL = "https://api.anthropic.com"
# Models that take adaptive thinking and output_config.effort.
ADAPTIVE_THINKING_MODELS = frozenset({
    "claude-fable-5-1", "claude-fable-5", "claude-opus-5-5", "claude-opus-5",
    "claude-opus-4-8", "claude-opus-4-7", "claude-opus-4-6", "claude-sonnet-5-5",
    "claude-sonnet-5", "claude-sonnet-4-6",
})
# Server-side refusal fallback ("default" routing) on the Claude API.
FALLBACK_MODELS = frozenset({"claude-fable-5-1", "claude-opus-5-5", "claude-opus-5",
                             "claude-sonnet-5-5"})
EFFORT_LEVELS = frozenset({"low", "medium", "high", "xhigh", "max"})
THINKING_BINDING_BETA = "thinking-binding-controls-2026-08-01"
FALLBACK_BETA = "server-side-fallback-2026-07-01"


def sdk_available() -> bool:
    try:
        import anthropic  # noqa: F401
    except ImportError:
        return False
    return True


def to_anthropic(messages: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    """Split leading system messages into ``system`` and convert the rest."""
    index = 0
    system_parts = []
    while index < len(messages) and messages[index].get("role") == "system":
        system_parts.append(str(messages[index].get("content") or ""))
        index += 1
    converted: list[dict[str, Any]] = []
    for message in messages[index:]:
        role = message.get("role")
        if role == "tool":
            result = {"type": "tool_result", "tool_use_id": message.get("tool_call_id", ""),
                      "content": str(message.get("content") or "")}
            previous = converted[-1] if converted else None
            # All results for one assistant turn go back in a single user message.
            if (previous and previous["role"] == "user" and isinstance(previous["content"], list)
                    and all(block.get("type") == "tool_result" for block in previous["content"])):
                previous["content"].append(result)
            else:
                converted.append({"role": "user", "content": [result]})
        elif role == "assistant":
            content = message.get("_anthropic_content")
            if not content:
                content = []
                if message.get("content"):
                    content.append({"type": "text", "text": message["content"]})
                for call in message.get("tool_calls") or []:
                    function = call.get("function", {})
                    try:
                        arguments = json.loads(function.get("arguments") or "{}")
                    except json.JSONDecodeError:
                        arguments = {}
                    content.append({"type": "tool_use", "id": call.get("id", ""),
                                    "name": function.get("name", ""), "input": arguments})
            converted.append({"role": "assistant", "content": content})
        elif role in {"user", "system"}:
            content = message.get("content") or ""
            if isinstance(content, list):
                blocks = []
                for block in content:
                    if block.get("type") == "text":
                        blocks.append({"type": "text", "text": block["text"]})
                    elif block.get("type") == "image_url":
                        import re
                        match = re.fullmatch(r"data:(image/(?:png|jpeg|webp|gif));base64,([A-Za-z0-9+/=]+)", block["image_url"]["url"])
                        if not match:
                            raise ValueError("Only attached inline images are supported")
                        blocks.append({"type": "image", "source": {"type": "base64", "media_type": match[1], "data": match[2]}})
                content = blocks
            if role == "user" and converted and converted[-1]["role"] == "user":
                prev_content = converted[-1]["content"]
                if isinstance(prev_content, str) and isinstance(content, str):
                    if prev_content and content:
                        converted[-1]["content"] = f"{prev_content}\n\n{content}"
                    else:
                        converted[-1]["content"] = prev_content or content
                else:
                    prev_blocks = (
                        list(prev_content)
                        if isinstance(prev_content, list)
                        else ([{"type": "text", "text": prev_content}] if prev_content else [])
                    )
                    new_blocks = (
                        list(content)
                        if isinstance(content, list)
                        else ([{"type": "text", "text": content}] if content else [])
                    )
                    converted[-1]["content"] = prev_blocks + new_blocks
            else:
                converted.append({"role": role, "content": content})
    return "\n\n".join(part for part in system_parts if part), converted


def to_anthropic_tools(tools: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    result = []
    for tool in tools or []:
        function = tool.get("function", {})
        result.append({"name": function.get("name", ""),
                       "description": function.get("description", ""),
                       "input_schema": function.get("parameters") or {"type": "object", "properties": {}},
                       # Inputs stream as generated; every ISyCode tool validates its own arguments.
                       "eager_input_streaming": True})
    return result


def request_options(model: str, effort: str | None) -> dict[str, Any]:
    """Thinking, effort, fallback and beta options for one model."""
    options: dict[str, Any] = {"betas": []}
    if model in ADAPTIVE_THINKING_MODELS:
        options["thinking"] = {"type": "adaptive", "display": "summarized",
                               "block_binding": {"prefix_mismatch_behavior": "drop_block"}}
        options["output_config"] = {"effort": effort if effort in EFFORT_LEVELS else "medium"}
        options["betas"].append(THINKING_BINDING_BETA)
    if model in FALLBACK_MODELS:
        options["fallbacks"] = "default"
        options["betas"].append(FALLBACK_BETA)
    return options


def _tool_calls(content: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"id": block.get("id", ""), "type": "function", "function": {
        "name": block.get("name", ""),
        "arguments": json.dumps(block.get("input") if isinstance(block.get("input"), dict) else {},
                                ensure_ascii=False)}}
            for block in content if block.get("type") == "tool_use"]


def interpret(content: list[dict[str, Any]], stop_reason: str | None,
              stop_details: dict[str, Any] | None) -> dict[str, Any]:
    """Map a final message to ISyCode's response shape; never run truncated tool calls."""
    text = "".join(block.get("text", "") for block in content if block.get("type") == "text")
    if stop_reason == "refusal":
        category = (stop_details or {}).get("category") or "unspecified"
        return {"text": f"Claude declined this request (category: {category}). Nothing was run.",
                "tool_calls": [], "stop_reason": stop_reason}
    calls = _tool_calls(content)
    if stop_reason == "max_tokens" and calls:
        return {"text": (text + "\n\n[The answer hit its length limit while writing a tool call; "
                         "the call was not run. Raise Answer length in Settings → My defaults.]"),
                "tool_calls": [], "stop_reason": stop_reason}
    return {"text": text, "tool_calls": calls, "anthropic_content": content,
            "stop_reason": stop_reason}


def _sdk_httpx(anthropic: Any):
    import importlib
    client_module = importlib.import_module(anthropic.__name__ + "._client")
    for name in ("httpx", "httpx2"):
        module = getattr(client_module, name, None)
        if module is not None:
            return module
    raise ProviderError("the Anthropic SDK has no HTTP client to pin", transport=True)


class _DialReviewedPeer:
    """Dial the address review accepted. The request URL keeps the hostname."""

    def __init__(self, peer: str, inner: Any):
        self._peer = peer
        self._inner = inner

    def connect_tcp(self, host: str, port: int, timeout: float | None = None,
                    local_address: str | None = None, socket_options: Any = None):
        return self._inner.connect_tcp(
            self._peer, port, timeout=timeout, local_address=local_address,
            socket_options=socket_options)

    def __getattr__(self, name: str):
        return getattr(self._inner, name)


def _pinned_sdk_client(anthropic: Any, *, api_key: str | None, base_url: str,
                       timeout_s: float | None, peer: str, asynchronous: bool):
    httpx_mod = _sdk_httpx(anthropic)
    transport_cls = httpx_mod.AsyncHTTPTransport if asynchronous else httpx_mod.HTTPTransport
    client_cls = httpx_mod.AsyncClient if asynchronous else httpx_mod.Client
    sdk_cls = anthropic.AsyncAnthropic if asynchronous else anthropic.Anthropic
    transport = transport_cls(trust_env=False, retries=0)
    pool = getattr(transport, "_pool", None)
    inner = getattr(pool, "_network_backend", None) if pool is not None else None
    if inner is None or not callable(getattr(inner, "connect_tcp", None)):
        raise ProviderError("cannot pin the Anthropic connection to the reviewed address",
                            transport=True)
    pool._network_backend = _DialReviewedPeer(peer, inner)
    client_options: dict[str, Any] = {
        "transport": transport, "trust_env": False, "follow_redirects": False}
    if timeout_s is not None:
        client_options["timeout"] = timeout_s
    return sdk_cls(api_key=api_key, base_url=base_url, timeout=timeout_s,
                   http_client=client_cls(**client_options))


async def anthropic_stream_complete(api_key: str | None, model: str, messages: list[dict],
                                    *, max_tokens: int | None = None, effort: str | None = None,
                                    on_chunk: Callable[[str, str], None] | None = None,
                                    tools: list[dict] | None = None,
                                    base_url: str = ANTHROPIC_BASE_URL,
                                    timeout_s: float | None = None,
                                    client: Any = None) -> dict[str, Any]:
    """Stream one Messages API request and return ISyCode's response shape."""
    try:
        import anthropic
    except ImportError as exc:
        raise ProviderError("the Anthropic provider needs the optional SDK: "
                            "pip install 'isycode[anthropic]'") from exc
    system, converted = to_anthropic(messages)
    options = request_options(model, effort)
    betas = options.pop("betas")
    if client is None:
        from isycode.egress import EgressDenied, review_destination
        try:
            reviewed = review_destination(base_url)
        except EgressDenied as exc:
            raise ProviderError(str(exc), transport=True) from exc
        client = _pinned_sdk_client(
            anthropic, api_key=api_key, base_url=base_url, timeout_s=timeout_s,
            peer=reviewed.ips[0], asynchronous=True)
    request: dict[str, Any] = {"model": model, "messages": converted, **options}
    if max_tokens is None:
        # Anthropic requires max_tokens on Messages. Its model catalog supplies
        # the endpoint's per-model ceiling; ISyCode does not choose one.
        try:
            metadata = await client.models.retrieve(model)
        except anthropic.AuthenticationError as exc:
            raise ProviderError("Anthropic rejected the API key", 401) from exc
        except anthropic.PermissionDeniedError as exc:
            raise ProviderError("this API key cannot use that model", 403) from exc
        except anthropic.NotFoundError as exc:
            raise ProviderError(f"model {model!r} was not found", 404) from exc
        except anthropic.RateLimitError as exc:
            raise ProviderError("Anthropic rate limit reached; try again shortly", 429) from exc
        except anthropic.APIStatusError as exc:
            raise ProviderError(f"Anthropic API error {exc.status_code}", exc.status_code) from exc
        except anthropic.APIConnectionError as exc:
            raise ProviderError("could not reach the Anthropic API", transport=True) from exc
        max_tokens = metadata.max_tokens
    request["max_tokens"] = max_tokens
    if system:
        request["system"] = system
    if tools:
        request["tools"] = to_anthropic_tools(tools)
    if betas:
        request["betas"] = betas
    try:
        async with client.beta.messages.stream(**request) as stream:
            resp_headers = getattr(getattr(stream, "response", None), "headers", None)
            if resp_headers:
                try:
                    from isycode.provider_quotas import record_http_rate_limits
                    record_http_rate_limits("anthropic", dict(resp_headers), model=model)
                except Exception:
                    pass
            async for event in stream:
                if event.type == "content_block_delta" and on_chunk is not None:
                    if event.delta.type == "thinking_delta" and event.delta.thinking:
                        on_chunk("reasoning", event.delta.thinking)
                    elif event.delta.type == "text_delta":
                        on_chunk("content", event.delta.text)
            final = await stream.get_final_message()
    except ValueError as exc:
        # Eager tool input the SDK could not parse at all: there is no complete
        # tool_use to answer, so the turn fails and nothing runs.
        raise StreamError("the model's tool input could not be parsed; nothing was run") from exc
    except anthropic.AuthenticationError as exc:
        raise ProviderError("Anthropic rejected the API key", 401) from exc
    except anthropic.PermissionDeniedError as exc:
        raise ProviderError("this API key cannot use that model", 403) from exc
    except anthropic.NotFoundError as exc:
        raise ProviderError(f"model {model!r} was not found", 404) from exc
    except anthropic.RateLimitError as exc:
        raise ProviderError("Anthropic rate limit reached; try again shortly", 429) from exc
    except anthropic.APIStatusError as exc:
        raise ProviderError(f"Anthropic API error {exc.status_code}", exc.status_code) from exc
    except anthropic.APIConnectionError as exc:
        raise ProviderError("could not reach the Anthropic API", transport=True) from exc
    content = [block.to_dict() for block in final.content]
    details = final.stop_details.to_dict() if getattr(final, "stop_details", None) else None
    response = interpret(content, final.stop_reason, details)
    usage = getattr(final, "usage", None)
    response["usage"] = usage.to_dict() if usage is not None else None
    return response


def list_models(api_key: str | None, base_url: str = ANTHROPIC_BASE_URL) -> list[str]:
    try:
        import anthropic
    except ImportError as exc:
        raise ProviderError("the Anthropic provider needs the optional SDK: "
                            "pip install 'isycode[anthropic]'") from exc
    from isycode.egress import EgressDenied, review_destination
    try:
        reviewed = review_destination(base_url)
    except EgressDenied as exc:
        raise ProviderError(str(exc), transport=True) from exc
    try:
        client = _pinned_sdk_client(
            anthropic, api_key=api_key, base_url=base_url, timeout_s=30.0,
            peer=reviewed.ips[0], asynchronous=False)
        return sorted(model.id for model in client.models.list())
    except anthropic.APIStatusError as exc:
        raise ProviderError("Anthropic model catalog request failed", exc.status_code) from exc
    except anthropic.APIConnectionError as exc:
        raise ProviderError("Anthropic model catalog is unavailable", transport=True) from exc


__all__ = ["DEFAULT_MODEL", "anthropic_stream_complete", "interpret", "list_models",
           "request_options", "sdk_available", "to_anthropic", "to_anthropic_tools"]
