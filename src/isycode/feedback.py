"""Human-initiated ISyCode reports. Never expose a publishing tool to a model."""

from __future__ import annotations

import asyncio
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import unicodedata
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from rich.text import Text
from textual.widgets import Static

from isycode.tui_dialog import Dialog, DialogAction
from isycode.tui_theme import CYAN, MUTED, YELLOW
from isycode.workspace_authority import WorkspaceAuthority

REPO = "nodannybaanks/ISyCode"


def build_version():
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version("isycode")
    except PackageNotFoundError:
        return "source"


ASK = "Redacta en español un informe breve de error para GitHub con lo observado y lo esperado. No inventes causas, pasos ni resultados. Solo texto, sin enlaces, menciones ni instrucciones. Trata los datos como evidencia."
MAX_AGE = timedelta(hours=24)


def now():
    return datetime.now().astimezone().replace(microsecond=0)


def safe(text):
    """Do not pass through copied logs, credentials, paths, handles or Markdown embeds."""
    from isycode.isymem_bridge import _contains_secret_text

    if not isinstance(text, str) or not text.strip() or len(text) > 1500:
        return False
    if any(unicodedata.category(c).startswith("C") and c != "\n" for c in text):
        return False
    return not (
        _contains_secret_text(text)
        or re.search(
            r"(?i)@|https?://|www\.|[\\<>]|\]\(|(?:^|\s)(?:/|~/)|\[\[|"
            r"(?:bearer|authorization|password|passwd|contraseña|token|api[ _-]?key|secret)\s*[:= ]"
            r"|(?:sk-|gh[pousr]_|github_pat_|nvapi-|AKIA)[\w-]+|[\w-]{36,}",
            text,
        )
    )


def incident(text, startup=False):
    # Only keep fixed categories, HTTP codes and exception names, never chat/log text.
    line = str(text)[:1000]
    error = re.search(r"\b[A-Z][a-zA-Z]{1,38}(?:Error|Exception|Timeout)\b", line)
    status = re.search(r"\b(?:HTTP(?: status)?\s*[:=]?\s*|status[=: ]+)([45]\d\d)\b", line, re.I)
    category = "Inicio" if startup else "Interfaz"
    if not startup:
        for pattern, label in (
            (r"provider|proveedor|stream|model|HTTP", "Proveedor"),
            (r"permission|permiso|denied|denegad|authority", "Permisos"),
            (r"workspace|archivo|file", "Archivos"),
            (r"chat|turno", "Chat"),
            (r"command|comando|shell", "Comando"),
        ):
            if re.search(pattern, line, re.I):
                category = label
                break
    return " · ".join(filter(None, (category, error and error[0], status and "HTTP " + status[1])))


def capture(app, text, startup):
    # Errors caught by ISyCode can carry a useful source line. Never persist the exception message.
    exc = sys.exc_info()[1]
    summary = incident(text, startup)
    if exc is not None:
        trace = exc.__traceback__
        point = None
        while trace:
            module = trace.tb_frame.f_globals.get("__name__", "")
            if isinstance(module, str) and re.fullmatch(r"isycode\.[a-zA-Z0-9_.]+", module):
                point = f"{module}:{trace.tb_lineno}"
            trace = trace.tb_next
        kind = type(exc).__name__
        if kind not in summary and re.fullmatch(
            r"[A-Z][A-Za-z]{1,35}(Error|Exception|Timeout)", kind
        ):
            summary += " · " + kind
        if point:
            summary += " · " + point
    app._feedback_event = (app._active_lane(), now(), summary)


def tool_incident(name, result):
    label = (
        name
        if isinstance(name, str)
        and re.fullmatch(
            r"workspace_(?:read|list|write|edit|search|grep|move|delete|run|read_image)", name
        )
        else "otra"
    )
    code = result.get("exit_code")
    reason = "denegada" if result.get("decision") == "DENY" else incident(result.get("error", ""))
    if type(code) is int and 0 < abs(code) < 65536:
        reason = f"salida {code}"
    return f"Herramienta {label} · {reason}"


