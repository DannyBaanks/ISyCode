"""Provider setup and diagnostics shared by Qt and the bundled TUI.

No Qt imports, credential values in reports, inference calls or invented model
capabilities. Model listing is a connection diagnostic, not a generation test.
"""

from __future__ import annotations

import asyncio
from contextlib import aclosing
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import re
import time

import httpx

from core.agent.providers.registry import ProviderRegistry, validate_config
from core import efforts
from core.model_facts import remember
from core.ide_state import atomic_write, state_home, state_lock


#: A probe of one word: a model that needs longer than this is not usable for a chat now.
PING_SECONDS = 45


@dataclass(frozen=True)
class ProviderPreset:
    id: str
    label: str
    protocol: str
    endpoint: str
    category: str = "API"
    auth: str = "api_key"
    homepage: str = ""


PRESETS = (
    ProviderPreset("openai", "OpenAI", "openai", "https://api.openai.com/v1"),
    ProviderPreset("anthropic", "Anthropic", "anthropic", "https://api.anthropic.com/v1"),
    ProviderPreset("google", "Google Gemini", "google", "https://generativelanguage.googleapis.com/v1beta"),
    ProviderPreset("compatible", "Compatible con OpenAI", "openai-compatible", ""),
    ProviderPreset("nvidia", "NVIDIA NIM", "nvidia", "https://integrate.api.nvidia.com/v1"),
    ProviderPreset("openrouter", "OpenRouter", "openai-compatible", "https://openrouter.ai/api/v1"),
    ProviderPreset("groq", "Groq", "openai-compatible", "https://api.groq.com/openai/v1"),
    ProviderPreset("deepseek", "DeepSeek", "openai-compatible", "https://api.deepseek.com/v1"),
    ProviderPreset("mistral", "Mistral", "openai-compatible", "https://api.mistral.ai/v1"),
    ProviderPreset("xai", "xAI Grok", "openai-compatible", "https://api.x.ai/v1"),
    ProviderPreset("nebius", "Nebius Token Factory", "openai-compatible", "https://api.tokenfactory.us-central1.nebius.com/v1"),
    ProviderPreset("huggingface", "Hugging Face", "openai-compatible", "https://router.huggingface.co/v1"),
    ProviderPreset("fireworks", "Fireworks", "openai-compatible", "https://api.fireworks.ai/inference/v1"),
    ProviderPreset("together", "Together", "openai-compatible", "https://api.together.xyz/v1"),
    ProviderPreset("cerebras", "Cerebras", "openai-compatible", "https://api.cerebras.ai/v1"),
    ProviderPreset("moonshot", "Kimi / Moonshot", "openai-compatible", "https://api.moonshot.ai/v1"),
    ProviderPreset("zai", "Z.AI", "openai-compatible", "https://api.z.ai/api/coding/paas/v4"),
    ProviderPreset("opencode-go", "OpenCode Go", "openai-compatible", "https://opencode.ai/zen/go/v1"),
    ProviderPreset("venice", "Venice", "openai-compatible", "https://api.venice.ai/api/v1"),
    ProviderPreset("ollama", "Ollama", "ollama", "http://127.0.0.1:11434", "Local", "none"),
    ProviderPreset("lmstudio", "LM Studio", "openai-compatible", "http://127.0.0.1:1234/v1", "Local", "none"),
    ProviderPreset("spur", "SPUR Compute", "openai-compatible", "https://ai.spuric.com/v1"),
    ProviderPreset("adaption", "Adaption", "openai-compatible", "https://api.prod.adaptionlabs.ai/api/v1"),
    ProviderPreset("utim", "UTIM", "openai-compatible", "https://api.utim.dev/v1", homepage="https://utim.dev/"),
    ProviderPreset("isyco-web", "ISyCo Web", "openai-compatible", "http://127.0.0.1:8792/v1", "Local", "none"),
    # FreeLLMAPI: router local que encadena las claves free de Danny en muchos
    # proveedores con failover y cooldown por clave; la IDE solo conoce la
    # clave local del router y el modelo "auto" deja que la cadena elija.
    ProviderPreset("freellmapi", "FreeLLMAPI (cadena local)", "openai-compatible", "http://127.0.0.1:3001/v1", "Local", homepage="http://127.0.0.1:3001/"),
)


