"""What the IDE asks Tailscale for: is it connected, what is this computer called, and one private port.

Only ``tailscale serve`` is used, never ``funnel``: the address exists inside the person's own
network and nowhere else. The person signs in to Tailscale; the IDE only opens that page.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from dataclasses import dataclass

#: HTTPS ports tried in order. Ports that already serve something else are left alone.
PORTS = range(10446, 10466)
_LOGIN = re.compile(r"https://login\.tailscale\.com/[A-Za-z0-9/_-]+")


class TailscaleError(RuntimeError):
    """Said as it will be read: what happened and what to do."""


@dataclass(frozen=True)
class Tailnet:
    #: missing (not installed), stopped, login (nobody signed in) or ready
    state: str
    host: str = ""
    login: str = ""

    @property
    def ready(self) -> bool:
        return self.state == "ready"


def _run(*arguments: str, timeout: float = 10) -> subprocess.CompletedProcess:
    binary = shutil.which("tailscale")
    if not binary:
        raise TailscaleError("Tailscale no está instalado en esta computadora.")
    try:
        return subprocess.run([binary, *arguments], capture_output=True, text=True, timeout=timeout,
                              stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise TailscaleError("Tailscale no contestó. Revisa que esté abierto y vuelve a intentarlo.") from None
    except OSError as exc:
        raise TailscaleError(f"No se pudo abrir Tailscale: {exc.strerror or exc}.") from None


def _json(*arguments: str) -> dict:
    result = _run(*arguments)
    try:
        found = json.loads(result.stdout or "{}")
    except ValueError:
        found = {}
    return found if isinstance(found, dict) else {}


def look() -> Tailnet:
    if not shutil.which("tailscale"):
        return Tailnet("missing")
    found = _json("status", "--json")
    state = str(found.get("BackendState") or "")
    if state in {"NeedsLogin", "NeedsMachineAuth"}:
        return Tailnet("login")
    if state != "Running":
        return Tailnet("stopped")
    me = found.get("Self") or {}
    host = str(me.get("DNSName") or "").rstrip(".")
    users = found.get("User") or {}
    login = str((users.get(str(me.get("UserID"))) or {}).get("LoginName") or "")
    if not host.endswith(".ts.net"):
        raise TailscaleError("Esta computadora no tiene nombre en tu red de Tailscale. Activa MagicDNS en Tailscale.")
    if not login or login == "tagged-devices":
        raise TailscaleError("Esta computadora no está a nombre de una persona en Tailscale, así que no se puede "
                             "comprobar que el teléfono sea tuyo.")
    return Tailnet("ready", host, login)


def sign_in(opened) -> None:
    """Start Tailscale's own sign-in and hand its page to ``opened``. Nothing of the account passes here."""
    binary = shutil.which("tailscale")
    if not binary:
        raise TailscaleError("Tailscale no está instalado en esta computadora.")
    process = subprocess.Popen([binary, "up"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               stdin=subprocess.DEVNULL, text=True)
    said = []
    with process:
        for line in process.stdout:
            said.append(line)
            page = _LOGIN.search(line)
            if page:
                opened(page.group(0))
    if process.returncode:
        text = "".join(said)
        if "denied" in text.lower() or "operator" in text.lower():
            raise TailscaleError("Tu usuario no puede manejar Tailscale. Corre una vez en la terminal:\n"
                                 "sudo tailscale set --operator=$USER")
        raise TailscaleError("Tailscale no se conectó. Ábrelo, inicia sesión y vuelve a escribir /movil.")


def _served(found: dict, host: str, port: int) -> str | None:
    """What answers on that port today: the proxied address, "" for anything else, None when it is free."""
    if str(port) not in (found.get("TCP") or {}):
        return None
    handlers = ((found.get("Web") or {}).get(f"{host}:{port}") or {}).get("Handlers") or {}
    return str((handlers.get("/") or {}).get("Proxy") or "") if set(handlers) == {"/"} else ""


def publish(net: Tailnet, local_port: int) -> str:
    """Give the local service a private HTTPS address and return it. Reuses its own when it already exists."""
    target = f"http://127.0.0.1:{local_port}"
    found = _json("serve", "status", "--json")
    funnel = found.get("AllowFunnel") or {}
    free = None
    for port in PORTS:
        if funnel.get(f"{net.host}:{port}"):
            continue  # open to the whole internet: never for this
        what = _served(found, net.host, port)
        if what == target:
            return f"https://{net.host}:{port}"
        if what is None and free is None:
            free = port
    if free is None:
        raise TailscaleError("No quedan puertos libres de Tailscale para el teléfono.")
    result = _run("serve", "--bg", "--yes", f"--https={free}", target, timeout=30)
    if result.returncode:
        text = (result.stderr + result.stdout).lower()
        if "denied" in text or "operator" in text:
            raise TailscaleError("Tu usuario no puede manejar Tailscale. Corre una vez en la terminal:\n"
                                 "sudo tailscale set --operator=$USER")
        if "https" in text and "enable" in text:
            raise TailscaleError("Tu red de Tailscale no tiene HTTPS activado. Actívalo en la página de DNS de "
                                 "Tailscale y vuelve a escribir /movil.")
        raise TailscaleError("Tailscale no aceptó la dirección privada para el teléfono.")
    if _served(_json("serve", "status", "--json"), net.host, free) != target:
        raise TailscaleError("Tailscale no guardó la dirección privada para el teléfono.")
    return f"https://{net.host}:{free}"


def withdraw(local_port: int) -> None:
    """Take down only the address that points at this service."""
    net = look()
    if not net.ready:
        return
    found = _json("serve", "status", "--json")
    for port in PORTS:
        if _served(found, net.host, port) == f"http://127.0.0.1:{local_port}":
            _run("serve", f"--https={port}", "off", timeout=30)