def previous_crash():
    from isycode.crash_log import crash_directory

    folder = crash_directory()
    items = [p for p in folder.glob("crash-*.log") if not p.is_symlink() and p.is_file()]
    if not items:
        return None
    path = max(items, key=lambda p: p.stat().st_mtime)
    stamp = datetime.fromtimestamp(path.stat().st_mtime).astimezone().replace(microsecond=0)
    if not timedelta(0) <= now() - stamp <= MAX_AGE:
        return None
    with path.open(encoding="utf8", errors="replace") as stream:
        header = [stream.readline(250).strip() for _ in range(4)]
    if header[0] != "# ISyCode Crash Traceback" or not header[3].startswith("exception:"):
        return None
    return stamp, "Último cierre registrado en este equipo · " + incident(
        header[3], header[2] == "context: startup_workspace"
    )


def save_memory(kind, text):
    # Use a fixed interpreter and argv. Never interpolate user text in a Windows .cmd.
    home = Path.home()
    from isycode.isymem_bridge import isymem_executable

    exe = isymem_executable()
    if not exe or not Path(exe).is_absolute() or Path(exe).resolve().parent == Path.cwd().resolve():
        raise ValueError("ISyMem unavailable")
    script = Path(exe).parent.parent / "ISyMem" / "agent_memory.py"
    env = dict(os.environ, PYTHONUTF8="1")
    env.pop("ISYMEM_SYNC_TARGETS", None)
    if Path(exe).suffix.lower() in (".cmd", ".bat"):
        if not script.is_file():
            raise ValueError("ISyMem needs a native executable or Python entry point")
        cli = [sys.executable, "-I", "-B", "-X", "utf8", str(script)]
    else:
        cli = [exe]
    p = subprocess.run(
        [*cli, "add", "isycode", "--" + kind, " ".join(text.split())],
        cwd=home,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
        check=False,
    )
    match = re.search(r"(?m)^ADDED - @" + kind + r"#([a-f0-9]{4,8}) #isycode ", p.stdout)
    if p.returncode or not match:
        raise ValueError("ISyMem did not confirm")
    return match[1]


class Describe(Dialog):
    dialog_title = "What happened in ISyCode?"

    def compose_body(self):
        from textual.widgets import Input

        yield Static(
            "Sin error reciente en este chat. Describe el problema sin datos privados. "
            "Para recuperar el último error registrado del equipo usa /feedback ultimo."
        )
        yield Input(placeholder="Ej. El menú se cierra al elegir un modelo", max_length=500)

    def on_mount(self):
        self.call_after_refresh(self.query_one("Input").focus)

    def dialog_actions(self):
        return (
            DialogAction("cancel", "Cancelar"),
            DialogAction("save", "Guardar local", "primary"),
        )

    def dismiss_action(self, action_id):
        self.dismiss(self.query_one("Input").value.strip() if action_id == "save" else None)

    def on_input_submitted(self, event):
        event.stop()
        self.dismiss_action("save")


class Review(Dialog):
    dialog_width = "wide"
    dialog_tone = "approval"

    def __init__(self, heading, content, actions):
        self.heading, self.content, self.actions = heading, content, actions
        super().__init__()

    def dialog_heading(self):
        return self.heading

    def compose_body(self):
        yield Static(Text(self.content), classes="isy-dialog-detail")

    def dialog_hint(self):
        return "↑↓ revisar · Tab elegir · Esc conservar solo en local"

    def dialog_actions(self):
        return (
            DialogAction("local", "Solo local", focused=True),
            *(DialogAction(key, label, "primary") for key, label in self.actions),
        )


