"""Provider metadata shared by desktop/TUI; clients are owned by individual turns."""

from __future__ import annotations

import copy
import ipaddress
import math
import re
from pathlib import Path
from urllib.parse import urlsplit

import yaml

from .base import ProviderConfig, BaseProvider, ProviderError
from .openai import OpenAIProvider
from .anthropic import AnthropicProvider
from .google import GoogleProvider
from .ollama import OllamaProvider
from .claude import ClaudeCodeProvider
from .subscription import SubscriptionProvider
from core.efforts import to_send
from core.subscriptions import ENDPOINTS as SUBSCRIPTION_ENDPOINTS
from ...secret_broker import SecretBroker
from ...ide_state import state_home, atomic_write, state_lock

PROVIDER_MAP = {
    "openai": OpenAIProvider, "openai-compatible": OpenAIProvider,
    "anthropic": AnthropicProvider, "google": GoogleProvider,
    "ollama": OllamaProvider, "nvidia": OpenAIProvider,
    "claude": ClaudeCodeProvider,
    **{kind: SubscriptionProvider for kind in SUBSCRIPTION_ENDPOINTS},
}
DEFAULT_ENDPOINTS = {
    **SUBSCRIPTION_ENDPOINTS,
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com/v1",
    "google": "https://generativelanguage.googleapis.com/v1beta",
    "ollama": "http://127.0.0.1:11434",
    "nvidia": "https://integrate.api.nvidia.com/v1",
    "claude": "https://api.anthropic.com",
}
# Compatibility suggestions only: discovery, not this table, reports availability.
DEFAULT_MODELS = {
    "openai": "gpt-4o", "anthropic": "claude-3-5-sonnet-20241022",
    "google": "gemini-1.5-pro", "ollama": "llama3.1",
    "nvidia": "meta/llama-3.3-70b-instruct", "claude": "claude-sonnet-4-5",
}


#: Fallos que agotan una key del banco: rechazada, sin permiso, sin saldo
#: o limite (429/TPM). Con encadenado se prueba la siguiente en silencio y
#: el error solo se manda cuando se acaban todas las keys.
KEY_ROTATE_KINDS = {"key", "access", "credit", "rate"}


class _TurnCredentials:
    """Snapshot de keys del turno: banco ordenado desde la activa.

    Rotar solo avanza dentro del snapshot; el estado agotada/activa se
    persiste via callback del registry (sin valores de key, solo slots).
    """

    def __init__(self, name, key, *, slots=None, chain=False, on_rotate=None):
        self._name = name
        self._slots = list(slots) if slots else ([(1, key)] if key else [])
        self._index = 0
        self._chain = bool(chain)
        self._on_rotate = on_rotate
        self.rotations = []  # recibo: [(slot_agotado, kind, slot_nuevo)]

    @property
    def bank_slots(self):
        return [slot for slot, _ in self._slots]

    @property
    def current_slot(self):
        return self._slots[self._index][0] if self._slots else None

    def get(self, name):
        if name != self._name or not self._slots:
            return None
        return self._slots[self._index][1]

    def rotate(self, kind):
        """Avanza a la siguiente key del banco; None si no hay o no encadena."""
        if not self._chain or kind not in KEY_ROTATE_KINDS:
            return None
        if not self._slots:
            return None
        if self._index + 1 >= len(self._slots):
            if self._on_rotate is not None:
                self._on_rotate(self._name, self.current_slot, kind, None)
            return None
        exhausted = self._slots[self._index][0]
        self._index += 1
        new_slot = self._slots[self._index][0]
        self.rotations.append((exhausted, kind, new_slot))
        if self._on_rotate is not None:
            try:
                self._on_rotate(self._name, exhausted, kind, new_slot)
            except Exception:
                pass  # persistir estado nunca rompe el turno
        return new_slot

    def bank_exhausted(self, kind):
        """True si encadena, el fallo agota keys y ya no queda siguiente:
        el error se manda ya, sin reconexion reusando la key agotada."""
        return bool(self._chain and kind in KEY_ROTATE_KINDS and self._slots
                    and self._index + 1 >= len(self._slots))

    def inject_into_headers(self, name, headers):
        key = self.get(name)
        if not key:
            raise ValueError("Configura una clave API para este provider.")
        return {**headers, "Authorization": f"Bearer {key}"}

    def clear(self):
        self._slots = []


