"""CLI for ISHYP background mode: ``isycode ishyp encender|apagar|status``.

ISyCode supports two complementary ISHYP modes:
1. Interactive ``/ishyp`` inside the TUI: you pick the orchestrator and workers
   live in the window you are watching, and the monitor routes jobs to them.
2. Background CLI ``isycode ishyp encender`` (aliases ``on`` / ``start``): opens
   the same model picker from the terminal, writes headless dispatch slots to
   ``~/.config/ishyp/config.json`` using ``isycode -p`` with your chosen
   ISyCode models, and starts the ``ishyp`` monitor in the background. When an
   interactive ``/ishyp`` window is open, the monitor yields to it automatically.
   ``isycode ishyp apagar`` (aliases ``off`` / ``stop``) clears the background
   slots and stops the background dispatch mode cleanly.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
from typing import Any, Callable

from isycode.ishyp_native import DEFAULT_WORKERS, MAX_WORKERS, ishyp_binary
from isycode.ishyp_screen import IshypLaunchScreen, model_label
from isycode.providers import child_model_choices

USAGE = """Uso:
  isycode ishyp encender [--count N] [--models prov/mod,...] [--plain]
                         Alias: on, start. Abre el selector de modelos y deja ISHYP
                         corriendo en segundo plano.
  isycode ishyp apagar   Alias: off, stop. Apaga los workers en segundo plano.
  isycode ishyp status   Alias: estado. Muestra los modelos en segundo plano y el
                         estado actual del monitor ishyp.
