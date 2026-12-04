"""/ishyp launch selector: the orchestrator's model, how many sub-agents, each sub-agent's model.

Same flow as the claude-dash swarm picker: one question per screen, a filter
box, Enter chooses, Esc goes back one step. Choosing a model here sends
nothing anywhere and changes no saved preference; it only pins the model of
the ISHYP lanes this launch opens.
"""
from __future__ import annotations

from rich.style import Style
from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Grid, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Input, OptionList, Static
from textual.widgets.option_list import Option

from isycode.ishyp_native import DEFAULT_WORKERS, MAX_WORKERS

NO_ORCHESTRATOR = "__none__"


def model_label(item: dict) -> str:
    try:
        from isycode.model_presentation import model_display_name
        from isycode.providers import PRESETS
        provider = PRESETS.get(item["provider"], {}).get("label", item["provider"])
        return f"{provider} · {model_display_name(item['model'])}"
    except Exception:
        return f"{item['provider']} · {item['model']}"


def launch_steps(count: int) -> list[str]:
    return ["orq", "count", *[f"w{index}" for index in range(1, count + 1)]]


class IshypLaunchScreen(ModalScreen[dict | None]):
    """Returns {"orchestrator": model|None, "workers": [model, ...]} or None when cancelled."""

    CSS = '''
    IshypLaunchScreen { align: center middle; background: #000000 58%; }
    #ishyp-card { width: 90; max-width: 96%; height: 80%; padding: 0 1; border: solid #718291; background: #000000; }
    #ishyp-heading { height: 1; text-style: bold; color: #edf1f5; }
    #ishyp-copy { height: auto; max-height: 3; color: #a9b5c2; }
    #ishyp-search { height: 3; margin: 0; }
    #ishyp-options { height: 1fr; min-height: 3; background: #000000; }
    #ishyp-options > .option-list--option-highlighted { background: #03252d; color: #38e1ee; }
    #ishyp-summary { height: auto; max-height: 4; color: #a9b5c2; border-top: solid #3f4d59; }
    #ishyp-foot { height: 1; color: #718291; }
    '''
    BINDINGS = [Binding("escape", "back", "Back"), Binding("a", "same_for_rest", "Same model for the rest", show=False)]

    def __init__(self, models: list[dict], count: int | None = None):
        super().__init__()
        self.models = [dict(item) for item in models]
        self.worker_count = max(1, min(MAX_WORKERS, count)) if count else None
        self.worker_count_from_command = self.worker_count is not None
        self.chosen_orchestrator: dict | None = None
        self.orq_chosen = False
        self.chosen_workers: list[dict] = []
        self.step_index = 0
        self.rows: list[tuple[str, dict | int | None]] = []

    # ------------------------------------------------------------ layout
    def compose(self) -> ComposeResult:
        with Vertical(id="ishyp-card", classes="isy-dialog"):
            yield Static("", id="ishyp-heading", markup=False)
            yield Static("", id="ishyp-copy", markup=False)
            yield Input(placeholder="Filtra modelo o proveedor…", id="ishyp-search")
            yield OptionList(id="ishyp-options")
            yield Static("", id="ishyp-summary", markup=False)
            yield Static("↑↓ mover · Enter elegir · Esc volver · a = mismo modelo para el resto",
                         id="ishyp-foot", markup=False)

    def on_mount(self) -> None:
        self._paint()

    @property
    def step_names(self) -> list[str]:
        return launch_steps(self.worker_count or DEFAULT_WORKERS)

    @property
    def current_step(self) -> str:
        return self.step_names[self.step_index]

    def _paint(self) -> None:
        step = self.current_step
        search = self.query_one("#ishyp-search", Input)
        heading = self.query_one("#ishyp-heading", Static)
        copy = self.query_one("#ishyp-copy", Static)
        options = self.query_one("#ishyp-options", OptionList)
        needle = search.value.strip().casefold()
        self.rows = []
        if step == "orq":
            heading.update("ISHYP · ¿qué modelo para el ORQUESTADOR?")
            copy.update("El orquestador audita cada commit y pide cambios; nunca edita. ISyCode (código, sin "
                        "modelo) arma los worktrees, trae el contexto del PR y hace commit/push. Nadie fusiona.")
            self.rows.append(("Sin orquestador · cada sub-agente audita y arregla", NO_ORCHESTRATOR))
            self.rows += [(model_label(m), m) for m in self.models if needle in model_label(m).casefold()]
        elif step == "count":
            heading.update("ISHYP · ¿cuántos sub-agentes?")
            copy.update("Cada sub-agente es una conversación que duerme sin gastar tokens hasta que un PR lo necesita.")
            self.rows = [(f"{n} sub-agente{'s' if n > 1 else ''}", n) for n in range(1, MAX_WORKERS + 1)
                            if not needle or needle in str(n)]
        else:
            index = int(step[1:])
            heading.update(f"ISHYP · ¿qué modelo para el sub-agente {index}? ({index}/{self.worker_count or DEFAULT_WORKERS})")
            copy.update("Arregla CI, conflictos y los cambios que pida el orquestador, solo dentro de su worktree.")
            self.rows = [(model_label(m), m) for m in self.models if needle in model_label(m).casefold()]
        options.clear_options()
        options.add_options([Option(Text(label), id=str(i)) for i, (label, _) in enumerate(self.rows)])
        if self.rows:
            options.highlighted = 0
        self.query_one("#ishyp-summary", Static).update(self._summary())
        search.display = step != "count"
        (search if step != "count" else options).focus()

    def _summary(self) -> str:
        orq = ("sin orquestador" if self.orq_chosen and self.chosen_orchestrator is None
               else model_label(self.chosen_orchestrator) if self.chosen_orchestrator else "—")
        workers = ", ".join(model_label(m) for m in self.chosen_workers) or "—"
        return f"Orquestador: {orq}\nSub-agentes ({self.worker_count or '?'}): {workers}"

    # ------------------------------------------------------------ events
    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "ishyp-search":
            self._paint()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        options = self.query_one("#ishyp-options", OptionList)
        if self.rows:
            self._choose(options.highlighted or 0)

    def on_key(self, event) -> None:
        if event.key in {"down", "up"} and self.focused is self.query_one("#ishyp-search", Input):
            options = self.query_one("#ishyp-options", OptionList)
            options.focus()                  # first arrow only enters the list, like the swarm picker
            event.stop()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self._choose(int(event.option.id))

    def _choose(self, index: int) -> None:
        if not 0 <= index < len(self.rows):
            return
        _, value = self.rows[index]
        step = self.current_step
        if step == "orq":
            self.chosen_orchestrator = None if value == NO_ORCHESTRATOR else value
            self.orq_chosen = True
            if self.worker_count_from_command:
                self.step_index += 1               # count came with the command: skip its screen
        elif step == "count":
            self.worker_count = int(value)
        else:
            self.chosen_workers = self.chosen_workers[: int(step[1:]) - 1] + [value]
        self._advance()

    def _advance(self) -> None:
        self.step_index += 1
        if self.step_index >= len(self.step_names):
            self.dismiss({"orchestrator": self.chosen_orchestrator, "workers": list(self.chosen_workers)})
            return
        self.query_one("#ishyp-search", Input).value = ""
        self._paint()

    def action_same_for_rest(self) -> None:
        """`a` on a sub-agent screen: the highlighted model for this one and every one after it."""
        if not self.current_step.startswith("w") or not self.rows:
            return
        if self.focused is self.query_one("#ishyp-search", Input):
            return                           # typing "a" in the filter is just a letter
        index = self.query_one("#ishyp-options", OptionList).highlighted or 0
        model = self.rows[index][1]
        total = self.worker_count or DEFAULT_WORKERS
        self.chosen_workers = self.chosen_workers[: int(self.current_step[1:]) - 1]
        self.chosen_workers += [model] * (total - len(self.chosen_workers))
        self.dismiss({"orchestrator": self.chosen_orchestrator, "workers": list(self.chosen_workers)})

    def action_back(self) -> None:
        if self.step_index == 0:
            self.dismiss(None)
            return
        self.step_index -= 1
        if self.current_step == "count" and self.worker_count_from_command:
            self.step_index -= 1
        self.query_one("#ishyp-search", Input).value = ""
        self._paint()


