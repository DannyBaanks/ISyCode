"""Readable details of a tool call: a console for what it printed and plain rows for the evidence.

Everything here is text from commands and models: it is escaped, never followed and never turned
into a link. The original data stays available as JSON next to it.
"""
from __future__ import annotations

import html
import json
import re
import shlex

from . import theme

# Every terminal sequence. Only the colours are kept, the rest would move a cursor that is not here.
_ESCAPE = re.compile(r"\x1b\[([0-9;:?<=>]*)([ -/]*[@-~])|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[PX^_][^\x1b]*\x1b\\|\x1b[ -/]*[0-~]?")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_COLOURS = [theme.TEXT_FAINT, theme.ERR, theme.OK, theme.WARN, "#7aa2f7", "#c792ea", theme.ACCENT, theme.TEXT]
MAX_LINES = 600


def _colour(codes: list[int]) -> str | None:
    """Colour of an extended sequence (38;5;n or 38;2;r;g;b) after its 38."""
    if len(codes) >= 2 and codes[0] == 5:
        n = min(codes[1], 255)
        if n < 16:
            return _COLOURS[n % 8]
        if n < 232:
            n -= 16
            return "#" + "".join(f"{0 if v == 0 else 55 + 40 * v:02x}" for v in (n // 36, n // 6 % 6, n % 6))
        return "#" + f"{8 + 10 * (n - 232):02x}" * 3
    if len(codes) >= 4 and codes[0] == 2:
        return "#" + "".join(f"{min(255, v):02x}" for v in codes[1:4])
    return None


def _overwritten(line: str) -> str:
    """Progress bars redraw their line with a carriage return: only the last drawing counts."""
    return next((part for part in reversed(line.split("\r")) if part), "")


def plain_console(text: str) -> str:
    """What a terminal would leave on screen, without colours."""
    return "\n".join(_CONTROL.sub("", _ESCAPE.sub("", _overwritten(line))) for line in text.split("\n"))


def console_html(text: str) -> str:
    """Terminal text as HTML lines, with its own colours."""
    fg, bold, out = None, False, []
    for line in text.split("\n"):
        line, at = _overwritten(line), 0
        for match in [*_ESCAPE.finditer(line), None]:
            piece = _CONTROL.sub("", line[at:match.start() if match else len(line)])
            if piece:
                style = (f"color:{fg};" if fg else "") + ("font-weight:600;" if bold else "")
                piece = html.escape(piece)
                out.append(f'<span style="{style}">{piece}</span>' if style else piece)
            if match is None:
                break
            at = match.end()
            if match.group(2) != "m":
                continue
            codes = [int(code) if code.isdigit() and len(code) < 5 else 0 for code in re.split("[;:]", match.group(1) or "0")[:32]]
            while codes:
                code = codes.pop(0)
                if code == 0:
                    fg, bold = None, False
                elif code in (1, 22):
                    bold = code == 1
                elif code == 39:
                    fg = None
                elif 30 <= code <= 37 or 90 <= code <= 97:
                    fg = _COLOURS[code % 10]
                elif code in (38, 48):
                    found = _colour(codes)
                    del codes[:2 if codes[:1] == [5] else 4]
                    fg = found if code == 38 else fg
        out.append("\n")
    return "".join(out[:-1])


def _diff_html(text: str) -> str:
    rows = []
    for line in text.split("\n"):
        colour = (theme.TEXT_DIM if line.startswith(("+++", "---", "diff --git", "index ")) else theme.DIFF_HDR_FG if line.startswith("@@")
                  else theme.DIFF_ADD_FG if line.startswith("+") else theme.DIFF_DEL_FG if line.startswith("-") else "")
        rows.append(f'<span style="color:{colour}">{html.escape(line)}</span>' if colour else html.escape(line))
    return "\n".join(rows)


def output_html(text: str) -> str:
    """The output in the form that reads best: indented JSON, a coloured diff or the terminal itself."""
    text = text.strip("\n")
    lines = text.split("\n")
    cut = ""
    if text[:1] in ("{", "[") and text.rstrip()[-1:] in ("}", "]"):
        try:
            text = json.dumps(json.loads(text), ensure_ascii=False, indent=2)
            lines = text.split("\n")
        except (ValueError, RecursionError):
            pass
    if len(lines) > MAX_LINES:
        cut = f'<span style="color:{theme.TEXT_FAINT}">… {len(lines) - MAX_LINES} líneas antes</span>\n'
        text = "\n".join(lines[-MAX_LINES:])
    if "\x1b" not in text and re.search(r"^@@ .* @@", text, re.M) and re.search(r"^\+\+\+ ", text, re.M):
        return cut + _diff_html(plain_console(text))
    return cut + console_html(text)


# --- evidence ------------------------------------------------------------------------------------------------
_ACTORS = {"AGENT": "El agente", "HOST": "Tú, desde el IDE"}
_MODES = {"coder": "Coder", "plan": "Plan"}
_RUNTIMES = {"bash": "Bash en tu PC, con tus permisos", "linux_isolated": "Copia aislada en Linux, sin red",
             "layer_a": "Dentro del IDE", "layer_b": "WASM", "layer_c": "Máquina virtual"}
_APPROVALS = {"once": "Aprobado una vez", "conversation": "Permitido en esta conversación",
              "explicit_editor_save": "Lo guardaste en el editor"}
_OUTPUTS = {"none": "No imprimió nada", "reviewed": "La revisaste y se mandó al modelo", "kept": "No se mandó al modelo",
            "conversation": "Se mandó al modelo, permitido en esta conversación"}
_EVENTS = {"recorded": "Guardado en el registro del proyecto", "not_recorded": "No se pudo guardar en el registro",
           "not_attached": "Sin registro conectado"}
_STATUS = {"applied": "Aplicado", "pending": "Pendiente", "rejected": "Rechazado", "reverted": "Revertido", "blocked": "Bloqueado"}


def _known(table: dict, value) -> str:
    return table.get(value, value) if isinstance(value, str) else str(value)


def _flat(value, prefix=""):
    if isinstance(value, dict):
        for key, item in value.items():
            yield from _flat(item, f"{prefix} · {key}" if prefix else str(key))
    elif isinstance(value, list):
        if value:
            yield prefix, ", ".join(item if isinstance(item, str) else json.dumps(item, ensure_ascii=False) for item in value)
    elif value not in (None, ""):
        yield prefix, ("sí" if value else "no") if isinstance(value, bool) else str(value)


def evidence_rows(evidence: dict | None) -> list[tuple[str, str, str]]:
    """(label, value, tone) in the order a person asks. What it does not know keeps its own name."""
    left = json.loads(json.dumps(evidence if isinstance(evidence, dict) else {}, default=str))
    rows: list[tuple[str, str, str]] = []

    def take(key):
        return left.pop(key) if isinstance(left.get(key), dict) else {}

    policy, command, check = take("policy"), take("command"), take("verification")
    if "actor" in left:
        mode = policy.pop("mode", "")
        rows.append(("Quién", _known(_ACTORS, left.pop("actor")) + (f", en modo {_known(_MODES, mode)}" if mode else ""), ""))
    if "runtime" in policy:
        rows.append(("Dónde corrió", _known(_RUNTIMES, policy.pop("runtime")), ""))
    if "cwd" in command:
        rows.append(("Carpeta", str(command.pop("cwd")), ""))
    if "seconds" in command:
        rows.append(("Duración", f"{command.pop('seconds')} s", ""))
    if "allowed" in policy:
        allowed = policy.pop("allowed") is True
        rows.append(("Política", "Permitida" if allowed else "Bloqueada", "ok" if allowed else "err"))
        if allowed:  # The rule that allowed it is for whoever reads the JSON.
            policy.pop("reason", None)
        policy.pop("tool", None)
    for holder in (command, left):
        if isinstance(holder.get("approval"), str):
            rows.append(("Tu permiso", _known(_APPROVALS, holder.pop("approval")), ""))
    if isinstance(command.get("output"), str):
        rows.append(("Su salida", _known(_OUTPUTS, command.pop("output")), ""))
    for key in ("proposal", "changeset"):
        change = left.get(key)
        if isinstance(change, dict):
            paths = change.pop("paths", None) or [change.pop("path", "")]
            status = _known(_STATUS, change.pop("status", ""))
            rows.append(("Cambios", " · ".join(filter(None, (status, ", ".join(map(str, paths))))), "ok" if status == "Aplicado" else ""))
    if check:
        if check.get("status") == "NOT_DEMONSTRATED":
            rows.append(("Verificación", "Terminó, pero eso no demuestra que el resultado sea correcto", "warn"))
        else:
            rows.append(("Verificación", " ".join(str(value) for value in check.values()), "ok" if check.get("status") == "PASS" else "warn"))
    if "events" in left:
        events = left.pop("events")
        rows.append(("Registro", _known(_EVENTS, events), "warn" if events == "not_recorded" else ""))
    rows.extend((label, value, "") for part in (policy, command, left) for label, value in _flat(part))
    return rows


# --- the whole card -------------------------------------------------------------------------------------------
def _section(title: str) -> str:
    return f'<p style="margin:12px 0 4px 0; color:{theme.TEXT_FAINT}; font-size:12px;">{html.escape(title)}</p>'


def _console(content: str) -> str:
    return (f'<table width="100%" cellpadding="10" cellspacing="0"><tr><td style="background-color:{theme.BG};">'
            f'<pre style="margin:0; white-space:pre-wrap; font-family:{theme.MONO}; font-size:13px;">{content}</pre></td></tr></table>')


def _rows(rows) -> str:
    tones = {"ok": theme.OK, "warn": theme.WARN, "err": theme.ERR}
    return '<table cellpadding="3" cellspacing="0">' + "".join(
        f'<tr><td style="color:{theme.TEXT_DIM}; padding-right:18px; white-space:nowrap;">{html.escape(label)}</td>'
        f'<td style="color:{tones.get(tone, theme.TEXT)};">{html.escape(value)}</td></tr>' for label, value, tone in rows) + "</table>"


def command_line(tool: str, arguments) -> str:
    """The command of a tool that runs one, as the person would type it."""
    arguments = arguments if isinstance(arguments, dict) else {}
    if tool in {"bash", "host_bash"} and isinstance(arguments.get("command"), str):
        return arguments["command"]
    argv = arguments.get("argv")
    if tool == "run_command" and isinstance(argv, list) and all(isinstance(item, str) for item in argv):
        return shlex.join(argv)
    return ""


def details_html(tool: str, arguments, *, done=False, success=True, stdout="", stderr="", returncode=None, error_code="",
                 evidence=None, stdout_truncated=False, stderr_truncated=False) -> str:
    command = command_line(tool, arguments)
    parts, printed = [], []
    if command:
        printed.append(f'<span style="color:{theme.ACCENT}">$</span> <b>{html.escape(command)}</b>')
    elif arguments:
        parts += [_section("Lo que pidió"), _rows([(label, value, "") for label, value in _flat(arguments)])]
    faint = f'<span style="color:{theme.TEXT_FAINT}">'
    if stdout:
        printed.append(output_html(stdout) + (f"\n{faint}… vista recortada</span>" if stdout_truncated else ""))
    if stderr:  # many programs write their progress here: it is an error only when the command failed
        printed.append(f'<span style="color:{theme.TEXT_DIM if success else theme.ERR}">{output_html(stderr)}</span>'
                       + (f"\n{faint}… vista recortada</span>" if stderr_truncated else ""))
    if done and command and not stdout and not stderr:
        printed.append(f"{faint}Sin salida</span>")
    if printed:
        parts += [_section("Consola" if command else "Respuesta"), _console("\n".join(printed))]
    if done:
        rows = [("Resultado", "Correcto" if success else "Falló", "ok" if success else "err")]
        if command and returncode is not None:
            rows = [("Código de salida", str(returncode), "ok" if returncode == 0 else "err")]
        if error_code and error_code != "COMMAND_FAILED":
            rows.append(("Error", str(error_code), "err"))
        parts += [_section("Evidencia"), _rows(rows + evidence_rows(evidence))]
    return "".join(parts) or _rows([("Herramienta", tool, "")])