def validate_config(name: str, config: dict) -> dict:
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", name):
        raise ValueError("Usa un nombre de 1–64 letras, números, punto, guion o guion bajo.")
    kind = config.get("provider")
    if kind not in PROVIDER_MAP:
        raise ValueError("Protocolo de provider no soportado.")
    model = config.get("model", "")
    if not isinstance(model, str) or not model.strip() or len(model) > 256 or any(ord(c) < 32 for c in model):
        raise ValueError("Introduce un identificador de modelo válido.")
    endpoint = config.get("endpoint") or DEFAULT_ENDPOINTS.get(kind, "")
    if not isinstance(endpoint, str) or len(endpoint) > 2048 or any(c.isspace() for c in endpoint):
        raise ValueError("Introduce un endpoint HTTP(S) válido.")
    parsed = urlsplit(endpoint)
    try:
        parsed.port
    except ValueError:
        raise ValueError("El puerto del endpoint no es válido.") from None
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("El endpoint debe ser HTTP(S), sin credenciales, query ni fragmento.")
    timeout = config.get("timeout", 30.0)
    maximum = config.get("max_tokens", 16384)
    if maximum == 4096:
        # 4096 was the old written default; reasoning models burn it all
        # thinking and die with PROVIDER_TOKEN_LIMIT before answering.
        maximum = 16384
    temperature = config.get("temperature", 0.7)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or not 1 <= timeout <= 600:
        raise ValueError("Timeout: entre 1 y 600 segundos.")
    if isinstance(maximum, bool) or not isinstance(maximum, int) or not 1 <= maximum <= 1_000_000:
        raise ValueError("El límite de salida debe ser un entero positivo.")
    if isinstance(temperature, bool) or not isinstance(temperature, (int, float)) or not math.isfinite(temperature) or not 0 <= temperature <= 2:
        raise ValueError("Temperatura: entre 0 y 2.")
    auth = config.get("auth", "subscription" if kind in SUBSCRIPTION_ENDPOINTS else "none" if kind == "ollama" else "api_key")
    if auth not in {"none", "api_key", "subscription"}:
        raise ValueError("Autenticación no soportada por este transporte.")
    if parsed.scheme == "http":
        # Plaintext never leaves this machine: only a literal loopback IP
        # (a local router holding its own local key, e.g. FreeLLMAPI).
        # "localhost" and remote HTTP stay rejected: keys require HTTPS.
        try:
            loopback = ipaddress.ip_address(parsed.hostname).is_loopback
        except ValueError:
            loopback = False
        if not loopback:
            raise ValueError("Los endpoints autenticados requieren HTTPS; HTTP solo se admite en una dirección IP de loopback literal.")
    if kind in SUBSCRIPTION_ENDPOINTS:
        if auth != "subscription" or endpoint.rstrip("/") != SUBSCRIPTION_ENDPOINTS[kind]:
            raise ValueError("La suscripción usa su conector y endpoint fijo; no admite claves API ni routing alternativo.")
    elif auth == "subscription":
        raise ValueError("Este protocolo no es un conector de suscripción.")
    if auth == "none" and kind not in {"ollama", "openai-compatible"}:
        raise ValueError("Este protocolo requiere una clave API.")
    key_chain = config.get("key_chain", False)
    if not isinstance(key_chain, bool):
        raise ValueError("Encadenar keys: si/no.")
    key_active = config.get("key_active", 1)
    if type(key_active) is not int or key_active not in (1, 2, 3):
        raise ValueError("Key activa: 1, 2 o 3.")
    raw_exhausted = config.get("key_exhausted", [])
    if not isinstance(raw_exhausted, (list, tuple)) or any(
            type(s) is not int or s not in (1, 2, 3) for s in raw_exhausted):
        raise ValueError("Keys agotadas: slots 1, 2 o 3.")
    key_exhausted = sorted(set(raw_exhausted))
    return {"provider": kind, "model": model.strip(), "endpoint": endpoint.rstrip("/"),
            "timeout": float(timeout), "max_tokens": maximum,
            "temperature": float(temperature), "auth": auth,
            "key_chain": key_chain, "key_active": key_active,
            "key_exhausted": key_exhausted}