def _fmt_elapsed(seconds: int | None) -> str:
    if seconds is None:
        return ""
    mins, secs = divmod(max(0, int(seconds)), 60)
    return f"{mins}m {secs:02d}s" if mins else f"{secs}s"


def _ascii_pipe(direction: str, frame: int, *, width: int = 10, reduced: bool = False) -> str:
    """Animated pure-ASCII transfer wire (no circles): 'out' (ORQ->worker), 'in' (worker->ORQ), 'idle'."""
    if direction == "idle":
        return "+" + "-" * (width - 1)
    if reduced:
        return ("+" + "-" * (width - 2) + ">") if direction == "out" else ("<" + "-" * (width - 2) + "+")
    pos = frame % max(1, width - 2)
    if direction == "out":
        track = ["-"] * width
        track[0] = "+"
        track[-1] = ">"
        idx = 1 + pos
        if idx < width - 1:
            track[idx] = ">"
        if idx + 1 < width - 1:
            track[idx + 1] = ">"
        return "".join(track)
    track = ["-"] * width
    track[0] = "<"
    track[-1] = "+"
    idx = (width - 2) - pos
    if idx > 0:
        track[idx] = "<"
    if idx - 1 > 0:
        track[idx - 1] = "<"
    return "".join(track)


def _styled_activity_line(out: Text, line: str) -> None:
    """Style one agent output/call line with diff highlights and ASCII tool markers (no circles)."""
    if line.startswith("+") and not line.startswith("+++"):
        out.append(" " + line[:136] + " ", style=Style(color="#77d8b0", bgcolor="#103b1e"))
    elif line.startswith("-") and not line.startswith("---"):
        out.append(" " + line[:136] + " ", style=Style(color="#f87171", bgcolor="#4a1216"))
    elif line.startswith("$ "):
        out.append("$ ", style="bold #38e1ee")
        out.append(line[2:136], style="bold #38e1ee")
    elif line.startswith("Diff · "):
        out.append("~~ ", style="bold #bb8cff")
        out.append(line[:136], style="bold #bb8cff")
    elif line.startswith(("Tool ", "Command ", "✓ ", "Bash(", "Edit(", "Read(", "Write(")):
        out.append(">> ", style="bold #77d8b0")
        out.append(line[:136], style="bold #edf1f5")
    elif line.startswith("... "):
        out.append(".. ", style="#718291")
        out.append(line[4:136], style="italic #718291")
    else:
        out.append("| ", style="#515d6b")
        out.append(line[:136], style="#dce4ee")


