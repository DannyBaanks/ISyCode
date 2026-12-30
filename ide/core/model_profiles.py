"""Fichas por modelo: valores editables con origen y fuente, sin dígitos inventados.

Cada campo guarda valor, origen (manual|proveedor|default), fecha y, si vino
de un fetch, URL y fragmento citado. Un dígito propuesto por extracción que
no aparezca literal en el texto traído NO se guarda: fail-closed.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

import httpx

from core.efforts import valid_level
from core.ide_state import atomic_write, state_home, state_lock
from core.model_facts import facts_of

FIELDS = ("context_window", "max_tokens", "temperature", "reasoning_effort",
          "price_input", "price_output", "supports_tools", "supports_vision",
          "supports_stream")
INT_FIELDS = {"context_window", "max_tokens"}
FLOAT_FIELDS = {"temperature", "price_input", "price_output"}
BOOL_FIELDS = {"supports_tools", "supports_vision", "supports_stream"}
ORIGINS = {"manual", "proveedor", "default"}

# Páginas oficiales de docs/precios por preset; solo se fetchean estas.
DOCS_URLS = {
    "openai": "https://platform.openai.com/docs/models",
    "anthropic": "https://docs.anthropic.com/en/docs/about-claude/models",
    "google": "https://ai.google.dev/gemini-api/docs/models",
    "openrouter": "https://openrouter.ai/models",
    "groq": "https://console.groq.com/docs/models",
    "deepseek": "https://api-docs.deepseek.com/quick_start/pricing",
    "mistral": "https://docs.mistral.ai/getting-started/models/models_overview/",
    "nvidia": "https://build.nvidia.com/models",
    "spur": "https://ai.spuric.com",
    "adaption": "https://adaptionlabs.ai",
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def validate_field(field: str, value):
    if field not in FIELDS:
        raise ValueError(f"Campo desconocido: {field}")
    if field in INT_FIELDS:
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 10_000_000:
            raise ValueError(f"{field}: entero positivo")
    elif field in FLOAT_FIELDS:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
            raise ValueError(f"{field}: número >= 0")
        if field == "temperature" and value > 2:
            raise ValueError("temperature: entre 0 y 2")
        value = float(value)
    elif field in BOOL_FIELDS:
        if not isinstance(value, bool):
            raise ValueError(f"{field}: sí/no")
    elif field == "reasoning_effort":
        # The provider decides the words (core.efforts); only their shape is checked here.
        if value != "" and not valid_level(value):
            raise ValueError("reasoning_effort: una sola palabra, como la escribe el proveedor")
    return value


class ModelProfileStore:
    """Persistencia en state_home/model_profiles.json, clave proveedor::modelo."""

    def __init__(self, path: Path | None = None):
        self.path = Path(path or state_home() / "model_profiles.json")

    @staticmethod
    def _key(provider: str, model: str) -> str:
        return f"{provider}::{model}"

    def load(self) -> dict:
        if not self.path.exists():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def get(self, provider: str, model: str) -> dict:
        entry = self.load().get(self._key(provider, model), {})
        return entry if isinstance(entry, dict) else {}

    def value(self, provider: str, model: str, field: str, default=None):
        cell = self.get(provider, model).get(field)
        return cell.get("value", default) if isinstance(cell, dict) else default

    def set_field(self, provider, model, field, value, origin="manual",
                  source_url="", fragment="") -> dict:
        if origin not in ORIGINS:
            raise ValueError(f"Origen no válido: {origin}")
        value = validate_field(field, value)
        cell = {"value": value, "origin": origin, "updated_at": _now()}
        if source_url:
            cell["source_url"] = source_url
        if fragment:
            cell["fragment"] = fragment[:300]
        with state_lock(self.path.with_suffix(".lock")):
            data = self.load()
            entry = data.setdefault(self._key(provider, model), {})
            current = entry.get(field)
            # Lo manual manda: un fetch nunca pisa edición del usuario.
            if origin == "proveedor" and isinstance(current, dict) and current.get("origin") == "manual":
                return current
            entry[field] = cell
            atomic_write(self.path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")
        return cell

    def clear_field(self, provider, model, field) -> None:
        """Back to the default: the field stops deciding anything."""
        with state_lock(self.path.with_suffix(".lock")):
            data = self.load()
            entry = data.get(self._key(provider, model))
            if isinstance(entry, dict) and entry.pop(field, None) is not None:
                atomic_write(self.path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")

    def apply_proposal(self, provider, model, proposal: dict, *, approved: bool) -> dict:
        """Aplica valores traídos solo con aprobación explícita del usuario."""
        if not approved:
            raise PermissionError("Valores del proveedor sin aprobar: no se aplica nada")
        applied = {}
        for field, cell in proposal.items():
            if field not in FIELDS or not isinstance(cell, dict):
                continue
            applied[field] = self.set_field(
                provider, model, field, cell["value"], origin="proveedor",
                source_url=cell.get("source_url", ""), fragment=cell.get("fragment", ""))
        return applied

    def effective_limits(self, provider: str, model: str) -> dict:
        """Lo que el agente/contador deben usar; None = sin ficha, usa default."""
        return {f: self.value(provider, model, f) for f in
                ("context_window", "max_tokens", "temperature", "reasoning_effort",
                 "price_input", "price_output", "supports_tools")}


def _digits_present(value, text: str) -> bool:
    """El dígito debe aparecer literal en el texto traído (con o sin comas)."""
    plain = str(value).rstrip("0").rstrip(".") if isinstance(value, float) else str(value)
    variants = {str(value), plain, f"{value:,}" if isinstance(value, int) else plain}
    return any(v and v in text for v in variants)


def validate_extraction(proposed: dict, fetched_text: str, source_url: str) -> dict:
    """Fail-closed: propuesta (de modelo externo o parser) contra texto traído.

    Devuelve solo campos cuyo dígito aparece literal en fetched_text, con cita.
    Lo demás se descarta como no confirmado, nunca se guarda.
    """
    out = {}
    for field, value in (proposed or {}).items():
        if field not in FIELDS:
            continue
        try:
            value = validate_field(field, value)
        except ValueError:
            continue
        if field in INT_FIELDS | FLOAT_FIELDS:
            if not _digits_present(value, fetched_text):
                continue
            idx = fetched_text.find(str(value))
            if idx < 0:
                idx = fetched_text.find(f"{value:,}") if isinstance(value, int) else -1
            fragment = fetched_text[max(0, idx - 80):idx + 80].strip() if idx >= 0 else ""
        else:
            fragment = ""
        out[field] = {"value": value, "origin": "proveedor",
                      "source_url": source_url, "fragment": fragment}
    return out


def parse_models_api(payload: dict, model: str, source_url: str) -> dict:
    """Extrae metadatos de GET /v1/models para un modelo, si el proveedor los da."""
    items = payload.get("data") or payload.get("models") or []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        item_id = item.get("id") or item.get("name") or ""
        if str(item_id).removeprefix("models/") != model:
            continue
        proposed = {}
        facts = facts_of(item)
        ctx, out = facts.get("context"), facts.get("output")
        if ctx:
            proposed["context_window"] = ctx
        # Some list the whole window as the output too: asking for all of it leaves no room for the prompt.
        if out and not (ctx and out >= ctx):
            proposed["max_tokens"] = out
        pricing = item.get("pricing") if isinstance(item.get("pricing"), dict) else {}
        for src, field in (("prompt", "price_input"), ("completion", "price_output")):
            raw = pricing.get(src)
            try:
                if raw is not None:
                    proposed[field] = float(raw) * 1_000_000  # por 1M tokens
            except (TypeError, ValueError):
                pass
        # La API es la fuente: el JSON respalda cada dígito. El precio por 1M
        # es derivado del precio crudo por token, citado tal cual vino.
        prices = {f: proposed.pop(f) for f in ("price_input", "price_output") if f in proposed}
        out = validate_extraction(proposed, json.dumps(item), source_url)
        for field, value in prices.items():
            out[field] = {"value": value, "origin": "proveedor", "source_url": source_url,
                          "fragment": json.dumps(pricing)[:300]}
        return out
    return {}


async def fetch_provider_values(config, key: str | None, *, docs_url: str = "",
                                extractor=None) -> dict:
    """Trae valores del proveedor sin alucinar.

    1) API oficial /models con la clave vía keyring (nunca se muestra).
    2) Si faltan dígitos, fetch a la página oficial de docs y extracción
       (extractor opcional = modelo externo sobre el texto traído), validada
       dígito a dígito contra el texto. Sin fuente, no hay valor.
    Devuelve propuesta para aprobación del usuario; no guarda nada.
    """
    endpoint = (config.endpoint or "").rstrip("/")
    for suffix in ("/chat/completions", "/messages"):
        if endpoint.endswith(suffix):
            endpoint = endpoint[:-len(suffix)]
    proposal: dict = {}
    headers = {"Accept": "application/json"}
    if key and getattr(config, "auth", "") != "none":
        if config.provider_type == "anthropic":
            headers.update({"x-api-key": key, "anthropic-version": "2023-06-01"})
        elif config.provider_type == "google":
            headers["x-goog-api-key"] = key
        else:
            headers["Authorization"] = f"Bearer {key}"
    async with httpx.AsyncClient(timeout=30, follow_redirects=False) as client:
        try:
            resp = await client.get(endpoint + "/models", headers=headers)
            if resp.status_code == 200:
                proposal.update(parse_models_api(resp.json(), config.model, endpoint + "/models"))
        except (httpx.HTTPError, ValueError):
            pass
        url = docs_url or DOCS_URLS.get(config.name) or DOCS_URLS.get(config.provider_type, "")
        if url and extractor is not None and len(proposal) < 2:
            try:
                page = await client.get(url, headers={"Accept": "text/html"})
                if page.status_code == 200:
                    text = re.sub(r"<[^>]+>", " ", page.text[:2_000_000])
                    proposed = await extractor(text, config.model)
                    for field, cell in validate_extraction(proposed, text, url).items():
                        proposal.setdefault(field, cell)
            except httpx.HTTPError:
                pass
    return proposal
