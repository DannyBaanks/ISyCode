"""ISyCode's OpenAI-compatible provider catalog and transport metadata.

This is the chat-facing provider seam. IsyMotron may still offer a separate
planner/runtime, but importing or using this catalog does not require it.
"""
from __future__ import annotations

from pathlib import Path

import json
import os
import secrets
import stat
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from isycode.config import credential_state, load_api_key, provider_default_model
from isycode.egress import cleartext_loopback_host


DEFAULT_MODEL = "nvidia/nemotron-3-super-120b-a12b"
# supports_tools describes the endpoint's function-calling protocol, not a
# guarantee for every hosted model. Tools remain filtered by Workspace Authority;
# users must select a tool-capable model (and llama.cpp chat template).
PRESETS: dict[str, dict[str, Any]] = {
    "openai": {"base_url": "https://api.openai.com/v1", "key_env": "OPENAI_API_KEY",
               "label": "OpenAI API", "default_model": "gpt-6-luna",
               "supports_tools": True,
               "token_limit_field": "max_completion_tokens", "reasoning_effort": "medium"},
    "chatgpt": {"base_url": "https://chatgpt.com/backend-api/codex", "key_env": "",
                "label": "ChatGPT subscription (Codex)", "default_model": "auto",
                "key_required": False, "supports_tools": True, "api": "codex",
                "auth_hosts": ["auth.openai.com", "chatgpt.com"]},
    "antigravity": {"base_url": "https://daily-cloudcode-pa.googleapis.com", "key_env": "",
                    "label": "Google Antigravity (OAuth)", "default_model": "auto",
                    "key_required": False, "supports_tools": True, "api": "antigravity",
                    "auth_hosts": ["accounts.google.com", "daily-cloudcode-pa.googleapis.com"]},
    "claude": {"base_url": "https://api.anthropic.com", "key_env": "",
               "label": "Claude subscription (Claude Code)", "default_model": "auto",
               "key_required": False, "supports_tools": True, "api": "claude-code",
               "auth_hosts": ["claude.com", "claude.ai", "api.anthropic.com"]},
    "nvidia": {"base_url": "https://integrate.api.nvidia.com/v1",
               "key_env": "NVIDIA_NIM_API_KEY",
               "key_env_aliases": ("NVIDIA_API_KEY",),
               "label": "NVIDIA NIM",
               "supports_tools": True},
    "nebius": {"base_url": "https://api.tokenfactory.us-central1.nebius.com/v1",
               "key_env": "NEBIUS_API_KEY", "label": "Nebius Token Factory",
               "supports_tools": True},
    "groq": {"base_url": "https://api.groq.com/openai/v1",
             "key_env": "GROQ_API_KEY", "label": "Groq",
             "default_model": "openai/gpt-oss-120b", "supports_tools": True},
    "openrouter": {"base_url": "https://openrouter.ai/api/v1",
                   "key_env": "OPENROUTER_API_KEY", "label": "OpenRouter",
                   "default_model": "openai/gpt-oss-120b"},
    # Native Messages API (optional `anthropic` SDK), not an OpenAI-compatible endpoint.
    "anthropic": {"base_url": "https://api.anthropic.com", "key_env": "ANTHROPIC_API_KEY",
                  "label": "Anthropic (Claude)", "default_model": "claude-opus-5-5",
                  "supports_tools": True, "api": "anthropic", "reasoning_effort": "medium"},
    "ollama": {"base_url": "http://127.0.0.1:11434/v1", "key_env": "OLLAMA_API_KEY",
               "label": "Ollama (local)", "key_required": False,
               "default_model": "llama3.1:8b", "supports_tools": True},
    "llamacpp": {"base_url": "http://127.0.0.1:8080/v1", "key_env": "LLAMACPP_API_KEY",
                 "label": "llama.cpp server (local)", "key_required": False,
                 "default_model": "local", "supports_tools": True},
    "lmstudio": {"base_url": "http://127.0.0.1:1234/v1", "key_env": "LMSTUDIO_API_KEY",
                 "label": "LM Studio", "key_required": False,
                 "default_model": "local", "supports_tools": True},
    "xai": {"base_url": "https://api.x.ai/v1", "key_env": "XAI_API_KEY",
            "label": "xAI Grok", "default_model": "grok-4", "supports_tools": True},
    "deepseek": {"base_url": "https://api.deepseek.com/v1", "key_env": "DEEPSEEK_API_KEY",
                 "label": "DeepSeek", "default_model": "deepseek-chat", "supports_tools": True},
    "fireworks": {"base_url": "https://api.fireworks.ai/inference/v1",
                  "key_env": "FIREWORKS_API_KEY", "label": "Fireworks",
                  "default_model": "accounts/fireworks/models/llama-v3p1-70b-instruct"},
    "cerebras": {"base_url": "https://api.cerebras.ai/v1", "key_env": "CEREBRAS_API_KEY",
                 "label": "Cerebras", "default_model": "llama3.1-8b"},
    "huggingface": {"base_url": "https://router.huggingface.co/v1",
                    "key_env": "HF_TOKEN", "label": "Hugging Face",
                    "default_model": "meta-llama/Llama-3.1-8B-Instruct"},
    "moonshot": {"base_url": "https://api.moonshot.ai/v1", "key_env": "MOONSHOT_API_KEY",
                 "label": "Kimi / Moonshot", "default_model": "moonshot-v1-auto",
                 "supports_tools": True},
    "zai": {"base_url": "https://api.z.ai/api/coding/paas/v4", "key_env": "ZAI_API_KEY",
            "label": "Z.AI", "default_model": "glm-4.5"},
    "opencode": {"base_url": "https://opencode.ai/zen/v1", "key_env": "OPENCODE_API_KEY",
                 "label": "OpenCode Zen", "default_model": "gpt-5-nano"},
    "opencode-go": {"base_url": "https://opencode.ai/zen/go/v1", "key_env": "OPENCODE_API_KEY",
                    "label": "OpenCode Go", "default_model": "glm-5.3"},
    # ChatGPT Web via the local codex-web-http bridge: no API key (the bridge
    # drives an authenticated ChatGPT browser session); chat-only transport.
    "isyco-web": {"base_url": "http://127.0.0.1:8792/v1", "key_env": "ISYCO_WEB_API_KEY",
                  "label": "ISyCo Web (ChatGPT)", "key_required": False,
                  "default_model": "chatgpt-web/gpt-5.6-sol", "supports_tools": True},
    "mistral": {"base_url": "https://api.mistral.ai/v1", "key_env": "MISTRAL_API_KEY",
                "label": "Mistral", "default_model": "mistral-small-latest",
                "supports_tools": True},
    "google": {"base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
               "key_env": "GEMINI_API_KEY", "label": "Google AI Studio",
               "default_model": "gemini-2.5-flash"},
    "vercel": {"base_url": "https://ai-gateway.vercel.sh/v1", "key_env": "AI_GATEWAY_API_KEY",
               "label": "Vercel AI Gateway", "default_model": "openai/gpt-4o-mini"},
    "alibaba": {"base_url": "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
                "key_env": "DASHSCOPE_API_KEY", "label": "Qwen / DashScope",
                "default_model": "qwen-plus"},
    "venice": {"base_url": "https://api.venice.ai/api/v1", "key_env": "VENICE_API_KEY",
               "label": "Venice", "default_model": "llama-3.3-70b"},
    "scaleway": {"base_url": "https://api.scaleway.ai/v1", "key_env": "SCALEWAY_API_KEY",
                 "label": "Scaleway", "default_model": "llama-3.1-8b-instruct"},
    "deepinfra": {"base_url": "https://api.deepinfra.com/v1/openai",
                  "key_env": "DEEPINFRA_API_KEY", "label": "DeepInfra",
                  "default_model": "meta-llama/Meta-Llama-3.1-8B-Instruct"},
    "spur": {"base_url": "https://ai.spuric.com/v1", "key_env": "SPUR_API_KEY",
             "label": "SPUR Compute", "default_model": "spur-glm-5-3",
             "supports_tools": True},
    "adaption": {"base_url": "https://api.prod.adaptionlabs.ai/api/v1",
                 "key_env": "ADAPTION_API_KEY", "label": "Adaption",
                 "default_model": "deepseek-v4-flash",
                 "default_max_tokens": 16384,
                 "merge_system_messages": True,
                 "supports_tools": True},
}