class _IshypActionStatic(Static):
    """Static line that forwards [Abrir] / [Flow] / [Parar] link clicks to IshypPanel."""

    @property
    def link_style(self) -> Style:
        """Keep each link's explicit foreground color (never overwrite with white or transparent)."""
        return Style(underline=True)

    @property
    def link_style_hover(self) -> Style:
        return Style(bold=True, underline=True, bgcolor="#1e324a")

    def __init__(self, panel: "IshypPanel", *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._panel = panel

    def action_open_worker(self, name: str) -> None:
        self._panel.action_open_worker(name)

    def action_change_model(self, name: str) -> None:
        self._panel.action_change_model(name)

    def action_restart_worker(self, name: str) -> None:
        self._panel.action_restart_worker(name)

    def action_supervise(self) -> None:
        self._panel.action_supervise()

    def action_stop_worker(self, name: str) -> None:
        self._panel.action_stop_worker(name)

    def action_toggle_flow(self, name: str) -> None:
        self._panel.action_toggle_flow(name)


def _agent_display_title(w: dict) -> str:
    """'ISHYP 1 - GLM 5.3' or 'ORQ - GPT 6 Luna' (falls back to title when no model)."""
    short = (w.get("short_model") or "").strip()
    if not short and w.get("model"):
        from isycode.ishyp_native import short_model_name
        short = short_model_name(w["model"])
    return f"{w['title']} - {short}" if short else w["title"]


class _IshypWorkerTile(Vertical):
    """One bordered live agent box inside the full-screen /ishyp mosaic."""

    DEFAULT_CSS = '''
    _IshypWorkerTile {
        height: 100%;
        width: 100%;
        min-height: 6;
        padding: 0 1;
        border: round #3f4d59;
        background: #14161c;
        color: #edf1f5;
    }
    _IshypWorkerTile.-span-full { column-span: 2; }
    _IshypWorkerTile.-working { border: round #77d8b0; background: #151922; }
    _IshypWorkerTile.-retrying { border: round #f5a97f; }
    _IshypWorkerTile.-blocked { border: round #f56c6c; }
    _IshypWorkerTile.-selected { border: heavy #38bdf8; background: #122136; }
    _IshypWorkerTile > .ishyp-tile-wire { height: 1; }
    _IshypWorkerTile > .ishyp-tile-scroll {
        height: 1fr;
        min-height: 2;
        scrollbar-size-vertical: 1;
        background: transparent;
    }
    _IshypWorkerTile > .ishyp-tile-scroll > Static { width: 100%; height: auto; }
    _IshypWorkerTile > .ishyp-tile-foot { height: 1; width: 100%; }
    '''

    def __init__(self, panel: "IshypPanel", worker_name: str):
        super().__init__()
        self._panel = panel
        self.worker_name = worker_name
        self._wire = Static("", markup=False, classes="ishyp-tile-wire")
        self._log = Static("", markup=False)
        self._scroll = VerticalScroll(self._log, classes="ishyp-tile-scroll")
        self._foot = _IshypActionStatic(panel, "", markup=False, classes="ishyp-tile-foot")
        self._last_body = Text()
        self._last_log_sig = ""

    def compose(self) -> ComposeResult:
        yield self._wire
        yield self._scroll
        yield self._foot

    def on_click(self, event) -> None:
        if getattr(event, "style", None) and event.style.meta.get("@click"):
            return
        self._panel.select_worker(self.worker_name)

    def paint_worker(self, w: dict, *, icon: str, link_dir: str = "idle",
                     link_note: str = "", frame: int = 0, reduced: bool = False,
                     selected: bool = False) -> None:
        from isycode.ishyp_native import STATE_LABEL
        state = w.get("state", "sleeping")
        self.set_class(state in {"working", "closing"}, "-working")
        self.set_class(state == "retrying", "-retrying")
        self.set_class(state == "blocked", "-blocked")
        self.set_class(selected, "-selected")

        display_name = _agent_display_title(w)
        title = Text()
        title.append("* " if state in {"working", "closing"} else "z ",
                     style="bold #f5a97f" if state in {"working", "closing"} else "#718291")
        title.append(display_name, style="bold #38bdf8" if selected else "bold #edf1f5")
        if w.get("flow"):
            title.append("  [FLOW]", style="bold #77d8b0")
        if w.get("job_label"):
            title.append("  " + w["job_label"], style="#bb8cff")
        if selected:
            title.append("  [SELECCIONADO]", style="bold #38bdf8")
        self.border_title = title

        # 1. Top animated ASCII wire strip
        wire_line = Text()
        wire = _ascii_pipe(link_dir, frame, width=9, reduced=reduced)
        wire_style = (
            "bold #38e1ee" if link_dir == "out"
            else "bold #f5a97f" if link_dir == "in" and link_note.startswith("permiso")
            else "bold #77d8b0" if link_dir == "in"
            else "#3f4d59"
        )
        wire_line.append("ORQ ", style="#38e1ee" if link_dir != "idle" else "#515d6b")
        wire_line.append(wire, style=wire_style)
        wire_line.append(" " + w["title"], style="bold #edf1f5" if link_dir != "idle" else "#718291")
        if link_note:
            wire_line.append(f" [{link_note}]", style="#f5a97f" if link_note.startswith("permiso") else "#bb8cff")
        self._wire.update(wire_line)

        # 2. Isolated scrollable output log for THIS worker only
        log_text = Text()
        activity = w.get("activity") or []
        if activity:
            for idx, ln in enumerate(activity):
                if idx:
                    log_text.append("\n")
                _styled_activity_line(log_text, ln)
        elif state == "retrying" and w.get("error"):
            log_text.append("! " + w["error"][:120], style="#f5a97f")
        else:
            log_text.append(f"{icon.strip()} esperando PR", style="#718291")

        log_sig = log_text.plain
        self._log.update(log_text)
        if log_sig != self._last_log_sig:
            self._last_log_sig = log_sig
            if self._scroll.is_mounted:
                self._scroll.scroll_end(animate=False)

        # 3. Bottom status + action links
        foot_line = Text()
        state_lbl = STATE_LABEL.get(state, state.upper())
        elapsed = _fmt_elapsed(w.get("elapsed"))
        foot_color = "#77d8b0" if state in {"working", "closing"} else "#f5a97f" if state == "retrying" else "#718291"
        foot_line.append(f"{icon.strip()} {state_lbl}", style=foot_color)
        if elapsed:
            foot_line.append(f" · {elapsed}", style="#e5c07b")
        name = w["name"]
        foot_line.append("  ")
        foot_line.append("[Abrir]", style=Style(color="#38e1ee", underline=True, meta={"@click": f"open_worker({name!r})"}))
        foot_line.append(" ")
        foot_line.append("[Modelo]", style=Style(color="#bb8cff", underline=True, meta={"@click": f"change_model({name!r})"}))
        if w.get("stopped") or state == "blocked":
            foot_line.append(" ")
            foot_line.append("[Reiniciar]", style=Style(color="#77d8b0", bold=True, underline=True,
                                                        meta={"@click": f"restart_worker({name!r})"}))
        if w.get("role") != "audit":
            foot_line.append(" ")
            flow_on = bool(w.get("flow"))
            flow_lbl = "[Flow: ON]" if flow_on else "[Flow: OFF]"
            flow_color = "#77d8b0" if flow_on else "#a9b5c2"
            foot_line.append(flow_lbl, style=Style(color=flow_color, bold=flow_on, underline=True,
                                                   meta={"@click": f"toggle_flow({name!r})"}))
        foot_line.append(" ")
        stop_label = "[Parar]" if w.get("role") == "audit" else "[Parar e informar al orquestador]"
        foot_line.append(stop_label, style=Style(color="#f5a97f", underline=True, meta={"@click": f"stop_worker({name!r})"}))
        self._foot.update(foot_line)

        combined = Text()
        combined.append_text(title)
        combined.append("\n")
        combined.append_text(wire_line)
        combined.append("\n")
        combined.append_text(log_text)
        combined.append("\n")
        combined.append_text(foot_line)
        self._last_body = combined


class _IshypOrqBox(Vertical):
    """Top full-width orchestrator box with its own isolated scrollable output stream."""

    DEFAULT_CSS = '''
    _IshypOrqBox {
        height: 1fr;
        min-height: 5;
        max-height: 38%;
        padding: 0 1;
        margin-bottom: 1;
        border: round #38e1ee;
        background: #131820;
        color: #edf1f5;
    }
    _IshypOrqBox.-working { border: round #77d8b0; background: #141c24; }
    _IshypOrqBox.-selected { border: heavy #38bdf8; background: #122136; }
    _IshypOrqBox.-compact { height: auto; min-height: 3; max-height: 4; }
    _IshypOrqBox > .ishyp-orq-top { height: 1; width: 100%; }
    _IshypOrqBox > .ishyp-orq-scroll {
        height: 1fr;
        min-height: 2;
        scrollbar-size-vertical: 1;
        background: transparent;
    }
    _IshypOrqBox > .ishyp-orq-scroll > Static { width: 100%; height: auto; }
    '''

    def __init__(self, panel: "IshypPanel"):
        super().__init__()
        self._panel = panel
        self._orq_name: str | None = None
        self._top = _IshypActionStatic(panel, "", markup=False, classes="ishyp-orq-top")
        self._log = Static("", markup=False)
        self._scroll = VerticalScroll(self._log, classes="ishyp-orq-scroll")
        self._last_text = Text()
        self._last_log_sig = ""

    def compose(self) -> ComposeResult:
        yield self._top
        yield self._scroll

    def on_click(self, event) -> None:
        if getattr(event, "style", None) and event.style.meta.get("@click"):
            return
        if self._orq_name:
            self._panel.select_worker(self._orq_name)

    def paint_orq(self, orq: dict | None, *, icon: str, state_word: str,
                  working: int, alive_count: int, selected: bool = False) -> None:
        from isycode.ishyp_native import STATE_LABEL
        self._orq_name = orq["name"] if orq is not None else None
        self.set_class(orq is None, "-compact")
        is_working = bool(orq and orq.get("state") in {"working", "closing"})
        self.set_class(is_working, "-working")
        self.set_class(selected and orq is not None, "-selected")

        title = Text()
        title.append("[*] ", style="bold #38e1ee")
        if orq is not None:
            title.append(f"ISHYP · {_agent_display_title(orq)}", style="bold #38bdf8" if selected else "bold #edf1f5")
        else:
            title.append("ISHYP · orquestador ISyCode", style="bold #edf1f5")
        title.append(f" · {state_word}", style="bold #77d8b0" if working else "#a9b5c2")
        title.append(f" · {working}/{alive_count} activos", style="#bb8cff")
        if selected and orq is not None:
            title.append("  [SELECCIONADO]", style="bold #38bdf8")
        self.border_title = title

        top = Text()
        if orq is not None:
            top.append(f"{icon} {_agent_display_title(orq)} ", style="bold #38e1ee")
            top.append(STATE_LABEL.get(orq["state"], orq["state"].upper()),
                       style="#77d8b0" if is_working else "#718291")
            if orq.get("job_label"):
                top.append(f" · {orq['job_label']}", style="#bb8cff")
            elapsed = _fmt_elapsed(orq.get("elapsed"))
            if elapsed:
                top.append(f" · {elapsed}", style="#e5c07b")
            oname = orq["name"]
            top.append("  ")
            top.append("[Abrir]", style=Style(color="#38e1ee", underline=True, meta={"@click": f"open_worker({oname!r})"}))
            top.append(" ")
            top.append("[Modelo]", style=Style(color="#bb8cff", underline=True, meta={"@click": f"change_model({oname!r})"}))
            top.append(" ")
            top.append("[Supervisar]", style=Style(color="#77d8b0", underline=True, meta={"@click": "supervise()"}))
            top.append(" ")
            top.append("[Parar]", style=Style(color="#f5a97f", underline=True, meta={"@click": f"stop_worker({oname!r})"}))
        else:
            top.append("Sin orquestador auditor · cada sub-agente audita y arregla en su caja", style="#a9b5c2")
        self._top.update(top)

        self._scroll.display = orq is not None
        log_text = Text()
        if orq is not None:
            activity = orq.get("activity") or []
            if activity:
                for idx, ln in enumerate(activity):
                    if idx:
                        log_text.append("\n")
                    _styled_activity_line(log_text, ln)
            elif orq.get("state") == "retrying" and orq.get("error"):
                log_text.append("! " + orq["error"][:120], style="#f5a97f")
            else:
                log_text.append(f"{icon.strip()} esperando auditoría", style="#718291")
            sig = log_text.plain
            self._log.update(log_text)
            if sig != self._last_log_sig:
                self._last_log_sig = sig
                if self._scroll.is_mounted:
                    self._scroll.scroll_end(animate=False)

        combined = Text()
        combined.append_text(title)
        combined.append("\n")
        combined.append_text(top)
        if log_text.plain:
            combined.append("\n")
            combined.append_text(log_text)
        self._last_text = combined


class IshypPanel(Vertical):
    """Full-screen live /ishyp mosaic dashboard: isolated scrollable boxes for ORQ and each worker."""

    DEFAULT_CSS = '''
    IshypPanel {
        height: 1fr;
        width: 1fr;
        margin: 0;
        padding: 0 1;
        border: round #514d5a;
        background: #0d0f14;
        color: #edf1f5;
    }
    #ishyp-mosaic-grid {
        layout: grid;
        grid-size: 2;
        grid-columns: 1fr 1fr;
        grid-rows: 1fr;
        grid-gutter: 0 1;
        height: 2fr;
        min-height: 6;
    }
    #ishyp-mosaic-grid.-single {
        grid-size: 1;
        grid-columns: 1fr;
    }
    #ishyp-mosaic-footer {
        height: auto;
        max-height: 4;
        margin-top: 0;
        padding: 0 1;
        color: #a9b5c2;
    }
    '''

    def __init__(self, runner):
        super().__init__()
        self.runner = runner
        self.frame = 0
        self.timer = None
        self._orq_box = _IshypOrqBox(self)
        self._grid = Grid(id="ishyp-mosaic-grid")
        self._footer = Static("", id="ishyp-mosaic-footer", markup=False)
        self._tiles: dict[str, _IshypWorkerTile] = {}
        self.selected_worker: str | None = None
        self._last_summary_text = Text()

    def compose(self) -> ComposeResult:
        yield self._orq_box
        yield self._grid
        yield self._footer

    def on_mount(self) -> None:
        self.repaint()
        self.timer = self.set_interval(0.4, self.tick)

    def on_unmount(self) -> None:
        if self.timer is not None:
            self.timer.stop()
            self.timer = None

    def tick(self) -> None:
        from isycode.ishyp_native import panel_animates
        workers, _ = self.runner.snapshot()
        if panel_animates(workers, bool(getattr(self.app, "_reduced_motion", False))):
            self.frame += 1
        self.repaint()

    def summary_text(self) -> Text:
        """Plain summary representation for tests and accessibility (never overrides Vertical.render)."""
        return self._last_summary_text

    def repaint(self) -> None:
        from isycode.ishyp_native import (
            RECENT_KEEP, RESULT_TAG, SLEEP_FRAMES, STATIC_ICON, WORK_FRAMES_ASCII,
        )
        workers, recent = self.runner.snapshot()
        reduced = bool(getattr(self.app, "_reduced_motion", False))
        working = sum(1 for w in workers if w["state"] in {"working", "closing"})
        alive = [w for w in workers if w["state"] != "stopped"]
        orq = next((w for w in workers if w.get("role") == "audit"), None)
        fixers = [w for w in workers if w is not orq]
        state_word = ("trabajando" if working else "esperando PRs") if alive else "parado"

        sync_cat = getattr(self.app, "_sync_ishyp_cat_activity", None)
        if callable(sync_cat):
            sync_cat()

        pending_access = {
            entry.get("worker"): entry
            for entry in getattr(self.runner, "access_log", []) or []
            if entry.get("decision") == "pending"
        }

        def _icon(w: dict) -> str:
            if w["state"] == "sleeping" and not reduced:
                return SLEEP_FRAMES[self.frame % len(SLEEP_FRAMES)]
            if w["state"] in {"working", "closing"} and not reduced:
                return WORK_FRAMES_ASCII[self.frame % len(WORK_FRAMES_ASCII)].ljust(3)
            return STATIC_ICON.get(w["state"], "?? ")

        # 1. Orchestrator box (with its own isolated output stream)
        self._orq_box.paint_orq(
            orq,
            icon=_icon(orq) if orq is not None else "-- ",
            state_word=state_word,
            working=working,
            alive_count=len(alive),
            selected=bool(orq is not None and self.selected_worker == orq["name"]),
        )

        # 2. Worker mosaic tiles (2 columns, or 1 if only 1 worker) with animated ASCII transfer wires
        tile_workers = fixers if fixers else workers
        self._grid.set_class(len(tile_workers) <= 1, "-single")
        odd_last = len(tile_workers) > 1 and (len(tile_workers) % 2 == 1)
        for idx, w in enumerate(tile_workers):
            name = w["name"]
            tile = self._tiles.get(name)
            if tile is None:
                tile = _IshypWorkerTile(self, name)
                self._tiles[name] = tile
                if self._grid.is_mounted:
                    self._grid.mount(tile)
            tile.set_class(odd_last and idx == len(tile_workers) - 1, "-span-full")
            access = pending_access.get(w["title"])
            if access is not None:
                link_dir, link_note = "in", f"permiso:{access.get('kind', 'req')}"
            elif w["state"] == "closing":
                link_dir, link_note = "in", "entregando"
            elif w["state"] == "working":
                link_dir, link_note = "out", w.get("job_label") or "activo"
            else:
                link_dir, link_note = "idle", ""
            tile.paint_worker(w, icon=_icon(w), link_dir=link_dir, link_note=link_note,
                              frame=self.frame, reduced=reduced,
                              selected=(self.selected_worker == name))

        # 3. Compact footer with selected target, recent jobs & latest event
        foot = Text()
        foot.append("[*] " if working else "[z] ", style="#77d8b0" if working else "#718291")
        foot.append(f"{working}/{len(alive)} corriendo", style="bold #edf1f5" if working else "#718291")
        sel_w = next((w for w in workers if w["name"] == self.selected_worker), None)
        if sel_w is not None:
            foot.append("  ·  Destino: ", style="#a9b5c2")
            foot.append(_agent_display_title(sel_w), style="bold #38bdf8")
            foot.append(" (escribe abajo para enviarle mensaje · Esc deselecciona)", style="#718291")
        else:
            events = getattr(self.runner, "events", None) or []
            if events:
                foot.append("  ·  " + events[-1][:110], style="#38e1ee")
        if recent:
            tag_colors = {"approved": "#77d8b0", "fixed": "#77d8b0", "changes": "#e5c07b",
                          "blocked": "#f87171", "skipped": "#f5a97f", "released": "#9aa3ad"}
            for r in recent[-min(2, RECENT_KEEP):][::-1]:
                raw_note = " ".join((r.get("note") or "").split())
                if len(raw_note) > 220:
                    raw_note = raw_note[:219].rstrip() + "…"
                tag = RESULT_TAG.get(r["result"], r["result"].upper())
                foot.append("\n  ")
                foot.append(f"[{tag}]", style=f"bold {tag_colors.get(r['result'], '#edf1f5')}")
                foot.append(f" {r['label']} · {r['title']}", style="bold #edf1f5")
                if raw_note:
                    foot.append(f" · {raw_note}", style="#c5d0dc")
        self._footer.update(foot)

        # Combined snapshot text for accessibility / test inspection
        combined = Text()
        combined.append_text(self._orq_box._last_text)
        for w in tile_workers:
            combined.append("\n")
            tile = self._tiles.get(w["name"])
            if tile is not None:
                combined.append_text(tile._last_body)
        combined.append("\n")
        combined.append_text(foot)
        self._last_summary_text = combined

    def select_worker(self, name: str | None) -> None:
        if name is not None and name not in self.runner.workers:
            return
        self.selected_worker = name
        self.app._ishyp_selected_worker = name
        self.repaint()
        try:
            from isycode.tui_composer import PromptArea
            self.app.query_one("#prompt-input", PromptArea).focus()
        except Exception:
            pass

    def action_toggle_flow(self, name: str) -> None:
        if name not in self.runner.workers:
            return
        self.runner.toggle_worker_flow(name)
        self.repaint()

    def action_open_worker(self, name: str) -> None:
        from isycode.conversation_lane import open_lane
        worker = self.runner.workers.get(name)
        if worker is None:
            return
        app = self.app
        current_key = getattr(app, "_foreground_key", "")
        if current_key and not current_key.startswith("ishyp:"):
            app._ishyp_return_lane_key = current_key
        lane = worker.lane or open_lane(app, worker.lane_key)
        worker.lane = lane
        lane.title = worker.title
        app._show_lane(lane)
        set_activity = getattr(app, "_set_activity", None)
        if callable(set_activity):
            from isycode.tui_theme import CYAN
            set_activity(
                f"ISHYP · {worker.title} · Esc vuelve al chat (no cancela al agente)",
                CYAN,
            )

    def action_change_model(self, name: str) -> None:
        if name not in self.runner.workers:
            return
        change = getattr(self.app, "_ishyp_change_model", None)
        if callable(change):
            change(name)

    def action_restart_worker(self, name: str) -> None:
        if name not in self.runner.workers:
            return
        self.runner.restart_worker(name)
        self.repaint()

    def action_supervise(self) -> None:
        check = getattr(self.runner, "supervise_now", None)
        if callable(check):
            check()

    def action_stop_worker(self, name: str) -> None:
        if name not in self.runner.workers:
            return
        self.app.run_worker(
            self.runner.stop_worker_and_notify(name),
            group=f"ishyp-stop-{name}",
            exclusive=True,
        )
