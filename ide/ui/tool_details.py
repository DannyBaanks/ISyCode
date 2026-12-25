"""Readable details of a tool call: a console for what it printed and plain rows for the evidence.

Everything here is text from commands and models: it is escaped, never followed and never turned
into a link. The original data stays available as JSON next to it.
"""
from __future__ import annotations

import difflib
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


# --- syntax highlighting ------------------------------------------------------------------------------------
# Same VS Code Dark+ palette as the editor (ui/panels/editor.py CodeHighlighter),
# rendered as HTML spans for the cards. Pygments is already a ui dependency.
_SYNTAX_COLORS = {
    "Token.Keyword.Declaration": ("#569cd6", True, False),
    "Token.Keyword.Namespace": ("#c586c0", True, False),
    "Token.Keyword.Constant": ("#4fc1ff", False, False),
    "Token.Keyword.Type": ("#4ec9b0", False, False),
    "Token.Keyword": ("#c586c0", True, False),
    "Token.Name.Function.Magic": ("#569cd6", False, False),
    "Token.Name.Function": ("#dcdcaa", False, False),
    "Token.Name.Class": ("#4ec9b0", True, False),
    "Token.Name.Builtin.Pseudo": ("#569cd6", False, False),
    "Token.Name.Builtin": ("#4ec9b0", False, False),
    "Token.Name.Variable": ("#9cdcfe", False, False),
    "Token.Name.Attribute": ("#9cdcfe", False, False),
    "Token.Name.Tag": ("#569cd6", False, False),
    "Token.Name.Decorator": ("#dcdcaa", False, False),
    "Token.Name.Label": ("#9cdcfe", False, False),
    "Token.String.Doc": ("#6a9955", False, True),
    "Token.String.Escape": ("#d7ba7d", False, False),
    "Token.String.Interpol": ("#9cdcfe", False, False),
    "Token.String": ("#ce9178", False, False),
    "Token.Number": ("#b5cea8", False, False),
    "Token.Literal.Number": ("#b5cea8", False, False),
    "Token.Comment.Preproc": ("#c586c0", False, False),
    "Token.Comment": ("#6a9955", False, True),
    "Token.Operator.Word": ("#569cd6", True, False),
    "Token.Operator": ("#d4d4d4", False, False),
    "Token.Punctuation": ("#d4d4d4", False, False),
    "Token.Generic.Heading": ("#569cd6", True, False),
    "Token.Generic.Subheading": ("#4ec9b0", True, False),
    "Token.Generic.Strong": ("#dcdcaa", True, False),
    "Token.Generic.Emph": ("#ce9178", False, True),
    "Token.Generic.Inserted": ("#b5cea8", False, False),
    "Token.Generic.Deleted": ("#f44747", False, False),
    "Token.Literal": ("#ce9178", False, False),
}
_LEXER_BY_EXT = {
    ".md": "markdown", ".markdown": "markdown", ".py": "python", ".pyw": "python",
    ".json": "json", ".jsonl": "json", ".yaml": "yaml", ".yml": "yaml",
    ".toml": "ini", ".ini": "ini", ".sh": "bash", ".bash": "bash", ".zsh": "bash",
    ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript", ".cjs": "javascript",
    ".ts": "typescript", ".tsx": "typescript", ".rs": "rust", ".zig": "zig",
    ".c": "c", ".h": "c", ".cpp": "cpp", ".hpp": "cpp", ".cc": "cpp",
}


def _lexer_for(filename: str):
    """Lexer by extension, or None: an unknown extension stays plain, never guessed."""
    if not filename or not isinstance(filename, str):
        return None
    try:
        from pygments.lexers import TextLexer, get_lexer_by_name, get_lexer_for_filename
    except ImportError:
        return None
    lower = filename.lower()
    for ext, name in _LEXER_BY_EXT.items():
        if lower.endswith(ext):
            return get_lexer_by_name(name, stripnl=False)
    try:
        lexer = get_lexer_for_filename(filename, stripnl=False)
    except Exception:
        return None
    return None if isinstance(lexer, TextLexer) else lexer


def _token_style(token_type) -> str:
    name = str(token_type)
    while name:
        found = _SYNTAX_COLORS.get(name)
        if found:
            colour, bold, italic = found
            return (f"color:{colour};" + ("font-weight:600;" if bold else "")
                    + ("font-style:italic;" if italic else ""))
        name = name.rpartition(".")[0] if "." in name else ""
    return ""