# Where a person creates the API key for a provider, shown in the key dialog.
# Display text only: ISyCode never fetches these pages. Where a console moves
# its key page around, the link is the console and the note names the section.
KEY_PAGES: dict[str, str] = {
    "openai": "https://platform.openai.com/api-keys",
    "nvidia": "https://build.nvidia.com/settings/api-keys",
    "nebius": "https://tokenfactory.nebius.com",
    "groq": "https://console.groq.com/keys",
    "openrouter": "https://openrouter.ai/settings/keys",
    "anthropic": "https://console.anthropic.com/settings/keys",
    "xai": "https://console.x.ai",
    "deepseek": "https://platform.deepseek.com/api_keys",
    "fireworks": "https://fireworks.ai/account/api-keys",
    "cerebras": "https://cloud.cerebras.ai",
    "huggingface": "https://huggingface.co/settings/tokens",
    "moonshot": "https://platform.moonshot.ai/console/api-keys",
    "zai": "https://z.ai/manage-apikey/apikey-list",
    "opencode": "https://opencode.ai/auth",
    "opencode-go": "https://opencode.ai/auth",
    "mistral": "https://console.mistral.ai/api-keys",
    "google": "https://aistudio.google.com/apikey",
    "vercel": "https://vercel.com/docs/ai-gateway/authentication-and-byok/api-keys",
    "alibaba": "https://modelstudio.console.alibabacloud.com",
    "venice": "https://venice.ai/settings/api",
    "scaleway": "https://console.scaleway.com/iam/api-keys",
    "deepinfra": "https://deepinfra.com/dash/api_keys",
    "spur": "https://ai.spuric.com/account#api",
    "adaption": "https://docs.adaptionlabs.ai",
}

# One extra line for providers whose key page or key type needs a word.
# Values are English msgids; the dialog translates them.
KEY_NOTES: dict[str, str] = {
    "nvidia": "Sign in, then Settings → API Keys (or Get API Key on any model). Keys start with nvapi-.",
    "nebius": "Open API keys in the Token Factory console and create a key.",
    "cerebras": "Open API Keys in the Cerebras Cloud console and create a key.",
    "huggingface": "Create an access token with permission to call Inference Providers.",
    "zai": "This preset uses the GLM coding endpoint: use a Coding Plan key.",
    "opencode-go": "OpenCode Go needs an active Go subscription on the same account.",
    "vercel": "Create the key under AI Gateway → API Keys in your Vercel dashboard.",
    "alibaba": "Open API-KEY management in Model Studio and create a pay-as-you-go key.",
    "spur": "Create an API key under API & Usage in SPUR Compute Console. Keys start with sk-spur-.",
    "adaption": "Create an API key in the Adaption Labs console.",
}