"""


def config_path() -> Path:
    custom = os.environ.get("ISHYP_CONFIG")
    if custom:
        return Path(custom).expanduser()
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg).expanduser() if xdg else Path.home() / ".config"
    return base / "ishyp" / "config.json"


def load_ishyp_config(path: Path | None = None) -> dict[str, Any]:
    target = path or config_path()
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def save_ishyp_config(data: dict[str, Any], path: Path | None = None) -> Path:
    target = path or config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, target)
    return target


def _isycode_executable() -> str:
    found = shutil.which("isycode")
    if found:
        return found
    return f"{shlex.quote(sys.executable)} -m isycode"


def build_dispatch_slot(name: str, provider: str, model: str, *, role: str = "any") -> dict[str, Any]:
    """Build a headless dispatch slot that invokes ``isycode -p`` with the chosen model."""
    exe = _isycode_executable()
    # Quote provider/model strictly so shell templates cannot be injected.
    cmd = (
        f"cd {{worktree}} && {exe} -p - --mode flow "
        f"--provider {shlex.quote(provider)} --model {shlex.quote(model)} < {{prompt_file}}"
    )
    slot: dict[str, Any] = {
        "name": name,
        "spec": f"cmd:{cmd}",
        "provider": provider,
        "model": model,
        "role": role,
    }
    return slot


def slots_from_selection(choice: dict[str, Any]) -> list[dict[str, Any]]:
    slots: list[dict[str, Any]] = []
    orq = choice.get("orchestrator")
    if isinstance(orq, dict) and orq.get("provider") and orq.get("model"):
        slots.append(build_dispatch_slot("isycode-bg-orq", orq["provider"], orq["model"], role="audit"))
    workers = choice.get("workers") or []
    for index, item in enumerate(workers, start=1):
        if isinstance(item, dict) and item.get("provider") and item.get("model"):
            slots.append(build_dispatch_slot(
                f"isycode-bg-{index}",
                item["provider"],
                item["model"],
                role="fix" if orq else "any",
            ))
    return slots


def _parse_model_token(token: str) -> dict[str, str]:
    raw = token.strip()
    if "/" not in raw:
        raise ValueError(f"Modelo inválido {token!r}: usa formato proveedor/modelo (ej. spur/spur-glm-5-3)")
    provider, model = raw.split("/", 1)
    if not provider.strip() or not model.strip():
        raise ValueError(f"Modelo inválido {token!r}: usa formato proveedor/modelo")
    return {"provider": provider.strip(), "model": model.strip()}


def _run_textual_picker(models: list[dict[str, str]], count: int | None) -> dict[str, Any] | None:
    """Launch the same Textual selector used by ``/ishyp`` directly from the console."""
    from textual.app import App

    class _IshypWizardApp(App[dict | None]):
        TITLE = "ISyCode · ISHYP"
        ENABLE_COMMAND_PALETTE = False

        def on_mount(self) -> None:
            self.push_screen(IshypLaunchScreen(models, count), callback=self.exit)

    return _IshypWizardApp().run()


def _run_plain_wizard(
    models: list[dict[str, str]],
    count: int | None,
    *,
    ask: Callable[[str], str] = input,
    emit: Callable[[str], None] = print,
) -> dict[str, Any] | None:
    """Plain-text fallback wizard when running without a Textual TTY or with ``--plain``."""
    emit("ISHYP · configuración en segundo plano (ISyCode)")
    emit("Modelos disponibles:")
    for idx, item in enumerate(models, start=1):
        emit(f"  {idx:>2}. {model_label(item)}  ({item['provider']}/{item['model']})")

    def pick_model(prompt: str, *, allow_none: bool = False) -> dict[str, str] | None | str:
        while True:
            raw = ask(prompt).strip()
            if not raw and allow_none:
                return None
            if raw.casefold() in {"q", "salir", "cancel"}:
                return "__cancel__"
            if raw.casefold() == "a":
                return "__all__"
            if raw.isdigit() and 1 <= int(raw) <= len(models):
                return models[int(raw) - 1]
            if "/" in raw:
                try:
                    return _parse_model_token(raw)
                except ValueError as exc:
                    emit(f"  {exc}")
                    continue
            needle = raw.casefold()
            matches = [m for m in models if needle in model_label(m).casefold() or needle in f"{m['provider']}/{m['model']}".casefold()]
            if len(matches) == 1:
                return matches[0]
            if matches:
                for m in matches[:10]:
                    pos = models.index(m) + 1
                    emit(f"    {pos:>2}. {model_label(m)}")
            else:
                emit("  Sin coincidencias; escribe un número, texto a filtrar o 'q' para cancelar.")

    orq = pick_model("Orquestador-auditor (número/filtro, Enter=sin orquestador, q=cancelar): ", allow_none=True)
    if orq == "__cancel__":
        return None
    if orq == "__all__":
        orq = models[0]

    worker_count = count
    while worker_count is None:
        raw = ask(f"¿Cuántos workers en segundo plano? [1-{MAX_WORKERS}, Enter={DEFAULT_WORKERS}]: ").strip()
        if not raw:
            worker_count = DEFAULT_WORKERS
        elif raw.isdigit() and 1 <= int(raw) <= MAX_WORKERS:
            worker_count = int(raw)
        elif raw.casefold() in {"q", "salir", "cancel"}:
            return None
        else:
            emit(f"  Escribe un número entre 1 y {MAX_WORKERS}.")

    chosen: list[dict[str, str]] = []
    for index in range(1, worker_count + 1):
        extra = ", a=mismo que el anterior" if chosen else ""
        pick = pick_model(f"Modelo para worker {index}/{worker_count} (número/filtro{extra}, q=cancelar): ")
        if pick == "__cancel__":
            return None
        if pick == "__all__":
            if not chosen:
                emit("  Primero elige el modelo del worker 1.")
                return None
            chosen.extend([chosen[-1]] * (worker_count - len(chosen)))
            break
        assert isinstance(pick, dict)
        chosen.append(pick)
    return {"orchestrator": orq, "workers": chosen}


def _call_ishyp(*args: str, binary: str | None = None) -> tuple[int, str]:
    exe = binary or ishyp_binary()
    if not exe:
        return 127, "El comando `ishyp` no está en PATH."
    try:
        proc = subprocess.run([exe, *args], capture_output=True, text=True, timeout=15)
        out = ((proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")).strip()
        return proc.returncode, out
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, str(exc)


def turn_on(
    choice: dict[str, Any],
    *,
    cfg_path: Path | None = None,
    ishyp_bin: str | None = None,
    emit: Callable[[str], None] = print,
) -> int:
    slots = slots_from_selection(choice)
    if not slots:
        emit("ISHYP · no se eligió ningún modelo; no se encendió nada.")
        return 1
    cfg = load_ishyp_config(cfg_path)
    cfg["dispatch"] = slots
    cfg["max_dispatch_concurrent"] = max(1, min(MAX_WORKERS, len(slots)))
    saved = save_ishyp_config(cfg, cfg_path)
    rc_start, out_start = _call_ishyp("start", binary=ishyp_bin)
    _call_ishyp("poke", binary=ishyp_bin)
    emit(f"ISHYP · modo segundo plano ENCENDIDO ({len(slots)} slot(s)) · {saved}")
    for slot in slots:
        emit(f"  · {slot['name']:<16} {slot['role']:<5} {slot['provider']}/{slot['model']}")
    emit("  Si abres `/ishyp` dentro de ISyCode, el monitor cede automáticamente a tu ventana.")
    emit("  Para apagarlo: isycode ishyp apagar  (o: isycode ishyp off)")
    if rc_start != 0 and out_start:
        emit(f"  Aviso monitor ishyp: {out_start.splitlines()[-1]}")
    return 0


def turn_off(
    *,
    cfg_path: Path | None = None,
    ishyp_bin: str | None = None,
    emit: Callable[[str], None] = print,
) -> int:
    cfg = load_ishyp_config(cfg_path)
    had = len(cfg.get("dispatch") or [])
    cfg["dispatch"] = []
    saved = save_ishyp_config(cfg, cfg_path)
    _call_ishyp("poke", binary=ishyp_bin)
    emit(f"ISHYP · modo segundo plano APAGADO (se limpiaron {had} slot(s)) · {saved}")
    emit("  El monitor ya no lanzará workers en segundo plano; `/ishyp` en ISyCode sigue disponible cuando quieras.")
    return 0


def show_status(
    *,
    cfg_path: Path | None = None,
    ishyp_bin: str | None = None,
    emit: Callable[[str], None] = print,
) -> int:
    cfg = load_ishyp_config(cfg_path)
    slots = cfg.get("dispatch") or []
    if slots:
        emit(f"ISHYP segundo plano: ENCENDIDO ({len(slots)} slot(s))")
        for slot in slots:
            model_info = (
                f"{slot['provider']}/{slot['model']}"
                if slot.get("provider") and slot.get("model")
                else slot.get("spec", "?")
            )
            emit(f"  · {slot.get('name', '?'):<16} {slot.get('role', 'any'):<5} {model_info}")
    else:
        emit("ISHYP segundo plano: APAGADO (solo trabajan las ventanas interactivas `/ishyp`)")
    rc, out = _call_ishyp("status", binary=ishyp_bin)
    if out:
        emit("")
        emit(out)
    return 0 if rc in {0, 127} else rc


def main(
    argv: list[str] | None = None,
    *,
    cfg_path: Path | None = None,
    ishyp_bin: str | None = None,
    models: list[dict[str, str]] | None = None,
    ask: Callable[[str], str] = input,
    emit: Callable[[str], None] = print,
) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if not arguments or arguments[0] in {"-h", "--help", "help"}:
        emit(USAGE.strip())
        return 0

    cmd = arguments[0].casefold()
    rest = arguments[1:]

    if cmd in {"apagar", "off", "stop"}:
        return turn_off(cfg_path=cfg_path, ishyp_bin=ishyp_bin, emit=emit)

    if cmd in {"status", "estado"}:
        return show_status(cfg_path=cfg_path, ishyp_bin=ishyp_bin, emit=emit)

    if cmd in {"encender", "on", "start"}:
        parser = argparse.ArgumentParser(prog="isycode ishyp encender", add_help=True)
        parser.add_argument("--count", type=int, default=None, help="Número de workers (1-4)")
        parser.add_argument("--models", default="", help="Lista proveedor/modelo separados por coma")
        parser.add_argument("--orchestrator", default="", help="Modelo proveedor/modelo para el orquestador")
        parser.add_argument("--plain", action="store_true", help="Wizard en texto plano en lugar del selector visual")
        try:
            ns = parser.parse_args(rest)
        except SystemExit as exc:
            return int(exc.code or 0)

        if ns.models:
            try:
                worker_models = [_parse_model_token(tok) for tok in ns.models.split(",") if tok.strip()]
                orq_model = _parse_model_token(ns.orchestrator) if ns.orchestrator.strip() else None
            except ValueError as exc:
                emit(str(exc))
                return 2
            return turn_on(
                {"orchestrator": orq_model, "workers": worker_models[:MAX_WORKERS]},
                cfg_path=cfg_path,
                ishyp_bin=ishyp_bin,
                emit=emit,
            )

        available = list(models) if models is not None else child_model_choices()
        if not available:
            emit("ISHYP · no hay modelos configurados en ISyCode. Configura un proveedor con `isycode setup` primero.")
            return 1

        use_textual = not ns.plain and sys.stdin.isatty() and sys.stdout.isatty() and ask is input
        choice = (
            _run_textual_picker(available, ns.count)
            if use_textual
            else _run_plain_wizard(available, ns.count, ask=ask, emit=emit)
        )
        if choice is None:
            emit("ISHYP · cancelado; no se encendió nada.")
            return 0
        return turn_on(choice, cfg_path=cfg_path, ishyp_bin=ishyp_bin, emit=emit)

    emit(f"Subcomando desconocido: {arguments[0]!r}\n\n{USAGE.strip()}")
    return 2