def highlighted_lines(text: str, filename: str, limit: int = MAX_LINES):
    """One HTML string per line with syntax spans, or None if the language is unknown.

    Only the first ``limit`` lines are lexed, so a huge file cannot freeze the card;
    the caller says how many lines were left out.
    """
    lexer = _lexer_for(filename)
    if lexer is None:
        return None
    lines = text.splitlines()[:limit]
    out = [""] * len(lines)
    index = 0
    for token_type, value in lexer.get_tokens("\n".join(lines)):
        style = _token_style(token_type)
        pieces = value.split("\n")
        for offset, piece in enumerate(pieces):
            if offset:
                index += 1
            if index >= len(out):
                break
            if piece:
                escaped = html.escape(piece)
                out[index] += f'<span style="{style}">{escaped}</span>' if style else escaped
    return out


def code_html(text: str, filename: str, line_start: int = 1) -> str:
    """A read file: line numbers plus syntax colours (plain if the language is unknown)."""
    lines = text.splitlines()
    shown = highlighted_lines(text, filename)
    if shown is None:
        shown = [html.escape(line) for line in lines[:MAX_LINES]]
    rows = "".join(
        f'<tr><td align="right" style="color:{theme.TEXT_FAINT}; padding:1px 8px 1px 4px; '
        f'vertical-align:top;">{line_start + i}</td>'
        f'<td style="padding:1px 8px 1px 4px; vertical-align:top;">'
        f'<pre style="margin:0; white-space:pre-wrap; word-break:break-all; '
        f'font-family:{theme.MONO}; font-size:12px;">{line or " "}</pre></td></tr>'
        for i, line in enumerate(shown))
    cut = ""
    if len(lines) > MAX_LINES:
        cut = (f'<p style="margin:4px 0; color:{theme.TEXT_FAINT}; font-size:12px;">'
               f'… {len(lines) - MAX_LINES} líneas más en Ver JSON</p>')
    return (f'<table width="100%" cellpadding="0" cellspacing="0" '
            f'style="background-color:{theme.BG}; font-family:{theme.MONO}; font-size:12px;">'
            f'<tr><td width="7%"></td><td width="93%"></td></tr>{rows}</table>' + cut)


# --- side-by-side diff --------------------------------------------------------------------------------------
# Soft column tints for unchanged lines; changed lines use the theme diff colours.
_DEL_SOFT_BG = "#2a1d1f"
_ADD_SOFT_BG = "#1c2a20"


