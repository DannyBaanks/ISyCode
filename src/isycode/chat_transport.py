"""Pick the wire protocol for the selected provider: OpenAI-compatible or Anthropic Messages.

Callers keep one message shape (OpenAI chat messages) and one response shape
(``{"text", "tool_calls"}``); authorization stays with ProviderNetworkOwner.
"""
from __future__ import annotations

from typing import Any, Callable

from isycode.providers import PRESETS
from isycode.streaming import DEFAULT_STREAM_TIMEOUT_S, async_stream_complete


STREAM_USAGE_PROVIDERS = frozenset({"openai", "nvidia", "deepseek", "alibaba", "adaption"})


def uses_anthropic(provider: Any) -> bool:
    return PRESETS.get(getattr(provider, "name", ""), {}).get("api") == "anthropic"


def _merge_system_messages(messages: list[dict]) -> list[dict]:
    """Coalesce multiple system messages into one leading system message.

    Some OpenAI-compatible gateways (e.g. Adaption) reject requests containing
    more than one ``role == "system"`` message with HTTP 400.
    """
    system_parts: list[str] = []
    other_messages: list[dict] = []
    for msg in messages:
        if msg.get("role") == "system":
            content = msg.get("content")
            if isinstance(content, str):
                if content.strip():
                    system_parts.append(content)
            elif content is not None:
                system_parts.append(str(content))
        else:
            other_messages.append(msg)
    if not system_parts:
        return other_messages
    return [{"role": "system", "content": "\n\n".join(system_parts)}, *other_messages]


async def provider_complete(provider: Any, messages: list[dict], *, max_tokens: int | None = None,
                            on_chunk: Callable[[str, str], None] | None = None,
                            tools: list[dict] | None = None) -> dict:
    api = PRESETS.get(getattr(provider, 'name', ''), {}).get('api')
    if api == 'codex':
        from pathlib import Path
        from isycode.codex_connector import CodexConnector
        identity = provider.connector_identity
        async with CodexConnector(
                identity['executable'], Path(identity['home']),
                executable_sha256=identity['executable_sha256']) as connector:
            return await connector.complete(provider.model, messages, tools, on_chunk,
                                            effort=provider.reasoning_effort)
    if api == 'antigravity':
        from pathlib import Path
        from isycode.antigravity_connector import AntigravityConnector
        identity = provider.connector_identity
        async with AntigravityConnector(
                identity['executable'], Path(identity['home']),
                executable_sha256=identity['executable_sha256']) as connector:
            return await connector.complete(provider.model, messages, tools, on_chunk,
                                            effort=provider.reasoning_effort)
    if api == 'claude-code':
        from pathlib import Path
        from isycode.claude_connector import ClaudeConnector
        identity = provider.connector_identity
        async with ClaudeConnector(
                identity['executable'], Path(identity['home']),
                executable_sha256=identity['executable_sha256']) as connector:
            return await connector.complete(provider.model, messages, tools, on_chunk,
                                            effort=provider.reasoning_effort)
    if uses_anthropic(provider):
        from isycode.anthropic_provider import anthropic_stream_complete

        return await anthropic_stream_complete(
            provider.api_key, provider.model, messages, max_tokens=max_tokens,
            effort=provider.reasoning_effort, on_chunk=on_chunk, tools=tools,
            base_url=provider.base_url, timeout_s=DEFAULT_STREAM_TIMEOUT_S)
    from urllib.parse import urlsplit
    from isycode.reasoning_options import thinking_options
    thinking = thinking_options(provider.name, provider.model, provider.reasoning_effort)
    extra = {"chat_template_kwargs": thinking} if thinking is not None else {}
    if provider.name == "xai":
        from isycode.grok_session import SESSION_HOST, session_headers
        if (urlsplit(provider.base_url).hostname or "").casefold() == SESSION_HOST:
            extra["extra_headers"] = session_headers()
    preset = PRESETS.get(getattr(provider, "name", ""), {})
    effective_max_tokens = (
        max_tokens if max_tokens is not None
        else preset.get("default_max_tokens")
    )
    wire_messages = _merge_system_messages(messages) if preset.get("merge_system_messages") else messages
    return await async_stream_complete(
        provider.base_url, provider.api_key, provider.model, wire_messages, max_tokens=effective_max_tokens,
        token_limit_field=provider.token_limit_field,
        reasoning_effort=None if thinking is not None else provider.reasoning_effort,
        temperature_supported=provider.temperature_supported,
        on_chunk=on_chunk, tools=tools,
        include_usage=(provider.name in STREAM_USAGE_PROVIDERS
                       and not getattr(provider, "disable_stream_usage", False)),
        provider_name=provider.name, **extra)


def assistant_turn(response: dict) -> dict:
    """The assistant message to append before tool results, replay data included."""
    message = {"role": "assistant", "content": response.get("text") or None,
               "tool_calls": response.get("tool_calls", [])}
    if response.get("anthropic_content"):
        # Thinking blocks must go back unchanged within the same turn.
        message["_anthropic_content"] = response["anthropic_content"]
    return message


__all__ = ["assistant_turn", "provider_complete", "uses_anthropic"]