# Provider screen, in the order it is painted. A key that is absent from PRESETS
# is listed only: selecting it does not send traffic.
# group, key, label, blurb
PROVIDER_SCREEN: tuple[tuple[str, str, str, str], ...] = (
    ("popular", "nvidia", "NVIDIA NIM", "Nemotron via NVIDIA NIM"),
    ("popular", "openai", "OpenAI", "API key or ChatGPT subscription"),
    ("popular", "anthropic", "Anthropic", "Claude models via API key"),
    ("popular", "claude", "Claude subscription", "Claude Pro/Max sign-in through an OS-protected Claude Code CLI"),
    ("popular", "opencode", "OpenCode Zen", "OpenCode catalog, OpenAI-compatible"),
    ("popular", "opencode-go", "OpenCode Go", "OpenCode Go endpoint"),
    ("popular", "isyco-web", "ISyCo Web (ChatGPT)", "ChatGPT Web via the local bridge on 127.0.0.1:8792"),
    ("popular", "xai", "xAI Grok", "API key or Grok sign-in"),
    ("popular", "google", "Google AI Studio", "Gemini, OpenAI-compatible endpoint"),
    ("popular", "antigravity", "Google Antigravity", "Google OAuth subscription · Gemini & plan models"),
    ("popular", "openrouter", "OpenRouter", "One key, many models"),
    ("providers", "groq", "Groq", "Fast OpenAI-compatible inference"),
    ("providers", "deepseek", "DeepSeek", "Direct API"),
    ("providers", "fireworks", "Fireworks", "Fireworks inference API"),
    ("providers", "cerebras", "Cerebras", "OpenAI-compatible inference"),
    ("providers", "mistral", "Mistral", "Direct API"),
    ("providers", "moonshot", "Kimi / Moonshot", "Moonshot OpenAI-compatible API"),
    ("providers", "zai", "Z.AI", "GLM coding endpoint"),
    ("providers", "alibaba", "Qwen / DashScope", "Alibaba compatible-mode API"),
    ("providers", "huggingface", "Hugging Face", "Router, OpenAI-compatible"),
    ("providers", "deepinfra", "DeepInfra", "OpenAI-compatible catalog"),
    ("providers", "vercel", "Vercel AI Gateway", "AI Gateway endpoint"),
    ("providers", "venice", "Venice", "OpenAI-compatible API"),
    ("providers", "scaleway", "Scaleway", "Scaleway Generative APIs"),
    ("providers", "nebius", "Nebius Token Factory", "Token Factory, OpenAI-compatible"),
    ("providers", "spur", "SPUR Compute", "GLM-5.3 & open models, OpenAI-compatible"),
    ("providers", "adaption", "Adaption", "DeepSeek V4 Flash, GLM-5.3 Flash & Qwen, OpenAI-compatible"),
    ("providers", "ollama", "Ollama", "Local server"),
    ("providers", "lmstudio", "LM Studio", "Local server on 127.0.0.1:1234"),
    ("providers", "llamacpp", "llama.cpp", "Local server on 127.0.0.1:8080"),
    ("popular", "custom-openai", "OpenAI API compatible",
     "Any OpenAI-compatible endpoint · name, URL and API key"),
)

# Menu kind for the OpenAI-compatible entry above; it opens the custom
# provider dialog instead of selecting a preset.
CUSTOM_PROVIDER_MENU_KEY = "custom-openai"
CUSTOM_PROVIDER_PREFIX = "custom-"


# Models pinned to the top of the model picker. They are matched against the
# provider's live catalog (never invented): a pattern with no match is reported
# as missing from the account catalog.
FEATURED_MODELS: tuple[tuple[str, str], ...] = (
    ("GLM 5.3 Flash", r"glm[-_. ]?5[._]3(?![0-9]).*flash"),
    ("GLM 5.3", r"glm[-_. ]?5[._]3(?![0-9])(?!.*flash)"),
    ("Kimi K3.1 Pro", r"kimi[-_. ]?k3[._]1(?![0-9])"),
    ("Kimi K3", r"kimi[-_. ]?k3(?![0-9._])"),
    ("DeepSeek V4.1 Flash", r"deepseek[-_. ]?v4[._]1(?![0-9]).*flash"),
)


def provider_base_url(name: str, base_url: str | None = None) -> str:
    """Resolve the transport endpoint without credentials or workspace grants."""
    preset = PRESETS[name]
    return (base_url or os.environ.get("ISYCODE_BASE_URL")
            or os.environ.get("ISYMOTRON_BASE_URL")
            or (os.environ.get("OLLAMA_HOST", "").rstrip("/") + "/v1"
                if name == "ollama" and os.environ.get("OLLAMA_HOST")
                else preset["base_url"])).rstrip("/")


def featured_models(catalog: list[str]) -> list[tuple[str, str | None]]:
    """(label, matching model id or None) for each featured model, in order."""
    import re

    result = []
    for label, pattern in FEATURED_MODELS:
        matcher = re.compile(pattern, re.IGNORECASE)
        found = sorted((model for model in catalog if matcher.search(model)), key=len)
        result.append((label, found[0] if found else None))
    return result


def _preferences_path():
    from isycode.workspace_setup import ensure_state_root
    from isycode.platform_storage import storage
    directory = ensure_state_root() / "preferences"
    try:
        storage.ensure_directory(directory, repair=True)
    except ValueError as exc:
        raise OSError('ISyCode preferences directory is unsafe') from exc
    return directory / "provider.json"