class ProviderRegistry:
    def __init__(self, secret_broker: SecretBroker, config_path: Path | None = None):
        self.secret_broker = secret_broker
        self.config_path = Path(config_path or state_home() / "config.yaml")
        self._configs = {}
        self._document = {}
        self._load_config()

    def _load_config(self) -> None:
        try:
            data = yaml.safe_load(self.config_path.read_text(encoding="utf-8")) or {} if self.config_path.exists() else {}
        except (OSError, yaml.YAMLError):
            raise ValueError("No se pudo leer la configuración; no se modificó el archivo.") from None
        if not isinstance(data, dict) or not isinstance(data.get("providers", {}), dict):
            raise ValueError("La configuración de providers debe ser un mapa.")
        self._document = data
        self._configs = data.get("providers", {})

    def _save_config(self) -> None:
        self._document["providers"] = self._configs
        atomic_write(self.config_path, yaml.safe_dump(self._document, sort_keys=False))

    def add(self, name: str, provider_type: str, model: str, **kwargs) -> str:
        if provider_type in SUBSCRIPTION_ENDPOINTS and kwargs.get("api_key"):
            raise ValueError("No pegues claves API en un conector de suscripción.")
        config = validate_config(name, {"provider": provider_type, "model": model,
                                       **{k: v for k, v in kwargs.items()
                                          if k not in ("api_key", "api_keys")}})
        storage = None
        api_keys = kwargs.get("api_keys") or {}
        if kwargs.get("api_key"):
            api_keys = {1: kwargs["api_key"], **api_keys}
        for slot, value in api_keys.items():
            if value:
                storage = self.secret_broker.set_slot(name, int(slot), value)
                # Key recien guardada: deja de estar agotada.
                if int(slot) in config["key_exhausted"]:
                    config["key_exhausted"].remove(int(slot))
        with state_lock(self.config_path.with_suffix(".lock")):
            self._load_config()
            self._configs[name] = config
            self._save_config()
        return storage or self.secret_broker.storage_status(name)

    def remove(self, name: str) -> bool:
        with state_lock(self.config_path.with_suffix(".lock")):
            self._load_config()
            if name not in self._configs:
                return False
            self.secret_broker.remove(name)
            del self._configs[name]
            self._save_config()
            return True

    def list(self) -> dict[str, dict]:
        self._load_config()
        fields = {"provider", "model", "endpoint", "timeout", "max_tokens", "temperature", "auth", "key_chain", "key_active", "key_exhausted"}
        return {name: copy.deepcopy({k: v for k, v in cfg.items() if k in fields})
                for name, cfg in self._configs.items() if isinstance(cfg, dict)}

    def get_config(self, name: str, model: str | None = None) -> ProviderConfig:
        self._load_config()
        if name not in self._configs:
            raise ValueError("Selecciona un provider configurado en Providers.")
        config = dict(self._configs[name])
        if model is not None:
            config["model"] = model
        config = validate_config(name, config)
        # La ficha del modelo (pestaña Modelo) manda sobre defaults escondidos.
        try:
            from core.model_profiles import ModelProfileStore
            limits = ModelProfileStore().effective_limits(name, config["model"])
            if isinstance(limits.get("max_tokens"), int):
                config["max_tokens"] = limits["max_tokens"]
            if isinstance(limits.get("temperature"), (int, float)):
                config["temperature"] = float(limits["temperature"])
        except (OSError, ValueError):
            limits = {}  # An unreadable sheet leaves the connection's own values.
        return ProviderConfig(name=name, provider_type=config["provider"], model=config["model"],
                              endpoint=config["endpoint"], timeout=config["timeout"],
                              max_tokens=config["max_tokens"], temperature=config["temperature"],
                              auth=config["auth"], key_chain=config["key_chain"],
                              key_active=config["key_active"],
                              key_exhausted=tuple(config["key_exhausted"]),
                              reasoning_effort=to_send(name, config["model"], limits.get("reasoning_effort")),
                              supports_tools=limits.get("supports_tools") is not False)

    def get(self, name: str, model: str | None = None) -> BaseProvider:
        # AsyncClient must not survive an asyncio loop or a changed configuration.
        config = self.get_config(name, model)
        return self.from_config(config)

    def from_config(self, config: ProviderConfig) -> BaseProvider:
        """Create a loop-local client from the captured configuration of a turn."""
        validate_config(config.name, {
            "provider": config.provider_type,
            "model": config.model,
            "endpoint": config.endpoint,
            "timeout": config.timeout,
            "max_tokens": config.max_tokens,
            "temperature": config.temperature,
            "auth": config.auth,
        })
        if config.provider_type == "claude":
            raise ValueError("Usa el conector restringido claude-subscription o Anthropic API; el transporte Claude legado está deshabilitado.")
        if config.provider_type in SUBSCRIPTION_ENDPOINTS:
            return SubscriptionProvider(config, None)
        # Un turno en cola puede haber capturado la configuración antes de otro 429
        # o antes de que Danny activara el banco/guardara otra key: el banco
        # fresco de la conexión manda sobre el toggle capturado.
        bank = self.list().get(config.name, {})
        chain = bank.get("key_chain", config.key_chain)
        active = bank.get("key_active", config.key_active)
        exhausted = bank.get("key_exhausted", config.key_exhausted)
        order = [active] + [s for s in (1, 2, 3) if s != active]
        slots = [(s, self.secret_broker.get_slot(config.name, s)) for s in order
                 if s not in exhausted]
        slots = [(s, k) for s, k in slots if k]
        if not slots and chain and exhausted:
            raise ProviderError("KEY_BANK_EXHAUSTED",
                                "Banco de claves agotado. Usa Reactivar todas en Proveedores o guarda una clave nueva.")
        if not slots:
            key = self.secret_broker.get_slot(config.name, config.key_active)
            slots = [(config.key_active, key)] if key else []
        credentials = _TurnCredentials(
            config.name, slots[0][1] if slots else None, slots=slots,
            chain=chain, on_rotate=self._persist_rotation)
        return PROVIDER_MAP[config.provider_type](config, credentials)

    def _persist_rotation(self, name, exhausted_slot, kind, new_slot):
        """Recibo de estado sin secretos: slot agotado + activa nueva."""
        with state_lock(self.config_path.with_suffix(".lock")):
            self._load_config()
            cfg = self._configs.get(name)
            if not isinstance(cfg, dict):
                return
            exhausted = sorted({*(cfg.get("key_exhausted") or []), exhausted_slot})
            cfg["key_exhausted"] = exhausted
            if new_slot is not None:
                cfg["key_active"] = new_slot
            self._save_config()

    def reset_key_bank(self, name):
        """Reactivar todas las keys (p.ej. tras recargar saldo o esperar TPM)."""
        with state_lock(self.config_path.with_suffix(".lock")):
            self._load_config()
            cfg = self._configs.get(name)
            if isinstance(cfg, dict):
                cfg["key_exhausted"], cfg["key_active"] = [], 1
                self._save_config()

    def active_key(self, name):
        cfg = self.list().get(name, {})
        slot = cfg.get("key_active", 1)
        if cfg.get("key_chain"):
            exhausted = cfg.get("key_exhausted", ())
            for index in dict.fromkeys((slot, 1, 2, 3)):
                if index not in exhausted:
                    key = self.secret_broker.get_slot(name, index)
                    if key:
                        return key
            return None
        return self.secret_broker.get_slot(name, slot) or self.secret_broker.get(name)

    def has_key(self, name: str) -> bool:
        return bool(self.secret_broker.slots_present(name))

    def get_default_endpoint(self, provider_type: str) -> str:
        return DEFAULT_ENDPOINTS.get(provider_type, "")

    def list_provider_types(self) -> list[str]:
        return list(PROVIDER_MAP)