def side_by_side_rows(old: str, new: str, line_start: int = 1):
    """Aligned (old_no, old_text, new_no, new_text, changed) rows for an edit fragment.

    Line numbers start at ``line_start`` on both sides: the fragment replaces text
    beginning at that file line, so the new text begins there too. Added lines leave
    the left cell empty, removed lines the right one; numbers never repeat or skip
    on their own side.
    """
    old_lines, new_lines = old.splitlines(), new.splitlines()
    rows = []
    matcher = difflib.SequenceMatcher(a=old_lines, b=new_lines, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                rows.append((line_start + i1 + k, old_lines[i1 + k],
                             line_start + j1 + k, new_lines[j1 + k], False))
        elif tag == "delete":
            for k in range(i1, i2):
                rows.append((line_start + k, old_lines[k], None, None, True))
        elif tag == "insert":
            for k in range(j1, j2):
                rows.append((None, None, line_start + k, new_lines[k], True))
        else:  # replace: pair line by line, the longer side spills as delete/insert
            paired = min(i2 - i1, j2 - j1)
            for k in range(paired):
                rows.append((line_start + i1 + k, old_lines[i1 + k],
                             line_start + j1 + k, new_lines[j1 + k], True))
            for k in range(i1 + paired, i2):
                rows.append((line_start + k, old_lines[k], None, None, True))
            for k in range(j1 + paired, j2):
                rows.append((None, None, line_start + k, new_lines[k], True))
    return rows


def _diff_cell(number, text, *, changed, side, content=None):
    if text is None:
        return (f'<td style="background-color:{theme.BG};"></td>'
                f'<td style="background-color:{theme.BG};"></td>')
    if side == "old":
        bg = theme.DIFF_DEL_BG if changed else _DEL_SOFT_BG
        fg = theme.DIFF_DEL_FG if changed else theme.TEXT_DIM
    else:
        bg = theme.DIFF_ADD_BG if changed else _ADD_SOFT_BG
        fg = theme.DIFF_ADD_FG if changed else theme.TEXT_DIM
    # pre-wrap + break-all: an unbreakable line wraps inside its half instead of
    # imposing its width on the card (the column-overflow bug of 24 Dec).
    return (f'<td align="right" style="background-color:{bg}; color:{theme.TEXT_FAINT}; '
            f'padding:1px 6px 1px 4px; vertical-align:top;">{number}</td>'
            f'<td style="background-color:{bg}; color:{fg}; padding:1px 8px 1px 4px; vertical-align:top;">'
            f'<pre style="margin:0; white-space:pre-wrap; word-break:break-all; '
            f'font-family:{theme.MONO}; font-size:12px;">{content if content is not None else html.escape(text) or " "}</pre></td>')


def side_by_side_html(old: str, new: str, line_start: int = 1, *, real_lines: bool = True, filename: str = "") -> str:
    """Anterior (izquierda, rojo) | Nuevo (derecha, verde), con numeros de linea.

    One table, so both sides scroll together inside the card's detail area and the
    table takes the column width (100%), never the longest line's.
    """
    rows = side_by_side_rows(old, new, line_start)
    cut = ""
    if len(rows) > MAX_LINES:
        cut = (f'<p style="margin:4px 0; color:{theme.TEXT_FAINT}; font-size:12px;">'
               f'… {len(rows) - MAX_LINES} líneas más en Ver JSON</p>')
        rows = rows[:MAX_LINES]
    caption = ("líneas del archivo" if real_lines
               else "líneas del fragmento (esta edición no guardó su posición en el archivo)")
    head = (f'<tr><td colspan="2" style="background-color:{theme.DIFF_DEL_BG}; color:{theme.DIFF_DEL_FG}; '
            f'padding:3px 8px; font-size:12px;">Anterior</td>'
            f'<td colspan="2" style="background-color:{theme.DIFF_ADD_BG}; color:{theme.DIFF_ADD_FG}; '
            f'padding:3px 8px; font-size:12px;">Nuevo</td></tr>')
    # Syntax colours ride on top of the red/green column tints; unknown
    # extensions stay plain. Only the shown rows are lexed.
    old_html = highlighted_lines(old, filename)
    new_html = highlighted_lines(new, filename)
    def cell(number, text, changed, side, highlighted):
        content = None
        if highlighted is not None and number is not None:
            at = number - line_start
            if 0 <= at < len(highlighted):
                content = highlighted[at] or " "
        return _diff_cell(number, text, changed=changed, side=side, content=content)
    body = "".join(
        "<tr>" + cell(old_no, old_text, changed, "old", old_html)
        + cell(new_no, new_text, changed, "new", new_html) + "</tr>"
        for old_no, old_text, new_no, new_text, changed in rows)
    table = (f'<table width="100%" cellpadding="0" cellspacing="0" '
             f'style="font-family:{theme.MONO}; font-size:12px;">'
             f'<tr><td width="7%"></td><td width="43%"></td><td width="7%"></td><td width="43%"></td></tr>'
             f"{head}{body}</table>")
    note = (f'<p style="margin:2px 0 4px 0; color:{theme.TEXT_FAINT}; font-size:12px;">'
            f"{html.escape(caption)}</p>")
    return note + table + cut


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
    # The full previous text rides in the receipt only so the diff can show
    # it; dumping it again as a metadata row would bury the evidence.
    for holder in (left.get("proposal"), left.get("changeset")):
        if isinstance(holder, dict):
            holder.pop("before", None); holder.pop("after", None)
            for change in holder.get("files") or []:
                if isinstance(change, dict):
                    change.pop("before", None); change.pop("after", None)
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
    args = arguments if isinstance(arguments, dict) else {}
    receipt = evidence.get("proposal") if isinstance(evidence, dict) else None
    # A whole-file write carries no "old" in its arguments: the previous text
    # travels in the proposal receipt (UI copy only), or Anterior is empty
    # and an overwrite looks like a brand-new file.
    before = receipt.get("before") if isinstance(receipt, dict) else None
    edit_old = (args.get("old") if tool == "edit"
                else before if tool == "write" and isinstance(before, str)
                else "" if tool == "write" else None)
    edit_new = args.get("new") if tool == "edit" else args.get("content") if tool == "write" else None
    if command:
        printed.append(f'<span style="color:{theme.ACCENT}">$</span> <b>{html.escape(command)}</b>')
    elif isinstance(edit_old, str) and isinstance(edit_new, str):
        rest = {k: v for k, v in args.items() if k not in {"old", "new", "content"}}
        if rest:
            parts += [_section("Lo que pidió"), _rows([(label, value, "") for label, value in _flat(rest)])]
        # The real file line travels in the proposal receipt; older edits and
        # replays without it number the fragment and say so, never invent.
        start = receipt.get("line_start") if isinstance(receipt, dict) else None
        real = isinstance(start, int) and not isinstance(start, bool) and start >= 1
        parts += [_section("Cambio"),
                  side_by_side_html(edit_old, edit_new, start if real else 1, real_lines=real, filename=str(args.get('path') or ''))]
    elif arguments:
        parts += [_section("Lo que pidió"), _rows([(label, value, "") for label, value in _flat(arguments)])]
    faint = f'<span style="color:{theme.TEXT_FAINT}">'
    if stdout and tool == "read" and isinstance(args.get("path"), str):
        offset = args.get("offset")
        parts += [_section("Respuesta"),
                  code_html(stdout, args["path"], offset if type(offset) is int and offset >= 1 else 1)
                  + (f"\n{faint}… vista recortada</span>" if stdout_truncated else "")]
    elif stdout:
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