@dataclass(frozen=True)
class ConnectionReport:
    provider: str
    state: str
    message: str
    models: tuple[str, ...] = field(default_factory=tuple)
    listing_only: bool = True


@dataclass(frozen=True)
class PingResult:
    provider: str
    model: str
    ok: bool
    latency_ms: int
    reply: str = ""
    error: str = ""
    checked_at: str = ""


_SECRET_RE = re.compile(
    r'(?i)(bearer\s+)[A-Za-z0-9._~+/=-]+|'
    r'\b(sk-[A-Za-z0-9_-]{8,}|xai-[A-Za-z0-9_-]{8,}|AIza[A-Za-z0-9_-]{8,})\b|'
    r'((?:api[_-]?key|x-api-key|authorization)[\s:=]+)[^\s,]+')


def redact_error(text: str) -> str:
    """Error sin claves ni headers: lo que se muestra/guarda nunca lleva secreto."""
    clean = " ".join(str(text or "").split())
    clean = _SECRET_RE.sub(lambda m: (m.group(1) or m.group(3) or "") + "***", clean)
    return clean[:300]


def human_provider_error(text: str) -> str:
    """Traduce el error crudo (ConnectTimeout, HTTP 429…) a humano accionable.

    Conserva el código técnico entre paréntesis para poder buscarlo, sin
    claves ni headers. No inventa causa: dice qué revisar.
    """
    raw = redact_error(text)
    if " Detalle: " in raw:
        return raw          # already explained once
    low = raw.lower()
    if "connecttimeout" in low or "connect timeout" in low:
        return ("No se pudo conectar a tiempo (ConnectTimeout): el servidor no "
                "aceptó la conexión. Revisa que el endpoint sea correcto y que "
                "el servicio esté arriba; tu configuración y tu selección se "
                "conservan. Reintenta con «Probar este modelo» o «Descubrir modelos».")
    if "readtimeout" in low or "timeout" in low or "no contestó en" in low or "se agotó" in low:
        return (f"El proveedor no contestó a tiempo (timeout). Puede estar "
                f"saturado o caído; reintenta en un momento. Detalle: {raw}")
    if "429" in low or "rate limit" in low or "rate_limit" in low or "too many" in low:
        return ("Límite de uso alcanzado (HTTP 429): el proveedor pidió bajar "
                "el ritmo. Espera un poco antes de reintentar; no se reintenta "
                "en tormenta.")
    if "401" in low or "403" in low or "unauthorized" in low or "forbidden" in low or "invalid api key" in low:
        return ("El proveedor rechazó la clave o los permisos (HTTP 401/403). "
                "Revisa que la clave guardada sea de este servicio y siga vigente.")
    if "404" in low or "model not found" in low or "no such model" in low:
        return (f"No se encontró el modelo o la ruta (HTTP 404). Descubre los "
                f"modelos o revisa el ID y el endpoint. Detalle: {raw}")
    if "connecterror" in low or "connection refused" in low or "name or service not known" in low or "nodename" in low or "getaddrinfo" in low:
        return ("No se pudo conectar con el servidor. Revisa el endpoint, tu "
                "red o que el servidor local esté corriendo. "
                f"Detalle: {raw}")
    if any(code in low for code in ("500", "502", "503", "504")):
        return f"El proveedor falló por su lado (HTTP 5xx). Reintenta más tarde. Detalle: {raw}"
    return raw or "Error desconocido al contactar el proveedor."


