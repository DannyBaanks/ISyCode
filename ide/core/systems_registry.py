"""ISyCo systems as first-class citizens of the IDE.

Every system declares what it can do and where its authorization boundary
sits. Probing is honest: a system that does not answer is shown absent or
broken, never invented. Reading is free; writing or acting needs Danny's
explicit approval; credentials are always denied.
"""
from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

READ = "lectura libre"
APPROVAL = "acción con aprobación explícita"
DENIED = "credenciales siempre negadas"


@dataclass(frozen=True)
class SystemSpec:
    key: str
    name: str
    command: str | None          # CLI expected on PATH, if any
    version_args: tuple = ("--version",)
    repo_candidates: tuple = ()  # relative to ~/Development
    capabilities: tuple = ()
    boundary: str = APPROVAL
    note: str = ""
    probe: str = "run"  # run | exists (servers that never answer --help)


@dataclass
class SystemState:
    spec: SystemSpec
    status: str                  # disponible | presente | ausente | roto
    detail: str = ""
    path: str = ""

    @property
    def available(self) -> bool:
        return self.status == "disponible"


CATALOG = (
    SystemSpec("isymem", "ISyMem", "isymem", ("--help",),
               ("ISyCo_Git/ISyMem",),
               ("memoria compartida entre agentes", "recall de contexto previo"), READ),
    SystemSpec("zigrep", "ZiGrep", "zigrep", ("--version",),
               ("ISyCo_Git/ZigGrep",),
               ("búsqueda de código rápida y exacta",), READ),
    SystemSpec("flowsight", "FlowSight", None, (),
               ("ISyCo_Git/FlowSight",),
               ("lectura visual de capturas y pantallas",), READ,
               "sin CLI en PATH: se usa desde su repo/integración"),
    SystemSpec("isymcp", "ISyMCP", "isymcp", ("--help",),
               ("ISyCo_Git/ISyMCP",),
               ("puente MCP entre agentes y herramientas",), APPROVAL, "", "exists"),
    SystemSpec("ishyp", "ishyp / Sentinel", None, (), (),
               ("workers de la TUI con aprobación del orquestador",
                "frontera de autorización para comandos y escrituras"), APPROVAL,
               "comando de la TUI: /ishyp [1-4], /ishyp stop, /ishyp status"),
    SystemSpec("isywatch", "ISyWatch", "isywatch", ("--version",), (),
               ("vigilancia de CI y regresiones",), READ,
               "si no responde, el bucle CI degrada a historial de gh"),
    SystemSpec("isyco", "isyco planner", "isyco", ("--help",),
               ("ISyCo/tools/isyco",),
               ("planes verificables para agentes",), APPROVAL),
    SystemSpec("isypocket", "ISyPocket", None, (),
               ("ISyCo_Git/ISyPocket",),
               ("iMessage como interfaz con aprobaciones y recibos",), APPROVAL,
               "la línea Linq no se toca desde el IDE"),
    SystemSpec("zigit", "ZiGit (lecturas git)", "zigit", ("--version",),
               ("ISyCo_Git/ZiGit",),
               ("status/diff/log del agente en Zig; escrituras por git/gh",), READ,
               "binario en ZiGit/zig-out/bin si no está en PATH"),
    SystemSpec("isyctx", "isyctx (conteo/compactación Zig)", "isyctx", ("version",),
               ("ISyCo_Git/ISyCode/ide/zig",),
               ("estimación de tokens y compactación de contexto en Zig",), READ,
               "fuente en ide/zig; fallback Python si falta el binario"),
    SystemSpec("gh", "GitHub CLI", "gh", ("--version",), (),
               ("historial de CI, PRs y regresiones",), APPROVAL),
)


def _default_runner(argv, timeout=5):
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout)


def probe_system(spec: SystemSpec, *, which=shutil.which, runner=_default_runner,
                 home: Path | None = None) -> SystemState:
    home = home or Path.home()
    repo = next((home / "Development" / rel for rel in spec.repo_candidates
                 if (home / "Development" / rel).exists()), None)
    if spec.command:
        found = which(spec.command)
        if found:
            if spec.probe == "exists":
                return SystemState(spec, "disponible", "en PATH (servidor, no se le pide --help)", found)
            try:
                out = runner([found, *spec.version_args])
            except (OSError, subprocess.TimeoutExpired) as exc:
                return SystemState(spec, "roto", f"{spec.command} no responde: {exc}", found)
            text = (out.stdout or out.stderr or "").strip().splitlines()
            if out.returncode == 0:
                return SystemState(spec, "disponible", text[0][:120] if text else "responde", found)
            return SystemState(spec, "roto",
                               (text[0][:120] if text else f"sale con {out.returncode}"), found)
    if repo is not None:
        return SystemState(spec, "presente", f"repo en {repo}", str(repo))
    if spec.key == "ishyp":
        return SystemState(spec, "presente", "vive en la TUI de ISyCode", "")
    return SystemState(spec, "ausente", spec.note or "no encontrado en esta máquina", "")


def probe_all(**kwargs) -> list[SystemState]:
    return [probe_system(spec, **kwargs) for spec in CATALOG]
