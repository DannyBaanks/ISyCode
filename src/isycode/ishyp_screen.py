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
from textual.containers import Grid, Vertical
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
    """Style one worker activity line with diff highlights and ASCII tool markers (no circles)."""
    if line.startswith("+") and not line.startswith("+++"):
        out.append(" " + line[:88] + " ", style=Style(color="#77d8b0", bgcolor="#103b1e"))
    elif line.startswith("-") and not line.startswith("---"):
        out.append(" " + line[:88] + " ", style=Style(color="#f87171", bgcolor="#4a1216"))
    elif line.startswith(("Tool ", "Command ", "✓ ", "Bash(", "Edit(", "Read(", "Write(")):
        out.append(">> ", style="#77d8b0")
        out.append(line[:88], style="bold #edf1f5")
    else:
        out.append("| ", style="#718291")
        out.append(line[:88], style="#c5d0dc")


class _IshypWorkerTile(Static):
    """One bordered live card inside the /ishyp mosaic."""

    DEFAULT_CSS = '''
    _IshypWorkerTile {
        height: auto;
        min-height: 5;
        padding: 0 1;
        border: round #3f4d59;
        background: #14161c;
        color: #edf1f5;
    }
    _IshypWorkerTile.-working { border: round #77d8b0; background: #151922; }
    _IshypWorkerTile.-retrying { border: round #f5a97f; }
    '''

    def __init__(self, panel: "IshypPanel", worker_name: str):
        super().__init__("", markup=False)
        self._panel = panel
        self.worker_name = worker_name
        self._last_body = Text()

    def action_open_worker(self, name: str) -> None:
        self._panel.action_open_worker(name)

    def action_stop_worker(self, name: str) -> None:
        self._panel.action_stop_worker(name)

    def paint_worker(self, w: dict, *, icon: str, link_dir: str = "idle",
                     link_note: str = "", frame: int = 0, reduced: bool = False) -> None:
        from isycode.ishyp_native import STATE_LABEL
        state = w.get("state", "sleeping")
        self.set_class(state in {"working", "closing"}, "-working")
        self.set_class(state == "retrying", "-retrying")

        title = Text()
        title.append("* " if state in {"working", "closing"} else "z ",
                     style="bold #f5a97f" if state in {"working", "closing"} else "#718291")
        title.append(w["title"], style="bold #edf1f5")
        if w.get("job_label"):
            title.append("  " + w["job_label"], style="#bb8cff")
        self.border_title = title

        body = Text()
        # Top ASCII link line showing flow between ORQ and this worker
        wire = _ascii_pipe(link_dir, frame, width=9, reduced=reduced)
        wire_style = (
            "bold #38e1ee" if link_dir == "out"
            else "bold #f5a97f" if link_dir == "in" and link_note.startswith("permiso")
            else "bold #77d8b0" if link_dir == "in"
            else "#3f4d59"
        )
        body.append("ORQ ", style="#38e1ee" if link_dir != "idle" else "#515d6b")
        body.append(wire, style=wire_style)
        body.append(" " + w["title"], style="bold #edf1f5" if link_dir != "idle" else "#718291")
        if link_note:
            body.append(f" [{link_note}]", style="#f5a97f" if link_note.startswith("permiso") else "#bb8cff")
        body.append("\n")

        activity = w.get("activity") or []
        if state in {"working", "closing"} and activity:
            for idx, ln in enumerate(activity[-3:]):
                if idx:
                    body.append("\n")
                _styled_activity_line(body, ln)
        elif state == "retrying" and w.get("error"):
            body.append("! " + w["error"][:90], style="#f5a97f")
        else:
            model = w.get("model") or "modelo activo"
            body.append(f"{icon.strip()} esperando PR · ", style="#718291")
            body.append(model, style="#77d8b0")

        body.append("\n")
        state_lbl = STATE_LABEL.get(state, state.upper())
        elapsed = _fmt_elapsed(w.get("elapsed"))
        foot_color = "#77d8b0" if state in {"working", "closing"} else "#f5a97f" if state == "retrying" else "#718291"
        body.append(f"{icon.strip()} {state_lbl}", style=foot_color)
        if elapsed:
            body.append(f" · {elapsed}", style="#e5c07b")
        name = w["name"]
        body.append("  ")
        body.append("[Abrir]", style=Style(color="#38e1ee", underline=True, meta={"@click": f"open_worker({name!r})"}))
        body.append(" ")
        stop_label = "[Parar]" if w.get("role") == "audit" else "[Parar e informar al orquestador]"
        body.append(stop_label, style=Style(color="#f5a97f", underline=True, meta={"@click": f"stop_worker({name!r})"}))
        self._last_body = body
        self.update(body)


class _IshypHeader(Static):
    """Top orchestrator bar of the /ishyp mosaic."""

    DEFAULT_CSS = '''
    _IshypHeader {
        height: auto;
        padding: 0 1;
        margin-bottom: 1;
        border: round #38e1ee;
        background: #131820;
        color: #edf1f5;
    }
    '''

    def __init__(self, panel: "IshypPanel"):
        super().__init__("", markup=False)
        self._panel = panel

    def action_open_worker(self, name: str) -> None:
        self._panel.action_open_worker(name)

    def action_stop_worker(self, name: str) -> None:
        self._panel.action_stop_worker(name)