class ModelPingStore:
    """Persist last pong latency or error per (provider, model) in IDE state."""

    def __init__(self):
        self.path = state_home() / "model_pings.json"

    @staticmethod
    def _key(provider: str, model: str) -> str:
        return f"{provider}::{model}"

    def load(self) -> dict[str, dict]:
        if not self.path.exists():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def get(self, provider: str, model: str) -> dict | None:
        if not provider or not model:
            return None
        entry = self.load().get(self._key(provider, model))
        return entry if isinstance(entry, dict) else None

    def record(self, result: PingResult) -> dict:
        entry = {
            "provider": result.provider,
            "model": result.model,
            "ok": bool(result.ok),
            "latency_ms": int(result.latency_ms),
            "reply": (result.reply or "")[:120],
            "error": (result.error or "")[:300],
            "checked_at": result.checked_at or datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        with state_lock(self.path.with_suffix(".lock")):
            data = self.load()
            data[self._key(result.provider, result.model)] = entry
            # Keep bounded to last 200 entries
            if len(data) > 200:
                keys = list(data.keys())[-200:]
                data = {k: data[k] for k in keys}
            atomic_write(self.path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")
        return entry


class ProviderService:
    def __init__(self, registry: ProviderRegistry):
        self.registry = registry

    def catalog(self) -> tuple[ProviderPreset, ...]:
        return PRESETS

    def configured(self) -> dict:
        return self.registry.list()

    def save(self, name: str, protocol: str, model: str, **values) -> str:
        return self.registry.add(name, protocol, model, **values)

    async def inspect(self, name: str) -> ConnectionReport:
        config = self.registry.get_config(name)
        return await self.inspect_config(config)

    async def inspect_config(self, config, key: str | None = None) -> ConnectionReport:
        """Inspect an unsaved draft without persisting its credential or model."""
        name = config.name
        validate_config(name, {
            "provider": config.provider_type,
            "model": config.model,
            "endpoint": config.endpoint,
            "timeout": config.timeout,
            "max_tokens": config.max_tokens,
            "temperature": config.temperature,
            "auth": config.auth,
        })
        if config.provider_type == "claude":
            return ConnectionReport(name, "unavailable", "Selecciona Claude en Suscripciones; el transporte legado está deshabilitado.")
        if config.auth == "subscription":
            from core.subscriptions import SubscriptionService
            try:
                report = await SubscriptionService().inspect(config.provider_type)
                if report.get("catalog"):
                    self._remember_efforts(name, report["catalog"])
                return ConnectionReport(name, report["state"], "Sesión del conector comprobada; generación aún sin verificar.", tuple(report["models"]))
            except (ValueError, OSError):
                return ConnectionReport(name, "connector_error", "Revisa el CLI y el perfil privado en Suscripciones.")
        key = key or self.registry.secret_broker.get(name)
        if config.auth == "api_key" and not key:
            return ConnectionReport(name, "credentials_required", "Falta una clave API. Configurar no equivale a conectar.")
        headers = {"Accept": "application/json"}
        if config.provider_type == "anthropic":
            headers.update({"x-api-key": key, "anthropic-version": "2023-06-01"})
        elif config.provider_type == "google":
            headers["x-goog-api-key"] = key
        elif key and config.auth != "none":
            headers["Authorization"] = f"Bearer {key}"
        endpoint = config.endpoint
        # Compatibility with legacy configs containing full inference URLs.
        for suffix in ("/chat/completions", "/messages", "/api/chat"):
            if endpoint.endswith(suffix):
                endpoint = endpoint[:-len(suffix)]
                break
        url = endpoint + ("/api/tags" if config.provider_type == "ollama" else "/models")
        try:
            # No redirects: a configured endpoint cannot forward credentials elsewhere.
            async with httpx.AsyncClient(timeout=config.timeout, follow_redirects=False) as client:
                async with client.stream("GET", url, headers=headers) as response:
                    if response.status_code in {401, 403}:
                        return ConnectionReport(name, "auth_error", "El endpoint rechazó las credenciales o los permisos.")
                    if response.status_code in {404, 405}:
                        return ConnectionReport(name, "unsupported_listing", "Este endpoint no ofrece catálogo. Puedes introducir un modelo manualmente.")
                    if response.status_code == 429:
                        return ConnectionReport(name, "rate_limited", human_provider_error("HTTP 429"))
                    if response.status_code >= 300:
                        return ConnectionReport(name, "http_error", f"No se pudo consultar el catálogo (HTTP {response.status_code}).")
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        body.extend(chunk)
                        if len(body) > 2_000_000:
                            return ConnectionReport(name, "invalid_response", "El catálogo supera el límite de tamaño.")
                    import json
                    data = json.loads(body)
            if not isinstance(data, dict):
                raise ValueError("Invalid response")
            items = data.get("models" if config.provider_type in {"ollama", "google"} else "data", [])
            if not isinstance(items, list):
                raise ValueError("Invalid model list")
            ids = set()
            for item in items[:1000]:
                if not isinstance(item, dict):
                    continue
                model = item.get("name") if config.provider_type in {"ollama", "google"} else item.get("id")
                if config.provider_type == "google" and isinstance(model, str):
                    if "generateContent" not in item.get("supportedGenerationMethods", []):
                        continue
                    model = model.removeprefix("models/")
                if isinstance(model, str) and 0 < len(model) <= 256 and all(ord(c) >= 32 for c in model) and not (key and key in model):
                    ids.add(model)
            try:
                remember(name, items[:1000])
            except (OSError, ValueError):
                pass  # The window and prices are a courtesy; the list itself is what was asked.
            if config.provider_type != "ollama":  # its list does not carry them: load_efforts asks per model
                self._remember_efforts(name, items[:1000])
                if not any(isinstance(item, dict) and efforts.efforts_of(item) for item in items[:1000]):
                    await self._lmstudio_efforts(config, key)
            return ConnectionReport(name, "catalog_available", "Catálogo consultado. La generación y las herramientas aún no se han comprobado.", tuple(sorted(ids)))
        except httpx.TimeoutException:
            return ConnectionReport(name, "timeout", human_provider_error("ConnectTimeout"))
        except httpx.RequestError:
            return ConnectionReport(name, "network_error", human_provider_error("ConnectError"))
        except (ValueError, TypeError):
            return ConnectionReport(name, "invalid_response", "El endpoint no devolvió un catálogo válido.")

    @staticmethod
    def _remember_efforts(name: str, items: list) -> None:
        try:
            efforts.remember(name, items)
        except (OSError, ValueError):
            pass  # Without a cache the selector stays hidden; the connection still works.

    async def load_efforts(self, name: str, model: str) -> efforts.Efforts:
        """Ask the provider which efforts this model takes, and keep the answer.

        No generation and no tokens: a model list, a model card or a CLI's greeting.
        Raises ``ValueError`` or ``httpx.HTTPError`` when it could not be asked; what was
        known before stays.
        """
        config = self.registry.get_config(name, model)
        if config.provider_type == "claude-subscription":
            from core.subscriptions import SubscriptionService
            service = SubscriptionService()
            efforts.remember(name, await service.claude_catalog(service.identity(config.provider_type)))
        elif config.provider_type == "ollama":
            async with httpx.AsyncClient(timeout=config.timeout, follow_redirects=False) as client:
                response = await client.post(config.base_url("/api/chat") + "/api/show", json={"model": model})
                response.raise_for_status()
                card = response.json()
            efforts.remember_one(name, model, card if isinstance(card, dict) else {})
        else:
            report = await self.inspect_config(config)
            if report.state not in {"catalog_available", "signed_in"}:
                raise ValueError(report.message)
        return efforts.lookup(name, model)

    async def _lmstudio_efforts(self, config, key: str | None) -> None:
        """LM Studio only tells the efforts in its own list, next to the OpenAI-shaped one.

        Asked only to a literal loopback address, with the same local key as the first list.
        """
        url = httpx.URL(config.endpoint)
        if config.provider_type != "openai-compatible" or url.host not in {"127.0.0.1", "::1"}:
            return
        headers = {"Authorization": f"Bearer {key}"} if key and config.auth != "none" else {}
        try:
            async with httpx.AsyncClient(timeout=3, follow_redirects=False) as client:
                response = await client.get(url.copy_with(path="/api/v1/models"), headers=headers)
            models = response.json().get("models") if response.status_code == 200 else None
        except (httpx.HTTPError, ValueError, AttributeError):
            return  # Another local server: it simply does not have that list.
        if isinstance(models, list):
            self._remember_efforts(config.name, models)

    async def utim_account(self, name: str = "UTIM") -> dict:
        """Plan and quota of a UTIM account, from its own API with the saved key.

        UTIM has no documented third-party OAuth: its device flow exists for
        its CLI and hands back the account API key. The IDE therefore uses
        that key (pasted, or brought with consent from another program) and
        only reads account state here. Never returns credential material.
        """
        key = self.registry.secret_broker.get(name)
        if not key:
            return {"state": "credentials_required", "message": "Falta la clave API de UTIM."}
        headers = {"X-API-Key": key, "Accept": "application/json"}
        try:
            async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
                plan = await client.get("https://api.utim.dev/api/user-plan", headers=headers)
                usage = await client.get("https://api.utim.dev/api/usage", headers=headers)
        except httpx.RequestError:
            return {"state": "network_error", "message": "No se pudo consultar la cuenta UTIM."}
        if plan.status_code in {401, 403}:
            return {"state": "auth_error", "message": "UTIM rechazó la clave guardada."}
        if plan.status_code >= 300 or usage.status_code >= 300:
            return {"state": "http_error", "message": f"UTIM no dio el estado de cuenta (HTTP {plan.status_code}/{usage.status_code})."}
        try:
            p, u = plan.json(), usage.json()
        except ValueError:
            return {"state": "invalid_response", "message": "UTIM devolvió un estado de cuenta inválido."}
        return {"state": "ok", "plan": str(p.get("plan_display_name") or p.get("plan") or ""),
                "is_subscribed": bool(p.get("is_subscribed")),
                "percent_remaining": u.get("percent_remaining"),
                "free_requests_remaining": u.get("free_model_requests_remaining"),
                "free_requests_limit": u.get("free_model_requests_limit")}

    async def freellm_status(self, name: str = "FreeLLMAPI") -> dict:
        """Estado de la cadena local FreeLLMAPI con la clave guardada.

        El router encadena claves free de muchos proveedores y hace failover
        solo; aquí solo se comprueba que responde y cuántos modelos ofrece.
        Nunca devuelve material de credencial.
        """
        key = self.registry.secret_broker.get(name)
        if not key:
            return {"state": "credentials_required", "message": "Falta la clave local de FreeLLMAPI."}
        headers = {"Authorization": f"Bearer {key}", "Accept": "application/json"}
        try:
            async with httpx.AsyncClient(timeout=10, follow_redirects=False) as client:
                resp = await client.get("http://127.0.0.1:3001/v1/models", headers=headers)
        except httpx.RequestError:
            return {"state": "network_error", "message": "FreeLLMAPI no responde en 127.0.0.1:3001; ¿está corriendo el router?"}
        if resp.status_code in {401, 403}:
            return {"state": "auth_error", "message": "FreeLLMAPI rechazó la clave local guardada."}
        if resp.status_code >= 300:
            return {"state": "http_error", "message": f"FreeLLMAPI no dio su catálogo (HTTP {resp.status_code})."}
        try:
            data = resp.json()
            ids = [m.get("id") for m in data.get("data", []) if isinstance(m, dict)]
        except (ValueError, AttributeError):
            return {"state": "invalid_response", "message": "FreeLLMAPI devolvió un catálogo inválido."}
        return {"state": "ok", "models": len(ids), "auto": "auto" in ids}

    async def validate_utim_key(self, key: str) -> dict:
        """Check a pasted UTIM key against the official API before saving it.

        One read-only GET on the models catalog; the key travels only in
        headers and is never returned, logged or stored here. Saving is
        the caller's job, and only on state "ok".
        """
        key = (key or "").strip()
        if not key:
            return {"state": "credentials_required", "message": "Pega primero tu clave API de UTIM."}
        headers = {"Authorization": f"Bearer {key}", "X-API-Key": key, "Accept": "application/json"}
        try:
            async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
                response = await client.get("https://api.utim.dev/v1/models", headers=headers)
        except httpx.RequestError:
            return {"state": "network_error", "message": "No se pudo validar la clave: sin conexión con api.utim.dev. No se guardó nada."}
        if response.status_code in {401, 403}:
            return {"state": "auth_error", "message": "UTIM rechazó la clave pegada. No se guardó nada; revisa que sea la clave API de tu cuenta."}
        if response.status_code >= 300:
            return {"state": "http_error", "message": f"UTIM no pudo validar la clave (HTTP {response.status_code}). No se guardó nada."}
        return {"state": "ok", "message": "Clave UTIM válida."}

    async def ping_model(self, name: str, model: str, *, store: ModelPingStore | None = None) -> PingResult:
        """Send a minimal 'pong' probe to verify live model response and persist latency or error."""
        checked_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        t0 = time.perf_counter()
        provider = None
        ping_store = store or ModelPingStore()
        try:
            provider = self.registry.get(name, model or None)
            reply_chunks: list[str] = []
            async with asyncio.timeout(PING_SECONDS), aclosing(provider.stream_completion(
                [{"role": "user", "content": "Reply with exactly one word: pong"}],
                tools=None,
            )) as events:
                async for event in events:
                    if event.kind == "text" and event.text:
                        reply_chunks.append(event.text)
                    elif event.kind == "completed" and event.response is not None:
                        if not reply_chunks and event.response.content:
                            reply_chunks.append(event.response.content)
            elapsed_ms = max(1, int((time.perf_counter() - t0) * 1000))
            reply = "".join(reply_chunks).strip()
            result = PingResult(
                provider=name,
                model=model,
                ok=True,
                latency_ms=elapsed_ms,
                reply=reply[:120] or "pong",
                error="",
                checked_at=checked_at,
            )
        except Exception as exc:
            elapsed_ms = max(1, int((time.perf_counter() - t0) * 1000))
            err_text = human_provider_error(
                f"No contestó en {PING_SECONDS} s (timeout)." if isinstance(exc, TimeoutError)
                else getattr(exc, "public_message", "") or str(exc).strip()
                or type(exc).__name__)
            result = PingResult(
                provider=name,
                model=model,
                ok=False,
                latency_ms=elapsed_ms,
                reply="",
                error=err_text[:300],
                checked_at=checked_at,
            )
        finally:
            if provider is not None:
                try:
                    await provider.close()
                except Exception:
                    pass
        try:
            ping_store.record(result)
        except OSError:
            pass
        return result


# --- Probar todos: dataflow con workers acotados ---------------------------
# Grafo: fuente (targets) -> gate por proveedor/host (máx. 2 en vuelo) ->
# gate global (máx. 8 workers) -> ping existente (ping_model, una sola
# ruta de red) -> sink de progreso/resultados. Sin reintentos: un 429 marca
# su grupo y los encolados de ese grupo se omiten, no se reintenta en
# tormenta. Cancelar detiene encolados y cancela en vuelo.
PROBE_MAX_WORKERS = 8
PROBE_PER_PROVIDER = 2
PROBE_TIMEOUT_SECONDS = PING_SECONDS + 5


@dataclass(frozen=True)
class ProbeTarget:
    provider: str
    model: str
    group: str = ""  # host/proveedor para el límite menor; vacío = provider


@dataclass(frozen=True)
class ProbeOutcome:
    provider: str
    model: str
    ok: bool
    latency_ms: int = 0
    error: str = ""
    state: str = "error"  # ok | error | timeout | cancelled | skipped_rate_limit


async def probe_many(targets, ping, *, max_workers=PROBE_MAX_WORKERS,
                     per_provider=PROBE_PER_PROVIDER,
                     timeout=PROBE_TIMEOUT_SECONDS,
                     on_progress=None, cancel_event=None):
    """Prueba targets en paralelo acotado reusando `ping(provider, model)`.

    `ping` devuelve un PingResult (o compatible con ok/latency_ms/error).
    `on_progress(done, total, running, outcome|None)` se llama al arrancar
    y al terminar cada target. Devuelve outcomes en el orden de entrada;
    un error por modelo no tumba el resto.
    """
    targets = list(targets)
    total = len(targets)
    outcomes: list[ProbeOutcome | None] = [None] * total
    if not total:
        return []
    max_workers = max(1, min(int(max_workers), PROBE_MAX_WORKERS))
    per_provider = max(1, min(int(per_provider), max_workers))
    global_gate = asyncio.Semaphore(max_workers)
    group_gates: dict[str, asyncio.Semaphore] = {}
    rate_limited: set[str] = set()
    done = running = 0

    def progress(outcome=None):
        if on_progress is not None:
            try:
                on_progress(done, total, running, outcome)
            except Exception:
                pass  # el progreso nunca tumba las pruebas

    def cancelled() -> bool:
        return cancel_event is not None and cancel_event.is_set()

    async def run_one(index, target):
        nonlocal done, running
        group = target.group or target.provider
        gate = group_gates.setdefault(group, asyncio.Semaphore(per_provider))
        outcome = None
        # Gate por proveedor primero: solo `per_provider` de cada grupo
        # compiten por los 8 workers globales (sin inanición de otros grupos).
        async with gate:
            if cancelled():
                outcome = ProbeOutcome(target.provider, target.model, False,
                                       error="Cancelado antes de probar.",
                                       state="cancelled")
            elif group in rate_limited:
                outcome = ProbeOutcome(
                    target.provider, target.model, False,
                    error="Omitido: este proveedor ya devolvió HTTP 429; "
                          "no se sigue golpeando.",
                    state="skipped_rate_limit")
            else:
                async with global_gate:
                    if cancelled():
                        outcome = ProbeOutcome(target.provider, target.model, False,
                                               error="Cancelado antes de probar.",
                                               state="cancelled")
                    elif group in rate_limited:
                        outcome = ProbeOutcome(
                            target.provider, target.model, False,
                            error="Omitido: este proveedor ya devolvió HTTP 429; "
                                  "no se sigue golpeando.",
                            state="skipped_rate_limit")
                    else:
                        running += 1
                        progress()
                        started = time.perf_counter()
                        try:
                            ping_task = asyncio.ensure_future(
                                ping(target.provider, target.model))
                            waiters = {ping_task}
                            cancel_task = None
                            if cancel_event is not None:
                                cancel_task = asyncio.ensure_future(cancel_event.wait())
                                waiters.add(cancel_task)
                            finished, _pending = await asyncio.wait(
                                waiters, timeout=timeout,
                                return_when=asyncio.FIRST_COMPLETED)
                            if cancel_task is not None and cancel_task in finished \
                                    and ping_task not in finished:
                                ping_task.cancel()
                                outcome = ProbeOutcome(
                                    target.provider, target.model, False,
                                    latency_ms=max(1, int((time.perf_counter() - started) * 1000)),
                                    error="Cancelado en vuelo.", state="cancelled")
                            elif ping_task not in finished:
                                ping_task.cancel()
                                outcome = ProbeOutcome(
                                    target.provider, target.model, False,
                                    latency_ms=max(1, int((time.perf_counter() - started) * 1000)),
                                    error=human_provider_error(
                                        f"timeout tras {timeout:g} s"),
                                    state="timeout")
                            else:
                                result = ping_task.result()
                                error = "" if result.ok else human_provider_error(
                                    getattr(result, "error", "") or "Error al probar.")
                                outcome = ProbeOutcome(
                                    target.provider, target.model, bool(result.ok),
                                    latency_ms=int(getattr(result, "latency_ms", 0) or 0),
                                    error=error,
                                    state="ok" if result.ok else "error")
                                if not result.ok and "429" in error:
                                    rate_limited.add(group)
                            if cancel_task is not None:
                                cancel_task.cancel()
                        except asyncio.CancelledError:
                            outcome = ProbeOutcome(target.provider, target.model, False,
                                                   error="Cancelado en vuelo.",
                                                   state="cancelled")
                        except Exception as exc:  # un modelo no tumba el resto
                            error = human_provider_error(
                                getattr(exc, "public_message", "") or str(exc)
                                or type(exc).__name__)
                            outcome = ProbeOutcome(
                                target.provider, target.model, False,
                                latency_ms=max(1, int((time.perf_counter() - started) * 1000)),
                                error=error, state="error")
                            if "429" in error:
                                rate_limited.add(group)
                        finally:
                            running -= 1
        outcomes[index] = outcome
        done += 1
        progress(outcome)
        return outcome

    progress()
    await asyncio.gather(*(run_one(i, t) for i, t in enumerate(targets)))
    return outcomes