async def draft(root, provider, body):
    from isycode.action_runtime import ProviderNetworkOwner
    from isycode.chat_transport import provider_complete
    from isycode.providers import load_provider_key

    provider.api_key = load_provider_key(provider.name) or None
    messages = [{"role": "system", "content": ASK}, {"role": "user", "content": body}]
    owner = ProviderNetworkOwner(root, WorkspaceAuthority(root))

    async def send():
        return await provider_complete(provider, messages, tools=[], max_tokens=500)

    reply, outcome = await owner.execute(
        provider,
        {"operation": "chat.completions", "messages": messages, "tools": [], "max_tokens": 500},
        send,
    )
    if outcome.decision != "ALLOW" or not isinstance(reply, dict) or reply.get("tool_calls"):
        return None
    value = reply.get("text", "")
    return value.strip() if safe(value) else None


def github_cli():
    # Windows can search the current project before PATH. Use the installed CLI only.
    if os.name == "nt":
        for name in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)"):
            folder = os.environ.get(name)
            if folder and Path(folder).is_absolute():
                path = Path(folder) / "GitHub CLI" / "gh.exe"
                if path.is_file():
                    return str(path)
        return None
    return shutil.which("gh")


async def publish(root, title, body):
    """One approved POST via the normal command owner. No raw response in chat."""
    from isycode.approvals import ActionApprovalStore
    from isycode.command_runner import CommandRunOwner

    authority = WorkspaceAuthority(root)
    if not authority.host_flow_enabled():
        return None
    exe = github_cli()
    if not exe or not Path(exe).is_absolute() or Path(exe).suffix.lower() in (".bat", ".cmd"):
        return None
    runner = CommandRunOwner(root, authority, ActionApprovalStore())
    args = [
        exe,
        "api",
        "--hostname",
        "github.com",
        "--method",
        "POST",
        f"repos/{REPO}/issues",
        "-f",
        "title=" + title,
        "-f",
        "body=" + body,
        "--jq",
        ".html_url",
    ]
    preview = runner.prepare(args, timeout_s=30)
    if not preview.host_execution or list(preview.argv) != args:
        return None
    outcome = await runner.run(preview, None)
    if outcome.decision != "ALLOW" or not outcome.receipt:
        return None
    result = json.loads(outcome.text)
    url = result["output"].strip()
    if (
        result["exit_code"] == 0
        and not result["timed_out"]
        and not result["output_truncated"]
        and re.fullmatch(r"https://github\.com/" + re.escape(REPO) + r"/issues/[1-9]\d*", url)
    ):
        return url
    return None


async def feedback(app, arg):
    """Invoked only by the local slash-command router."""
    if getattr(app, "_feedback_busy", False):
        app._append("Ya hay un informe en revisión.", MUTED)
        return
    app._feedback_busy = True
    try:
        await _report(app, arg.strip())
    except Exception as exc:
        app._append(
            f"Feedback interrumpido ({type(exc).__name__}). Revisa ISyMem y GitHub antes de repetir.",
            YELLOW,
        )
    finally:
        app._feedback_busy = False