class IshypPanel(Vertical):
    """Live /ishyp mosaic dashboard: orchestrator header + animated ASCII wires + 2-column colored worker cards."""

    DEFAULT_CSS = '''
    IshypPanel {
        height: auto;
        margin: 1 2;
        padding: 0 1;
        border: round #514d5a;
        background: #0d0f14;
        color: #edf1f5;
    }
    #ishyp-mosaic-grid {
        layout: grid;
        grid-size: 2;
        grid-gutter: 0 1;
        height: auto;
    }
    #ishyp-mosaic-footer {
        height: auto;
        margin-top: 1;
        padding: 0 1;
        color: #a9b5c2;
    }
    '''

    def __init__(self, runner):
        super().__init__()
        self.runner = runner
        self.frame = 0
        self.timer = None
        self._header = _IshypHeader(self)
        self._grid = Grid(id="ishyp-mosaic-grid")
        self._footer = Static("", id="ishyp-mosaic-footer", markup=False)
        self._tiles: dict[str, _IshypWorkerTile] = {}
        self._last_summary_text = Text()

    def compose(self) -> ComposeResult:
        yield self._header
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

    def render(self) -> Text:
        """Plain summary representation (also used by tests inspecting panel.render())."""
        return self._last_summary_text

    def repaint(self) -> None:
        from isycode.ishyp_native import (
            RECENT_KEEP, RESULT_TAG, SLEEP_FRAMES, STATE_LABEL, STATIC_ICON,
            WORK_FRAMES_ASCII,
        )
        workers, recent = self.runner.snapshot()
        reduced = bool(getattr(self.app, "_reduced_motion", False))
        working = sum(1 for w in workers if w["state"] in {"working", "closing"})
        alive = [w for w in workers if w["state"] != "stopped"]
        orq = next((w for w in workers if w.get("role") == "audit"), None)
        fixers = [w for w in workers if w is not orq]
        state_word = ("trabajando" if working else "esperando PRs") if alive else "parado"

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

        # 1. Orchestrator / header bar (pure ASCII markers)
        hdr = Text()
        hdr.append("[*] ", style="bold #38e1ee")
        hdr.append("ISHYP · orquestador ISyCode", style="bold #edf1f5")
        hdr.append(f" · {state_word}", style="bold #77d8b0" if working else "#a9b5c2")
        hdr.append(f" · {working}/{len(alive)} activos", style="#bb8cff")
        if orq is not None:
            o_icon = _icon(orq)
            hdr.append("\n")
            hdr.append(f"  {o_icon} {orq['title']} ", style="bold #38e1ee")
            hdr.append(STATE_LABEL.get(orq["state"], orq["state"].upper()),
                       style="#77d8b0" if orq["state"] in {"working", "closing"} else "#718291")
            if orq.get("job_label"):
                hdr.append(f" · {orq['job_label']}", style="#bb8cff")
            elif orq.get("model"):
                hdr.append(f" · {orq['model']}", style="#718291")
            elapsed = _fmt_elapsed(orq.get("elapsed"))
            if elapsed:
                hdr.append(f" · {elapsed}", style="#e5c07b")
            oname = orq["name"]
            hdr.append("  ")
            hdr.append("[Abrir]", style=Style(color="#38e1ee", underline=True, meta={"@click": f"open_worker({oname!r})"}))
            hdr.append(" ")
            hdr.append("[Parar]", style=Style(color="#f5a97f", underline=True, meta={"@click": f"stop_worker({oname!r})"}))
            if orq.get("activity"):
                hdr.append("\n  +-> ", style="#38e1ee")
                hdr.append(orq["activity"][-1][:100], style="#c5d0dc")
        self._header.update(hdr)

        # 2. Worker mosaic tiles (2 columns) with animated ASCII transfer wires
        tile_workers = fixers if fixers else workers
        for w in tile_workers:
            name = w["name"]
            tile = self._tiles.get(name)
            if tile is None:
                tile = _IshypWorkerTile(self, name)
                self._tiles[name] = tile
                if self._grid.is_mounted:
                    self._grid.mount(tile)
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
                              frame=self.frame, reduced=reduced)

        # 3. Footer with recent jobs (full summary, color-coded tags, pure ASCII status)
        foot = Text()
        foot.append("[*] " if working else "[z] ", style="#77d8b0" if working else "#718291")
        foot.append(f"{working}/{len(alive)} corriendo", style="bold #edf1f5" if working else "#718291")
        if recent:
            foot.append("  ·  Últimos trabajos", style="#9aa3ad")
            tag_colors = {"approved": "#77d8b0", "fixed": "#77d8b0", "changes": "#e5c07b",
                          "blocked": "#f87171", "skipped": "#f5a97f", "released": "#9aa3ad"}
            for r in recent[-RECENT_KEEP:][::-1]:
                raw_note = " ".join((r.get("note") or "").split())
                if len(raw_note) > 400:
                    raw_note = raw_note[:399].rstrip() + "…"
                tag = RESULT_TAG.get(r["result"], r["result"].upper())
                foot.append("\n  ")
                foot.append(f"[{tag}]", style=f"bold {tag_colors.get(r['result'], '#edf1f5')}")
                foot.append(f" {r['label']} · {r['title']}", style="bold #edf1f5")
                if raw_note:
                    foot.append(f" · {raw_note}", style="#c5d0dc")
        self._footer.update(foot)

        # Combined snapshot text for accessibility / test inspection
        combined = Text()
        combined.append_text(hdr)
        for w in tile_workers:
            combined.append("\n")
            tile = self._tiles.get(w["name"])
            if tile is not None:
                combined.append_text(tile._last_body)
        combined.append("\n")
        combined.append_text(foot)
        self._last_summary_text = combined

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

    def action_stop_worker(self, name: str) -> None:
        if name not in self.runner.workers:
            return
        self.app.run_worker(
            self.runner.stop_worker_and_notify(name),
            group=f"ishyp-stop-{name}",
            exclusive=True,
        )
