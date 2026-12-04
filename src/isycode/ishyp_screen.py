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
from textual.containers import Vertical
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


class IshypPanel(Static):
    """Live /ishyp card in the chat. It animates only while a lane sleeps or works, honours
    reduced motion, and its timer dies with the widget (unmount)."""

    DEFAULT_CSS = '''
    IshypPanel { height: auto; margin: 0 2; padding: 0 1; border: round #3f4d59; color: #edf1f5; background: #000000; }
    '''

    def __init__(self, runner):
        super().__init__("", markup=False)
        self.runner = runner
        self.frame = 0
        self.timer = None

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

    def repaint(self) -> None:
        from isycode.ishyp_native import (
            RECENT_KEEP, RESULT_TAG, SLEEP_FRAMES, STATE_LABEL, STATIC_ICON,
            WORK_FRAMES_ASCII, WORK_FRAMES_UNICODE,
        )
        workers, recent = self.runner.snapshot()
        reduced = bool(getattr(self.app, "_reduced_motion", False))
        working = sum(1 for w in workers if w["state"] in {"working", "closing"})
        alive = [w for w in workers if w["state"] != "stopped"]
        fixers = [w for w in alive if w.get("role") != "audit"]
        state = ("trabajando" if working else "esperando PRs") if alive else "parado"

        out = Text()
        out.append(f"ISHYP · orquestador ISyCode · {state}\n")
        out.append(
            f"Sub-agentes {len(fixers)}"
            + (" · orquestador audita" if len(fixers) != len(alive) else "")
            + f" · Inferencia activa {working}"
        )
        open_style = Style(color="#38e1ee", underline=True)
        stop_style = Style(color="#f5a97f", underline=True)
        for w in workers:
            if w["state"] == "sleeping" and not reduced:
                icon = SLEEP_FRAMES[self.frame % len(SLEEP_FRAMES)]
            elif w["state"] in {"working", "closing"} and not reduced:
                frames = WORK_FRAMES_UNICODE
                icon = frames[self.frame % len(frames)].ljust(3)
            else:
                icon = STATIC_ICON.get(w["state"], "?? ")
            job = f" · {w['job_label']}" if w.get("job_label") else ""
            job += f" · {w['model']}" if w.get("model") and not w.get("job_label") else ""
            err = f" · {w['error'][:60]}" if w.get("error") and w["state"] == "retrying" else ""
            prefix = f"\n  {icon} {w['title']:<8} {STATE_LABEL.get(w['state'], w['state'].upper()):<12}{job}{err}".rstrip()
            out.append(prefix)
            name = w["name"]
            out.append("  ")
            out.append("[Abrir]", style=open_style + Style(meta={"@click": f"open_worker({name!r})"}))
            out.append(" ")
            stop_label = "[Parar]" if w.get("role") == "audit" else "[Parar e informar al orquestador]"
            out.append(stop_label, style=stop_style + Style(meta={"@click": f"stop_worker({name!r})"}))
        if recent:
            out.append("\nÚltimos trabajos")
            for r in recent[-RECENT_KEEP:][::-1]:
                raw_note = " ".join((r.get("note") or "").split())
                if len(raw_note) > 400:
                    raw_note = raw_note[:399].rstrip() + "…"
                note = f" · {raw_note}" if raw_note else ""
                out.append(f"\n  [{RESULT_TAG.get(r['result'], r['result'].upper())}] {r['label']} · {r['title']}{note}")
        self.update(out)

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