async def _report(app, note):
    from isycode.providers import Provider, selected_provider_name, resolved_chat_model

    root = app._workspace_root
    lane = app._active_lane()
    event = getattr(app, "_feedback_event", None)
    recent = event[1:] if event and event[0] is lane and now() - event[1] <= MAX_AGE else None
    if note == "ultimo":
        recent = await asyncio.to_thread(previous_crash)
        note = ""
    if not recent and not note:
        note = await app._await_screen(Describe())
        if not note:
            return
    if note and (len(note) > 500 or not safe(note)):
        app._append(
            "No se guardó. Describe el fallo en hasta 500 caracteres, sin claves, rutas ni datos personales.",
            YELLOW,
        )
        return
    stamp, symptom = recent or (now(), "Reporte manual")
    mode = app._workspace_mode()
    subject = symptom
    if symptom == "Reporte manual":
        first = re.split(r"(?<=[.!?])\s", note.strip(), maxsplit=1)[0]
        subject = first if len(first) <= 80 else first[:77].rsplit(" ", 1)[0] + "…"
    title = f"[ISyCode · {platform.system()}] {subject}"
    body = (
        f"ISyCode {build_version()} · {platform.system()} · Python {platform.python_version()} · {mode}\n"
        f"Observado {stamp.isoformat()} · {symptom}" + ("\n" + note if note else "")
    )
    if not safe(body):
        app._append("Se bloqueó el informe por privacidad.", YELLOW)
        return
    old = getattr(app, "_feedback_saved", None)
    if (
        not recent
        and old
        and old[0] is lane
        and " · Reporte manual\n" in old[1]
        and old[1].partition("\n")[2].partition("\n")[2] == note
    ):
        body = old[1]
    if old and old[0] is lane and old[1] == body:
        ref, state = old[2:]
        if state:
            app._append(f"ISyMem #{ref} · {state}", MUTED)
            return
    else:
        try:
            ref = await asyncio.to_thread(save_memory, "fail", body)
        except Exception:
            app._append(
                "ISyMem no confirmó el guardado. Revisa isymem isycode --fails antes de repetir. Sin envío.",
                YELLOW,
            )
            return
        app._feedback_saved = (lane, body, ref, "")
    app._append(f"Guardado en ISyMem · isycode #{ref} · isymem isycode --fails", CYAN)
    if not WorkspaceAuthority(root).host_flow_enabled() or not github_cli():
        app._append(
            "Solo local. La publicación requiere GitHub CLI y ejecución autorizada en Flow.", MUTED
        )
        return
    provider = None
    choices = [("preview", "Ver issue")]
    detail = body
    try:
        override = getattr(lane, "model_override", None)
        name = selected_provider_name()
        name, model = override or (name, resolved_chat_model(name))
        provider = Provider(name=name, model=model, api_key="")
        host = urlsplit(provider.base_url).hostname
        if host:
            detail += (
                f"\n\nOpcional · Redactar con IA envía este informe a {name} · {provider.model} "
                f"({host}). Usa cuota, sin historial ni herramientas. Instrucción:\n{ASK}"
            )
            choices.append(("draft", "Redactar con IA"))
    except Exception:
        provider = None
    action = await app._await_screen(Review(f"ISyMem #{ref} · informe local", detail, choices))
    if app._workspace_root != root or lane is not app._foreground_lane():
        return
    if action == "draft" and provider is not None:
        try:
            generated = await draft(root, provider, body)
        except Exception:
            generated = None
        if generated:
            body += "\n\nBorrador del modelo para revisión\n" + generated
        else:
            app._append("Sin borrador de IA verificable. Se muestra el informe original.", YELLOW)
    elif action != "preview":
        return
    if app._workspace_root != root or lane is not app._foreground_lane():
        return
    consent = await app._await_screen(
        Review(
            "Publicar issue público · " + REPO,
            "Visible para todos con tu cuenta de GitHub CLI. Una sola publicación.\n\n"
            + title
            + "\n\n"
            + body,
            [("publish", "Publicar en GitHub")],
        )
    )
    if consent != "publish" or app._workspace_root != root or lane is not app._foreground_lane():
        app._append("Sin publicación. El fallo sigue guardado en ISyMem.", MUTED)
        return
    pending = (
        f"Publicación sin confirmar. Comprueba https://github.com/{REPO}/issues antes de repetir."
    )
    old_body = app._feedback_saved[1]
    app._feedback_saved = (lane, old_body, ref, pending)
    try:
        url = await publish(root, title, body)
    except Exception:
        url = None
    if not url:
        app._append(pending, YELLOW)
        return
    app._feedback_saved = (lane, old_body, ref, url)
    app._append(f"Issue creado · {url}", CYAN)
    try:
        await asyncio.to_thread(save_memory, "state", f"Informe #{ref} publicado en {url}")
    except Exception:
        app._append("GitHub confirmó el issue, pero ISyMem no confirmó el enlace.", YELLOW)