def _load_preferences() -> dict[str, Any]:
    path = _preferences_path()
    try:
        info = path.lstat()
    except FileNotFoundError:
        return {"version": 1, "provider": "", "models": {}, "slots": {}, "model_metadata": {}}
    from isycode.platform_storage import storage
    if not stat.S_ISREG(info.st_mode) or info.st_size > 64 * 1024 or not storage.private(path):
        return {"version": 1, "provider": "", "models": {}, "slots": {}, "model_metadata": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return {"version": 1, "provider": "", "models": {}, "slots": {}, "model_metadata": {}}
    if (not isinstance(data, dict) or data.get("version") != 1
            or not isinstance(data.get("provider"), str)
            or not isinstance(data.get("models"), dict)):
        return {"version": 1, "provider": "", "models": {}, "slots": {}, "model_metadata": {}}
    slots = data.get("slots", {})
    if not isinstance(slots, dict):
        slots = {}
    data["slots"] = slots
    metadata = data.get("model_metadata", {})
    data["model_metadata"] = metadata if isinstance(metadata, dict) else {}
    return data


def model_context_limit(provider: str, model: str) -> tuple[int | None, str]:
    """Return a validated model window and its provenance (live-catalog, user-config, or observed-limit)."""
    provider_rows = _load_preferences()["model_metadata"].get(provider, {})
    entry = provider_rows.get(model) if isinstance(provider_rows, dict) else None
    if isinstance(entry, dict):
        limit = entry.get("context_window")
        if type(limit) is int and 0 < limit <= 10**9:
            source = entry.get("context_source")
            return limit, source if source in {"live-catalog", "user-config", "observed-limit"} else "live-catalog"
    return None, "unknown"


def _extract_catalog_context(entry: dict[str, Any]) -> int | None:
    """Prefer concrete runtime caps (max_model_len / n_ctx) over optimistic advertised context_length."""
    candidates = []
    for key in ("max_model_len", "n_ctx", "context_length", "contextWindow", "context_window", "max_input_tokens"):
        raw = entry.get(key)
        if type(raw) is int and 0 < raw <= 10**9:
            candidates.append(raw)
    return min(candidates) if candidates else None


def record_model_metadata(provider: str, model: str, entry: dict[str, Any]) -> None:
    """Persist bounded public model metadata outside the workspace; never store credentials.

    Never overwrites an explicit ``user-config`` override or a tighter ``observed-limit``
    learned from an inference engine's own rejection.
    """
    if provider not in PRESETS or not isinstance(model, str) or not model or len(model) > 256:
        return
    raw = _extract_catalog_context(entry)
    if raw is None:
        return
    data = _load_preferences()
    models = data["model_metadata"].setdefault(provider, {})
    if not isinstance(models, dict):
        models = {}
        data["model_metadata"][provider] = models
    existing = models.get(model)
    if isinstance(existing, dict):
        existing_source = existing.get("context_source")
        existing_window = existing.get("context_window")
        if existing_source == "user-config" and type(existing_window) is int and existing_window > 0:
            return
        if (existing_source == "observed-limit" and type(existing_window) is int
                and 0 < existing_window <= raw):
            return
    if model not in models and sum(len(rows) for rows in data["model_metadata"].values()
                                   if isinstance(rows, dict)) >= 512:
        return
    models[model] = {"context_window": raw, "context_source": "live-catalog"}
    _write_preferences(data)


def record_observed_context_limit(provider: str, model: str, limit: int) -> int | None:
    """Persist an explicit context limit reported by the inference engine.

    Only called when the backend states a concrete numeric ceiling (never for ambiguous
    errors or transient failures). Caps existing higher catalog limits and never raises
    a tighter ``user-config`` limit.
    """
    if (provider not in PRESETS or not isinstance(model, str) or not model or len(model) > 256
            or type(limit) is not int or not 1_024 <= limit <= 10_000_000):
        return None
    data = _load_preferences()
    models = data["model_metadata"].setdefault(provider, {})
    if not isinstance(models, dict):
        models = {}
        data["model_metadata"][provider] = models
    existing = models.get(model)
    if isinstance(existing, dict):
        existing_source = existing.get("context_source")
        existing_window = existing.get("context_window")
        if existing_source == "user-config" and type(existing_window) is int and 0 < existing_window <= limit:
            return existing_window
        if existing_source == "observed-limit" and type(existing_window) is int and 0 < existing_window <= limit:
            return existing_window
    if model not in models and sum(len(rows) for rows in data["model_metadata"].values()
                                   if isinstance(rows, dict)) >= 512:
        return None
    models[model] = {"context_window": limit, "context_source": "observed-limit"}
    _write_preferences(data)
    return limit


def heal_observed_context_limit(provider: str, model: str, measured_prompt_tokens: int) -> bool:
    """Remove a stale ``observed-limit`` when a successful response proves larger capacity."""
    if (provider not in PRESETS or not isinstance(model, str) or not model
            or type(measured_prompt_tokens) is not int or measured_prompt_tokens <= 0):
        return False
    data = _load_preferences()
    models = data["model_metadata"].get(provider)
    if not isinstance(models, dict):
        return False
    existing = models.get(model)
    if not isinstance(existing, dict) or existing.get("context_source") != "observed-limit":
        return False
    stored = existing.get("context_window")
    if type(stored) is not int or measured_prompt_tokens <= stored:
        return False
    models.pop(model, None)
    _write_preferences(data)
    return True


def _write_preferences(data: dict[str, Any]) -> None:
    from isycode.platform_storage import storage
    path = _preferences_path()
    if path.exists() and not storage.private(path):
        raise OSError('Existing provider preferences are unsafe')
    temporary = path.with_name(".provider-" + secrets.token_hex(8) + ".tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, 'O_BINARY', 0)
    fd = os.open(temporary, flags, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            storage.protect(temporary)
            json.dump(data, stream, ensure_ascii=False, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        storage.replace(temporary, path)
        storage.sync_directory(path.parent)
    finally:
        if temporary.exists():
            temporary.unlink()


def recent_models() -> list[dict[str, str]]:
    """Registered model identities; metadata only, never credentials or grants."""
    data = _load_preferences()
    candidates = data.get("recent_models", [])
    if not isinstance(candidates, list):
        candidates = []
    candidates = candidates + [{"provider": key, "model": value} for key, value in data["models"].items()]
    result = []
    for item in candidates:
        if (not isinstance(item, dict) or not isinstance(item.get("provider"), str) or item.get("provider") not in PRESETS
                or not isinstance(item.get("model"), str) or not item["model"].strip()
                or len(item["model"]) > 256 or any(ord(char) < 32 for char in item["model"])):
            continue
        identity = {"provider": item["provider"], "model": item["model"]}
        if identity not in result:
            result.append(identity)
    return result[:12]


def child_model_choices() -> list[dict[str, str]]:
    """Models the user can assign to a child. Metadata only; no network, no keys."""
    choices = list(recent_models())
    saved = _load_preferences().get("models", {})
    for name, preset in PRESETS.items():
        if provider_credential_state(name) == "missing":
            continue
        model = saved.get(name) if isinstance(saved.get(name), str) else ""
        if not str(model).strip():
            model = str(preset.get("default_model") or provider_default_model(name) or "")
        model = model.strip()
        if not model or len(model) > 256 or any(ord(char) < 32 for char in model):
            continue
        identity = {"provider": name, "model": model}
        if identity not in choices:
            choices.append(identity)
    return choices[:24]


def save_provider_selection(name: str, model: str) -> None:
    """Persist non-secret provider/model selection in private user state."""
    provider, selected_model = name.casefold(), model.strip()
    if provider not in PRESETS or not selected_model or len(selected_model) > 256:
        raise ValueError("provider selection is invalid")
    data = _load_preferences()
    models = {key: value for key, value in data["models"].items()
              if isinstance(key, str) and isinstance(value, str) and len(value) <= 256}
    models[provider] = selected_model
    identity = {"provider": provider, "model": selected_model}
    recent = [identity] + [item for item in recent_models() if item != identity]
    data = {"version": 1, "provider": provider, "models": models,
            "recent_models": recent[:12], "slots": data.get("slots", {}),
            "model_metadata": data.get("model_metadata", {}),
            "custom_models": data.get("custom_models", {}),
            "custom_providers": data.get("custom_providers", {})}
    _write_preferences(data)


CUSTOM_MODELS_PER_PROVIDER = 64
CUSTOM_MODELS_TOTAL = 128  # keeps provider.json far below its 64 KiB load limit


def _valid_model_id(model: Any) -> bool:
    return (isinstance(model, str) and bool(model.strip()) and len(model) <= 256
            and model == model.strip() and not any(ord(char) < 32 for char in model))


def custom_models(provider: str) -> list[str]:
    """Model IDs the user typed for this provider; metadata only, never verified."""
    rows = _load_preferences().get("custom_models", {})
    items = rows.get(provider, []) if isinstance(rows, dict) else []
    if not isinstance(items, list):
        return []
    return list(dict.fromkeys(item for item in items if _valid_model_id(item)))[:CUSTOM_MODELS_PER_PROVIDER]


def add_custom_model(provider: str, model: str) -> str:
    """Remember a typed model ID for one provider. No network call, no key load."""
    provider, model = provider.casefold(), model.strip()
    if provider not in PRESETS or not _valid_model_id(model):
        raise ValueError("model id is invalid")
    data = _load_preferences()
    rows = data.get("custom_models", {})
    rows = {key: value for key, value in rows.items()
            if key in PRESETS and isinstance(value, list)} if isinstance(rows, dict) else {}
    existing = [item for item in custom_models(provider) if item != model]
    total = sum(len(value) for key, value in rows.items() if key != provider) + len(existing)
    if len(existing) >= CUSTOM_MODELS_PER_PROVIDER or total >= CUSTOM_MODELS_TOTAL:
        raise ValueError("too many custom model ids")
    rows[provider] = existing + [model]
    data["custom_models"] = rows
    _write_preferences(data)
    return model


MODEL_SLOTS = ("small", "gus")


CUSTOM_PROVIDERS_MAX = 32
CUSTOM_PROVIDER_PREFIX = "custom-"
_CUSTOM_PROVIDERS_HYDRATED = False


def _valid_base_url(url: Any) -> bool:
    """Accept only explicit http(s) endpoints; the transport adds the paths."""
    if not isinstance(url, str):
        return False
    candidate = url.strip()
    if not candidate or len(candidate) > 512 or any(ord(char) < 32 for char in candidate):
        return False
    parsed = urllib.parse.urlsplit(candidate)
    return parsed.scheme in {"http", "https"} and bool(parsed.hostname) and not (parsed.username or parsed.password or parsed.query or parsed.fragment)


def custom_providers() -> dict[str, dict[str, str]]:
    """Registered OpenAI-compatible endpoints: {key: {label, base_url}}."""
    rows = _load_preferences().get("custom_providers", {})
    if not isinstance(rows, dict):
        return {}
    clean: dict[str, dict[str, str]] = {}
    for key, entry in rows.items():
        if (isinstance(key, str) and key.startswith(CUSTOM_PROVIDER_PREFIX)
                and key != CUSTOM_PROVIDER_MENU_KEY
                and isinstance(entry, dict) and isinstance(entry.get("label"), str)
                and entry["label"].strip() and _valid_base_url(entry.get("base_url"))):
            clean[key] = {"label": entry["label"].strip()[:64], "base_url": entry["base_url"].strip()}
    return clean


def _preset_for_custom(entry: dict[str, str]) -> dict[str, Any]:
    return {"base_url": entry["base_url"], "key_env": "", "label": entry["label"],
            "supports_tools": True, "custom": True}


def _hydrate_custom_providers() -> None:
    """Re-register saved custom endpoints into PRESETS on first use."""
    global _CUSTOM_PROVIDERS_HYDRATED
    if _CUSTOM_PROVIDERS_HYDRATED:
        return
    _CUSTOM_PROVIDERS_HYDRATED = True
    try:
        for key, entry in custom_providers().items():
            PRESETS[key] = _preset_for_custom(entry)
    except Exception:  # noqa: BLE001 - preferences are optional and validated later
        pass


def _slugify(label: str) -> str:
    cleaned = "".join(char if char.isalnum() else "-" for char in label.casefold())
    return "-".join(part for part in cleaned.split("-") if part)[:32] or "endpoint"


def register_custom_provider(label: str, base_url: str) -> str:
    """Persist a user-typed OpenAI-compatible endpoint and register it live.

    The label becomes the menu entry; the base URL becomes the transport
    endpoint. Returns the new provider key. No network call and no key
    handling happen here.
    """
    name = label.strip()
    if not name or len(name) > 64 or any(ord(char) < 32 for char in name):
        raise ValueError("provider name is invalid")
    if not _valid_base_url(base_url):
        raise ValueError("base URL is invalid")
    parsed = urllib.parse.urlsplit(base_url.strip())
    if (parsed.scheme == "http"
            and not cleartext_loopback_host(parsed.hostname or "")):
        raise ValueError("remote base URLs must use https")
    data = _load_preferences()
    rows = {key: value for key, value in data.get("custom_providers", {}).items()
            if isinstance(key, str) and isinstance(value, dict)}
    if len(rows) >= CUSTOM_PROVIDERS_MAX and not any(
            isinstance(value.get("label"), str) and value["label"].strip() == name
            for value in rows.values()):
        raise ValueError("too many custom providers")
    for key, entry in rows.items():
        if (isinstance(entry, dict) and entry.get("label") == name
                and entry.get("base_url") == base_url.strip()):
            PRESETS[key] = _preset_for_custom({"label": name, "base_url": base_url.strip()})
            return key
    base = CUSTOM_PROVIDER_PREFIX + _slugify(name)
    if base == CUSTOM_PROVIDER_MENU_KEY:
        base = CUSTOM_PROVIDER_PREFIX + "endpoint"
    key = base
    suffix = 2
    while key in PRESETS or key == CUSTOM_PROVIDER_MENU_KEY or (key in rows and rows[key].get("base_url") != base_url.strip()):
        key = f"{base}-{suffix}"
        suffix += 1
        if suffix > 99:
            raise ValueError("provider name is already in use")
    rows[key] = {"label": name, "base_url": base_url.strip()}
    data["custom_providers"] = rows
    _write_preferences(data)
    PRESETS[key] = _preset_for_custom(rows[key])
    return key


def remove_custom_provider(key: str) -> str:
    """Forget one registered custom endpoint; its saved key stays in the vault."""
    data = _load_preferences()
    rows = data.get("custom_providers", {})
    if not isinstance(rows, dict) or key not in rows:
        raise ValueError("unknown custom provider")
    rows.pop(key, None)
    data["custom_providers"] = rows
    _write_preferences(data)
    PRESETS.pop(key, None)
    return key





def model_slot(slot: str) -> dict[str, str] | None:
    """Return one optional model role; slots carry metadata, never authority."""
    if slot not in MODEL_SLOTS:
        return None
    item = _load_preferences().get("slots", {}).get(slot)
    if (not isinstance(item, dict) or set(item) != {"provider", "model"}
            or item.get("provider") not in PRESETS
            or not isinstance(item.get("model"), str)
            or not 1 <= len(item["model"]) <= 256
            or any(ord(char) < 32 for char in item["model"])):
        return None
    return {"provider": item["provider"], "model": item["model"]}


def save_model_slot(slot: str, provider: str, model: str) -> None:
    """Persist a bounded non-secret model role in the same private preferences file."""
    provider = provider.casefold()
    model = model.strip()
    if slot not in MODEL_SLOTS:
        raise ValueError("unknown model slot")
    if (provider not in PRESETS or not model or len(model) > 256
            or any(ord(char) < 32 for char in model)):
        raise ValueError("model slot selection is invalid")
    data = _load_preferences()
    slots = dict(data.get("slots", {}))
    slots[slot] = {"provider": provider, "model": model}
    data["slots"] = slots
    _write_preferences(data)


class _RejectRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Do not forward provider authorization headers to a redirect target."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class ProviderError(RuntimeError):
    def __init__(self, message: str, status: int | None = None, body: str = "",
                 attempts: int = 1, transport: bool = False):
        super().__init__(message)
        self.status = status
        self.body = body
        self.attempts = attempts
        self.transport = transport


def selected_provider_name() -> str:
    _hydrate_custom_providers()
    explicit = os.environ.get("ISYCODE_PROVIDER", "").strip()
    if explicit:
        return explicit.casefold()
    try:
        saved = _load_preferences().get("provider", "")
        if saved in PRESETS:
            return saved
    except (OSError, ValueError):
        pass
    return os.environ.get("ISYMOTRON_PROVIDER", "nebius").casefold()


def selected_model_name() -> str:
    explicit = os.environ.get("ISYCODE_MODEL", "").strip()
    if explicit:
        return explicit
    try:
        saved = _load_preferences().get("models", {}).get(selected_provider_name(), "")
        if isinstance(saved, str):
            return saved
    except (AttributeError, OSError, ValueError):
        pass
    return os.environ.get("ISYMOTRON_MODEL", "")


def provider_supports_tools(name: str) -> bool:
    """Whether tool definitions are sent to this provider.

    Presets that declare `supports_tools` (the OpenAI-compatible endpoints,
    including Ollama, llama.cpp and LM Studio) are on: current Ollama does
    support tool calling. Only presets whose tool support depends on the
    specific model — OpenRouter, where the routed model decides — stay off
    unless the user opts in with ISYCODE_TOOL_CALLS=1, because a model
    without tool calling rejects the whole request.
    """
    preset = PRESETS.get(name, {})
    if preset.get("supports_tools"):
        return True
    return bool(preset) and os.environ.get("ISYCODE_TOOL_CALLS", "").strip() == "1"


def resolved_chat_model(provider_name: str | None = None) -> str:
    """Model a chat request should use for this provider.

    A saved selection wins over the catalog default. ``ISYCODE_MODEL`` and
    ``ISYMOTRON_MODEL`` apply only to the active provider, the same rule as
    ``selected_model_name``. Passing ``provider_default_model`` into
    ``Provider`` skips that saved selection because the NVIDIA default is
    always truthy.
    """
    name = (provider_name or selected_provider_name()).casefold()
    if name == selected_provider_name():
        saved = selected_model_name().strip()
    else:
        saved = ""
        try:
            value = _load_preferences().get("models", {}).get(name, "")
            if isinstance(value, str):
                saved = value.strip()
        except (AttributeError, OSError, ValueError):
            saved = ""
    if saved:
        return saved
    preset = PRESETS.get(name, {})
    return (provider_default_model(name)
            or str(preset.get("default_model") or "")
            or DEFAULT_MODEL)


# Keys typed for this run when no OS keyring can hold them. Process memory only:
# never written to disk or exported to the environment, so child processes do
# not inherit them, and gone when ISyCode exits. Same trust as an exported
# variable, which the provider already accepts.
_SESSION_KEYS: dict[str, str] = {}


def use_session_key(name: str, secret: str) -> None:
    """Keep a provider key in memory for this run only."""
    if name not in PRESETS or not secret.strip():
        raise ValueError("unknown provider or empty key")
    _SESSION_KEYS[name] = secret.strip()


def load_provider_key(name: str) -> str:
    """Prefer a named ISyCode key; keep environment/legacy stores as fallback."""
    if name in {"chatgpt", "antigravity", "claude"}:
        return ""
    if name in _SESSION_KEYS:
        return _SESSION_KEYS[name]
    if name == "xai":
        from isycode.grok_session import access_token, xai_auth_mode
        if xai_auth_mode() == "session":
            return access_token()
    from isycode.credentials import read_saved_secret

    # Saved keys are read only through the registered reader (Security mode:
    # one Authority/Sentinel decision and receipt per read). Environment and
    # legacy provider stores remain supported without logging keys.
    value = read_saved_secret(name, "provider.request")
    return value or load_api_key(name)


def provider_key_envs(name: str) -> tuple[str, ...]:
    """Return the primary env var and any accepted aliases for a provider."""
    preset = PRESETS.get(name.casefold(), {})
    primary = str(preset.get("key_env") or "").strip()
    aliases = tuple(
        str(alias).strip()
        for alias in preset.get("key_env_aliases", ())
        if str(alias).strip() and str(alias).strip() != primary
    )
    return (primary, *aliases) if primary else aliases


def provider_credential_state(name: str) -> str:
    """Return key presence for the selector without exposing the key value."""
    _hydrate_custom_providers()
    provider = name.casefold()
    preset = PRESETS.get(provider)
    if preset is None:
        return "unavailable"
    if preset.get("api") in {"codex", "antigravity", "claude-code"}:
        return "subscription"
    if provider == "xai":
        from isycode.grok_session import status as grok_status, xai_auth_mode
        if xai_auth_mode() == "session" and grok_status() == "signed-in":
            return "signed-in"
    if not preset.get("key_required", True):
        return "optional"
    active = selected_provider_name()
    if any(os.environ.get(env_name, "").strip() for env_name in provider_key_envs(provider)):
        return "environment"
    if provider == active and os.environ.get("ISYMOTRON_API_KEY", "").strip():
        return "environment"
    if provider in _SESSION_KEYS:
        return "session"
    vault_error = False
    try:
        from isycode.credentials import CredentialVault, CredentialVaultError, saved_secret_exists
        try:
            CredentialVault()
        except CredentialVaultError:
            vault_error = True
        else:
            # Presence comes from metadata; showing "saved" never reads the secret.
            if saved_secret_exists(provider):
                return "saved"
    except Exception:
        vault_error = True
    # Preserve explicit env/legacy-store migrations while keeping the new
    # ISyCode vault as the first-party source of truth for newly saved keys.
    legacy = credential_state(provider)
    if legacy != "missing":
        return legacy
    return "unavailable" if vault_error else "missing"


class Provider:
    """Metadata and model discovery for an OpenAI chat-completions endpoint."""

    def __init__(self, name: str | None = None, model: str | None = None,
                 base_url: str | None = None, api_key: str | None = None,
                 timeout_s: float = 60.0):
        self.name = (name or selected_provider_name()).casefold()
        _hydrate_custom_providers()
        preset = PRESETS.get(self.name)
        if preset is None:
            raise ProviderError(f"unknown provider {self.name!r}")
        self.label = preset["label"]
        self.base_url = provider_base_url(self.name, base_url)
        if (self.name == "xai" and base_url is None
                and not os.environ.get("ISYCODE_BASE_URL")
                and not os.environ.get("ISYMOTRON_BASE_URL")):
            from isycode.grok_session import session_transport
            session_url = session_transport()
            if session_url:
                self.base_url = session_url
        self.model = (model or selected_model_name()
                      or provider_default_model(self.name)
                      or preset.get("default_model") or DEFAULT_MODEL)
        self.connector_identity = None
        if preset.get("api") == "codex":
            from isycode.provider_auth import CHATGPT_ENDPOINT, connector_identity
            try:
                self.connector_identity = connector_identity()
            except (ValueError, OSError) as exc:
                raise ProviderError("An OS-protected Codex CLI installation is required for ChatGPT subscription login") from exc
            self.base_url = CHATGPT_ENDPOINT
        elif preset.get("api") == "antigravity":
            from isycode.provider_auth import ANTIGRAVITY_ENDPOINT, antigravity_identity
            try:
                self.connector_identity = antigravity_identity()
            except (ValueError, OSError) as exc:
                raise ProviderError("An OS-protected Antigravity CLI (agy) installation is required for OAuth login") from exc
            self.base_url = ANTIGRAVITY_ENDPOINT
        elif preset.get("api") == "claude-code":
            from isycode.provider_auth import CLAUDE_ENDPOINT, claude_identity
            try:
                self.connector_identity = claude_identity()
            except (ValueError, OSError) as exc:
                raise ProviderError("An OS-protected Claude Code CLI installation is required for subscription login") from exc
            self.base_url = CLAUDE_ENDPOINT
        self.key_env = preset["key_env"]
        self.key_required = preset.get("key_required", True)
        self.supports_tools = provider_supports_tools(self.name)
        self.api_key = "" if preset.get("api") in {"codex", "antigravity", "claude-code"} else (api_key if api_key is not None else load_provider_key(self.name))
        self.token_limit_field = preset.get("token_limit_field", "max_tokens")
        from isycode.reasoning_options import effective_reasoning
        self.reasoning_effort = effective_reasoning(self.name, self.model, preset.get("reasoning_effort"))
        self.temperature_supported = not (
            self.name == "openai" and self.reasoning_effort not in (None, "none")
        )
        self.timeout_s = max(1.0, min(float(timeout_s), 180.0))
        parsed_base = urllib.parse.urlsplit(self.base_url)
        if (self.api_key and parsed_base.scheme == "http"
                and not cleartext_loopback_host(parsed_base.hostname or "")):
            raise ProviderError("refusing to send an API key over plain HTTP to a remote host")

    def configured(self) -> bool:
        return bool(self.api_key) or not self.key_required

    def models(self) -> list[str]:
        if PRESETS[self.name].get("api") == "codex":
            import asyncio
            from isycode.codex_connector import CodexConnector
            async def catalog():
                async with CodexConnector(
                        self.connector_identity["executable"],
                        Path(self.connector_identity["home"]),
                        executable_sha256=self.connector_identity["executable_sha256"]) as connector:
                    return await connector.models()
            return asyncio.run(catalog())
        if PRESETS[self.name].get("api") == "antigravity":
            import asyncio
            from isycode.antigravity_connector import AntigravityConnector
            async def catalog():
                async with AntigravityConnector(
                        self.connector_identity["executable"],
                        Path(self.connector_identity["home"]),
                        executable_sha256=self.connector_identity["executable_sha256"]) as connector:
                    return await connector.models()
            return asyncio.run(catalog())
        if PRESETS[self.name].get("api") == "claude-code":
            from isycode.claude_connector import CLAUDE_MODELS
            return list(CLAUDE_MODELS)
        if not self.configured():
            raise ProviderError(f"no credential configured for {self.name}")
        from isycode.egress import EgressDenied, open_reviewed, review_destination
        try:
            reviewed = review_destination(self.base_url)
        except EgressDenied as exc:
            raise ProviderError(str(exc), transport=True) from exc
        if PRESETS[self.name].get("api") == "anthropic":
            from isycode.anthropic_provider import list_models

            return list_models(self.api_key, self.base_url)
        request = urllib.request.Request(
            self.base_url + "/models", headers=self._headers(), method="GET")
        try:
            opener = open_reviewed(reviewed, _RejectRedirectHandler())
            with opener.open(request, timeout=self.timeout_s) as response:
                resp_headers = getattr(response, "headers", None)
                if resp_headers is not None:
                    try:
                        from isycode.provider_quotas import record_http_rate_limits
                        record_http_rate_limits(self.name, dict(resp_headers.items()))
                    except Exception:
                        pass
                payload = json.loads(response.read(2_000_001))
        except urllib.error.HTTPError as exc:
            raise ProviderError("provider model catalog request failed", exc.code) from exc
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            raise ProviderError("provider model catalog is unavailable", transport=True) from exc
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            raise ProviderError("provider returned an invalid model catalog")
        from isycode.reasoning_options import record_catalog
        from isycode.providers import record_model_metadata
        for item in payload["data"]:
            if isinstance(item, dict) and isinstance(item.get("id"), str):
                record_catalog(self.name, item["id"], item)
                record_model_metadata(self.name, item["id"], item)
                from isycode.image_attachments import record_image_capability
                record_image_capability(self.name, item["id"], item)
        return sorted(item["id"] for item in payload["data"]
                      if isinstance(item, dict) and isinstance(item.get("id"), str))

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        if self.name == "xai":
            from isycode.grok_session import SESSION_HOST, session_headers
            if (urllib.parse.urlsplit(self.base_url).hostname or "").casefold() == SESSION_HOST:
                headers.update(session_headers())
        return headers


__all__ = ["DEFAULT_MODEL", "FEATURED_MODELS", "PRESETS", "PROVIDER_SCREEN",
           "Provider", "ProviderError", "featured_models",
           "load_provider_key", "model_context_limit", "provider_credential_state",
           "record_model_metadata",
           "save_provider_selection", "selected_model_name", "selected_provider_name"]
