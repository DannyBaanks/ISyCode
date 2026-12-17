"""GUS settings (ADR 0015): target checkout, scope, memory mode and memories."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any, Awaitable, Callable

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.widgets import Button, Input, Static

from isycode.gus_memory import GusMemoryStore
from isycode.gus_roots import (
    GusRoots, GusRootsError, configured_target, default_copy_path, is_running_install,
    make_own_copy, running_checkout, validate_target,
)
from isycode.localization import tr
from isycode.tui_dialog import Dialog, DialogAction
from isycode.tui_theme import ascii_only

SaveTarget = Callable[[Any], None]
Toggle = Callable[[], Awaitable[bool]]
SaveScope = Callable[[str, list[str]], Awaitable[bool]]
SaveMemoryMode = Callable[[str], None]
OpenMemories = Callable[[], Awaitable[None]]
PickModel = Callable[[], Awaitable["str | None"]]
ForgetOne = Callable[[str], Awaitable[bool]]
ForgetAll = Callable[[], Awaitable[bool]]
MAX_LISTED = 50
MAX_LINE_CHARS = 300


class GusSettingsScreen(Dialog):
    """Edit GUS's roots. Nothing here grants an action; it only saves choices."""

    dialog_width = "wide"
    dialog_height = "fit"
    dialog_cancel_result = None

    def __init__(self, roots: GusRoots, *, on_target: SaveTarget,
                 on_toggle: Toggle | None = None, on_scope: SaveScope | None = None,
                 on_memory_mode: SaveMemoryMode | None = None,
                 on_memories: OpenMemories | None = None,
                 model_label: str = "", on_pick_model: PickModel | None = None) -> None:
        super().__init__()
        self.model_label = model_label
        self.on_pick_model = on_pick_model
        self.roots = roots
        self.on_target = on_target
        self.on_toggle = on_toggle
        self.on_scope = on_scope
        self.on_memory_mode = on_memory_mode
        self.on_memories = on_memories
        self.busy = False

        self.scope_mode = roots.read_scope()["mode"]
        self.memory_mode = roots.memory_mode()
        self.scopes = ({"machine": tr("Computer"), "home": tr("Home folder"),
                        "folders": tr("Choose folders")} if on_scope else {})
        self.memories = ({"explicit": tr("Ask me first"), "automatic": tr("Automatically")}
                         if on_memory_mode else {})

    def dialog_heading(self) -> str:
        state = tr("Active here") if self.roots.enabled() else tr("Off here")
        return f"{tr('GUS settings')}   ·   {state}"

    def dialog_header_actions(self) -> tuple[DialogAction, ...]:
        if not self.on_toggle:
            return ()
        label = tr("Disable") if self.roots.enabled() else tr("Enable")
        return (DialogAction("gus-settings-toggle", label),)

    def dialog_hint(self) -> str:
        return tr("Tab to move · Enter to choose · Esc to close")

    def compose_body(self) -> ComposeResult:
        with Vertical(id="gus-settings-body"):
            if self.on_pick_model is not None:
                yield Static(tr("Which provider and model should GUS use?"), classes="gus-settings-label")
                with Horizontal(id="gus-model-row"):
                    yield Static(self.model_label, id="gus-model-value", markup=False)
                    yield Button(f"{tr('Change')} ▾", id="gus-settings-model")
                yield Static(tr("Uses its own model without changing the main chat model."),
                             id="gus-model-help", classes="gus-help")
            yield Static(tr("Where can GUS edit ISyCode?"), classes="gus-settings-label")
            with Horizontal(id="gus-target-row"):
                yield Input(value=str(self.roots.target or ""),
                            placeholder=tr("/path/to/ISyCode checkout"), id="gus-target-input")
                yield Button(tr("Make its own copy"), id="gus-settings-copy")
            yield Static(tr("Only on a gus/* branch. The L0 kernel stays protected."), classes="gus-help")
            if self.on_scope is not None:
                yield Static(tr("What else can GUS read?"), classes="gus-settings-label")
                with Horizontal(classes="gus-options"):
                    for key, label in self.scopes.items():
                        yield Button(label, id=f"gus-scope-{key}")
                yield Input(value=os.pathsep.join(self.roots.read_scope().get("folders", [])),
                            placeholder=tr("Enter folders separated by {separator}", separator=os.pathsep),
                            id="gus-scope-input")
                yield Static(tr("Always includes this workspace and the target. Excludes secrets."),
                             classes="gus-help")
            if self.on_memory_mode is not None:
                yield Static(tr("When can GUS save memories?"), classes="gus-settings-label")
                with Horizontal(classes="gus-options"):
                    for key, label in self.memories.items():
                        yield Button(label, id=f"gus-memory-{key}")
                yield Static("", id="gus-memory-help", classes="gus-help")

    def on_mount(self) -> None:
        self._paint_choices()
        self._fit_form()
        if is_running_install(self.roots.target):
            self._error(self._running_notice())
        if self.scopes:
            self.call_after_refresh(self.query_one(f"#gus-scope-{self.scope_mode}", Button).focus)
        else:
            self.call_after_refresh(self.query_one("#gus-target-input", Input).focus)

    def on_resize(self) -> None:
        if self.is_mounted:
            self._fit_form()

    def _fit_form(self) -> None:
        height = self.app.size.height
        compact = height < 33
        self.set_class(compact, "gus-compact")
        body = self.query_one(".isy-dialog-body")
        body.styles.max_height = max(2, height - 7) if compact else max(2, height * 9 // 10 - 9)
        self.call_after_refresh(self._show_path)

    def _show_path(self) -> None:
        for field in self.query(Input):
            if not field.has_focus:
                field.tooltip = Text(field.value)
                # Textual reserves one extra cell for the caret, even when blurred.
                field.scroll_to(x=max(0, field.max_scroll_x - 1), animate=False, force=True)

    def _paint_choices(self) -> None:
        yes, no = ("(*) ", "( ) ") if ascii_only() else ("● ", "○ ")
        for group, labels, selected in (("scope", self.scopes, self.scope_mode),
                                         ("memory", self.memories, self.memory_mode)):
            for key, label in labels.items():
                button = self.query_one(f"#gus-{group}-{key}", Button)
                button.label = Text((yes if selected == key else no) + label)
                button.set_class(selected == key, "chosen")
        self.set_class(self.scope_mode == "folders", "gus-folders")
        if self.scopes:
            self.query_one("#gus-scope-input", Input).display = self.scope_mode == "folders"
        if self.memories:
            self.query_one("#gus-memory-help", Static).update(
                tr("You approve each memory. Memories are shared across workspaces.")
                if self.memory_mode == "explicit" else
                tr("GUS can save across workspaces without asking each time."))

    def _error(self, text: str = "") -> None:
        if not self.query(".isy-dialog-hint"):
            return
        hint = self.query_one(".isy-dialog-hint", Static)
        hint.update(text or self.dialog_hint())
        hint.set_class(bool(text), "gus-notice")

    def _refresh(self) -> None:
        if not self.query(".isy-dialog-title"):
            return
        self.query_one(".isy-dialog-title", Static).update(self.dialog_heading())
        if self.on_toggle:
            self.query_one("#gus-settings-toggle", Button).label = self.dialog_header_actions()[0].label

    def on_input_changed(self, event: Input.Changed) -> None:
        if self.is_mounted and not self.busy:
            event.input.tooltip = Text(event.value)
            self._dirty()

    def _dirty(self) -> None:
        target = self.query_one("#gus-target-input", Input).value.strip()
        scope = self.roots.read_scope()
        changed = (target != str(self.roots.target or "") or self.scope_mode != scope["mode"]
                   or self.memory_mode != self.roots.memory_mode())
        if self.scopes and self.scope_mode == "folders":
            changed |= self.query_one("#gus-scope-input", Input).value != os.pathsep.join(scope["folders"])
        if changed:
            self._error(tr("Unsaved changes"))
        else:
            self._error(self._running_notice() if is_running_install(self.roots.target) else "")

    @staticmethod
    def _running_notice() -> str:
        return tr("This is the ISyCode you are running: GUS only reads it here. "
                  "Make it its own copy so it can edit.")

    def dialog_actions(self) -> tuple[DialogAction, ...]:
        actions = []
        if self.on_memories is not None:
            actions.append(DialogAction("gus-settings-memories", tr("Memories")))
        actions.append(DialogAction("gus-settings-close", tr("Close")))
        actions.append(DialogAction("gus-settings-save", tr("Save"), variant="primary"))
        return tuple(actions)

    def dismiss_action(self, action_id: str) -> None:
        if self.busy:
            return
        if action_id.startswith(("gus-scope-", "gus-memory-")):
            choice = action_id.rsplit("-", 1)[-1]
            if choice in self.scopes:
                self.scope_mode = choice
            elif choice in self.memories:
                self.memory_mode = choice
            self._paint_choices()
            self._dirty()
            if choice == "folders":
                self.query_one("#gus-scope-input", Input).focus()
            return
        if action_id == "gus-settings-model":
            if self.on_pick_model is not None:
                self.run_worker(self._pick_model(), exclusive=True, group="gus-settings")
            return
        if action_id == "gus-settings-toggle":
            if self.on_toggle is not None:
                self.run_worker(self._toggle(), exclusive=True, group="gus-settings")
            return
        if action_id == "gus-settings-memories":
            if self.on_memories is not None:
                self.run_worker(self._open_memories(), exclusive=True, group="gus-settings")
            return
        if action_id == "gus-settings-copy":
            self.run_worker(self._make_copy(), exclusive=True, group="gus-settings")
            return
        if action_id == "gus-settings-save":
            if self.on_scope is None:
                if self._save():
                    self._error("")
                    self._refresh()
            else:
                self.run_worker(self._save_with_scope(), exclusive=True, group="gus-settings")
            return
        self.dismiss(None)

    async def _toggle(self) -> None:
        assert self.on_toggle is not None
        self.busy = True
        try:
            await self.on_toggle()
        finally:
            self.busy = False
            self._refresh()

    async def _pick_model(self) -> None:
        assert self.on_pick_model is not None
        self.busy = True
        try:
            new_label = await self.on_pick_model()
        finally:
            self.busy = False
        if not self.is_mounted:
            return
        if new_label:
            self.model_label = new_label
            self.query_one("#gus-model-value", Static).update(new_label)
            self._dirty()
            if not self.query_one(".isy-dialog-hint", Static).has_class("gus-notice"):
                self._error(tr("GUS model · {model}", model=new_label))
        self.query_one("#gus-settings-model", Button).focus()

    async def _make_copy(self) -> None:
        """Clone the running ISyCode for GUS; the person still saves the new target."""
        source = running_checkout()
        if source is None:
            self._error(tr("This ISyCode is not running from a checkout."))
            return
        self.busy = True
        self._error(tr("Making GUS's own copy…"))
        try:
            copy = await asyncio.to_thread(make_own_copy, source, default_copy_path())
        except GusRootsError as exc:
            self._error(tr("Copy not made · {reason}", reason=str(exc)[:160]))
            return
        finally:
            self.busy = False
        if not self.query("#gus-target-input"):
            return
        self.query_one("#gus-target-input", Input).value = str(copy)
        self._dirty()

    async def _open_memories(self) -> None:
        assert self.on_memories is not None
        self.busy = True
        try:
            await self.on_memories()
        finally:
            self.busy = False

    def _save(self) -> bool:
        """Save target and memory mode. The read scope has its own confirmation."""
        try:
            text = self.query_one("#gus-target-input", Input).value.strip()
            try:
                target = validate_target(text) if text else configured_target(self.roots.data)
            except GusRootsError:
                self._error(tr("Choose an existing ISyCode repository with a .git directory."))
                self.query_one("#gus-target-input", Input).focus()
                return False
            settings = {**self.roots.settings.read(),
                        "target": str(target) if target is not None else None}
            if self.on_memory_mode is not None:
                mode = self.memory_mode
                if mode not in {"explicit", "automatic"}:
                    raise GusRootsError(tr("Memory mode must be explicit or automatic"))
                settings["memory_mode"] = mode
            self.roots.settings.write(settings)
            self.roots.data = self.roots.settings.read()
            self.roots.target = target
            if self.on_target is not None:
                self.on_target(target)
            if self.on_memory_mode is not None:
                self.on_memory_mode(settings["memory_mode"])
        except (GusRootsError, OSError, ValueError) as exc:
            self._error(tr("Not saved · {reason}", reason=str(exc)[:180]))
            return False
        return True

    async def _save_with_scope(self) -> None:
        """Target and memory first; a changed read scope only after its confirmation."""
        self.busy = True
        try:
            mode, folders = self.scope_mode, []
            try:
                if mode == "folders":
                    folders = self._parse_folders(self.query_one("#gus-scope-input", Input).value)
            except GusRootsError as exc:
                self._error(tr("Not saved · {reason}", reason=str(exc)[:180]))
                return
            if not self._save():
                return
            assert self.on_scope is not None
            confirmed = await self.on_scope(mode, folders)
            try:
                self.roots.data = self.roots.settings.read()
            except (GusRootsError, OSError, ValueError) as exc:
                self._error(tr("GUS settings unavailable · {reason}", reason=str(exc)[:160]))
                return
            if not self.query("#gus-target-input"):
                return
            if not confirmed:
                self.scope_mode = self.roots.read_scope()["mode"]
                self._paint_choices()
            with self.prevent(Input.Changed):
                if self.scope_mode == "folders":
                    self.query_one("#gus-scope-input", Input).value = os.pathsep.join(
                        self.roots.read_scope()["folders"])
                self.query_one("#gus-target-input", Input).value = str(self.roots.target or "")
            self._refresh()
            self._error(tr("Settings saved") if confirmed else
                        tr("Read access unchanged. Other settings saved."))
        finally:
            self.busy = False

    @staticmethod
    def _parse_folders(value: str) -> list[str]:
        folders = [part.strip() for part in value.split(os.pathsep) if part.strip()]
        if not folders:
            raise GusRootsError(tr("A folder scope needs at least one folder"))
        resolved = []
        for folder in folders:
            try:
                path = Path(folder).expanduser().resolve(strict=True)
            except (OSError, RuntimeError, ValueError) as exc:
                raise GusRootsError(tr("Folder unavailable · {folder}", folder=folder)) from exc
            if not path.is_dir():
                raise GusRootsError(tr("Not a folder · {folder}", folder=folder))
            resolved.append(str(path))
        return resolved


class GusMemoryScreen(Dialog):
    """Read and forget GUS's memories about the person. The model cannot delete."""

    dialog_width = "wide"
    dialog_height = "fill"
    dialog_cancel_result = None
    AUTO_FOCUS = "#gus-memory-forget-input"

    def __init__(self, roots: GusRoots, *, on_forget: ForgetOne,
                 on_forget_all: ForgetAll) -> None:
        super().__init__()
        self.roots = roots
        self.on_forget = on_forget
        self.on_forget_all = on_forget_all
        self.busy = False

    def dialog_heading(self) -> str:
        return tr("GUS memory")

    def dialog_hint(self) -> str:
        return tr("GUS remembers these across workspaces. Deleting asks you first; GUS "
                  "cannot delete a memory by itself.")

    def dialog_actions(self) -> tuple[DialogAction, ...]:
        return (DialogAction("gus-memory-close", tr("Close")),
                DialogAction("gus-memory-forget-one", tr("Forget one")),
                DialogAction("gus-memory-forget-all", tr("Forget all")))

    def compose_body(self) -> ComposeResult:
        with Vertical(id="gus-memory-body"):
            yield Static(self._status(), id="gus-memory-status", markup=False)
            with Vertical(id="gus-memory-list"):
                for index, entry in enumerate(self._entries(), 1):
                    yield self._line(index, entry)
            yield Static(tr("Number to forget"), classes="gus-settings-label")
            yield Input(placeholder=tr("1"), id="gus-memory-forget-input")
            yield Static("", id="gus-memory-error", markup=False)

    def _entries(self) -> list[dict[str, str]]:
        try:
            return GusMemoryStore(root=self.roots.settings.directory.parent).entries()
        except (OSError, ValueError):
            return []

    def _status(self) -> str:
        entries = self._entries()
        shown = min(len(entries), MAX_LISTED)
        return tr("Mode: {mode} · {count} memories{shown}",
                  mode=tr(self.roots.memory_mode()),
                  count=len(entries),
                  shown="" if shown == len(entries) else tr(" · showing {shown}", shown=shown))

    @staticmethod
    def _line(index: int, entry: dict[str, str]) -> Static:
        workspace = Path(entry.get("workspace") or "").name
        text = entry.get("text", "").replace("\n", " ")
        suffix = f" · {workspace}" if workspace else ""
        return Static(f"{index}. {text[:MAX_LINE_CHARS]}{suffix}",
                      classes="gus-memory-line", markup=False)

    def _error(self, text: str = "") -> None:
        try:
            self.query_one("#gus-memory-error", Static).update(text)
        except Exception:
            pass

    def _reload(self) -> None:
        try:
            container = self.query_one("#gus-memory-list", Vertical)
            container.remove_children()
            for index, entry in enumerate(self._entries(), 1):
                container.mount(self._line(index, entry))
            self.query_one("#gus-memory-status", Static).update(self._status())
        except Exception:
            pass

    def dismiss_action(self, action_id: str) -> None:
        if action_id == "gus-memory-forget-one":
            if not self.busy:
                self.run_worker(self._forget_one(), exclusive=True, group="gus-memory")
            return
        if action_id == "gus-memory-forget-all":
            if not self.busy:
                self.run_worker(self._forget_all(), exclusive=True, group="gus-memory")
            return
        self.dismiss(None)

    async def _forget_one(self) -> None:
        entries = self._entries()
        value = self.query_one("#gus-memory-forget-input", Input).value.strip()
        try:
            index = int(value)
        except ValueError:
            self._error(tr("Write the number of one memory."))
            return
        if not 1 <= index <= len(entries):
            self._error(tr("There is no memory with that number."))
            return
        self.busy = True
        try:
            if await self.on_forget(entries[index - 1]["id"]):
                self.query_one("#gus-memory-forget-input", Input).value = ""
                self._error("")
                self._reload()
        finally:
            self.busy = False

    async def _forget_all(self) -> None:
        self.busy = True
        try:
            if await self.on_forget_all():
                self._error("")
                self._reload()
        finally:
            self.busy = False


__all__ = ["GusMemoryScreen", "GusSettingsScreen"]
