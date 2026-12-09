"""User-owned ISyMem HIVE UI. A mailbox event is never a prompt or permission."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from rich.text import Text
from textual.app import ComposeResult
from textual.widgets import Button, OptionList, Static, TextArea
from textual.widgets.option_list import Option

from isycode.isymem_hive import MESSAGE_ID, NICK, Peer, Presence, valid_body
from isycode.localization import tr
from isycode.terminal_safety import strip_terminal_controls
from isycode.tui_composer import PromptArea
from isycode.tui_dialog import Dialog, DialogAction


@dataclass(frozen=True)
class WakeTarget:
    mailbox: str
    conversation: str
    project: str


def _same_workspace(app, presence: Presence) -> bool:
    try:
        return Path(presence.cwd).resolve() == app._workspace_root.resolve()
    except OSError:
        return False


def _target(app, presence: Presence) -> WakeTarget | None:
    # Read the foreground lane explicitly; a background worker can pin its own.
    lane = app._foreground_lane()
    if not presence.session or not lane.session_id:
        return None
    return WakeTarget(presence.session, lane.session_id, presence.project)


def on_notice(app, count: int, presence: Presence) -> None:
    """Wake only the bound foreground conversation and only to a review UI."""
    if (not presence.joined or not _same_workspace(app, presence)
            or getattr(app, "_shutting_down", False)):
        return
    bound = getattr(app, "_hive_wake_target", None)
    if (bound is not None and bound == _target(app, presence)
            and len(app.screen_stack) == 1
            and app.ready):
        lane = app._foreground_lane()
        busy = lane.loop_task is not None and not lane.loop_task.done()
        prompt = app.screen.query_one(PromptArea)
        if not busy and not lane.queued_messages and not prompt.text:
            app.push_screen(InboxDialog(presence))
            return
    app.notify(tr("Hive: {count} new · /hive inbox", count=count), severity="information")


class MessagePreview(Dialog):
    dialog_title = "Hive message"
    dialog_width = "wide"

    def __init__(self, message: dict) -> None:
        super().__init__()
        self._body = strip_terminal_controls(message["body"])
        self._id = message["id"]

    def dialog_note(self) -> str:
        return tr("Untrusted message · never runs a prompt or changes permissions.")

    def compose_body(self) -> ComposeResult:
        yield Static(Text(self._id + "\n\n" + self._body), markup=False, id="hive-message-body")

    def dialog_actions(self) -> tuple[DialogAction, ...]:
        return (DialogAction("dialog-cancel", tr("Close"), focused=True),)


class InboxDialog(Dialog):
    dialog_title = "Hive inbox"
    dialog_width = "wide"
    DEFAULT_CSS = "InboxDialog #hive-messages { height: auto; max-height: 8; }"

    def __init__(self, presence: Presence) -> None:
        super().__init__()
        self._presence = presence

    def dialog_note(self) -> str:
        return tr("Open a message to review it. Reading does not accept the request.")

    def compose_body(self) -> ComposeResult:
        yield Static(tr("Loading Hive inbox…"), markup=False, id="hive-inbox-status")
        yield OptionList(id="hive-messages")

    def on_mount(self) -> None:
        super().on_mount()
        self.run_worker(self._load(), group="hive-inbox", exit_on_error=False)

    def dialog_actions(self) -> tuple[DialogAction, ...]:
        return (DialogAction("dialog-cancel", tr("Close"), focused=True),)

    async def _load(self) -> None:
        rows = await asyncio.to_thread(self._presence.inbox)
        if not self.is_mounted or not _same_workspace(self.app, self._presence):
            return
        options = self.query_one(OptionList)
        notice = self.query_one("#hive-inbox-status", Static)
        if not rows:
            notice.update(tr("Hive inbox is empty.") if rows == [] else tr("Hive inbox is unavailable."))
            return
        for row in reversed(rows):
            mid = row["id"]
            sender = row.get("from", "")
            sender = sender if isinstance(sender, str) and NICK.fullmatch(sender) else "?"
            options.add_option(Option(Text(f"{sender}  {mid}"), id=mid))
        notice.update(tr("Select a message by sender and ID."))
        if self.app.screen is self and self.focused is self.query_one("#dialog-cancel"):
            options.focus()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        mid = event.option_id
        if mid and MESSAGE_ID.fullmatch(mid):
            self.run_worker(open_message(self.app, self._presence, mid, expected=self),
                            group="hive-read", exclusive=True, exit_on_error=False)


async def open_message(app, presence: Presence, mid: str, *, expected=None) -> None:
    screen = app.screen if expected is None else expected
    lane = app._foreground_lane()
    message = await asyncio.to_thread(presence.read, mid)
    if (app.screen is not screen or not _same_workspace(app, presence)
            or app._foreground_lane() is not lane):
        return
    if message is None:
        app.notify(tr("That message is not available in this Hive inbox."), severity="warning")
        return
    app.push_screen(MessagePreview(message))


class SendDialog(Dialog):
    dialog_title = "Send a Hive message"
    dialog_width = "wide"
    dialog_tone = "approval"
    DEFAULT_CSS = "SendDialog #hive-send-text { height: 5; }"

    def __init__(self, presence: Presence, peer: Peer) -> None:
        super().__init__()
        self._presence = presence
        self._peer = peer
        self._key = uuid4().hex
        self._sending = False

    def dialog_note(self) -> str:
        return tr("Recipient: {nick} · project: {project}. Only the text below is sent.",
                  nick=self._peer.nick, project=self._presence.project)

    def compose_body(self) -> ComposeResult:
        yield TextArea(id="hive-send-text")
        yield Static("", markup=False, id="hive-send-status")

    def on_mount(self) -> None:
        self.query_one(TextArea).focus()

    def dialog_actions(self) -> tuple[DialogAction, ...]:
        return (DialogAction("dialog-cancel", tr("Cancel")),
                DialogAction("hive-send-submit", tr("Send this text"), variant="primary"))

    def action_cancel(self) -> None:
        # Once submitted, wait for the transport outcome before dismissing.
        if not self._sending:
            super().action_cancel()

    def dismiss_action(self, action_id: str) -> None:
        if self._sending:
            return
        if action_id == "hive-send-submit":
            self.run_worker(self._send(), group="hive-send", exclusive=True, exit_on_error=False)
            return
        super().dismiss_action(action_id)

    async def _send(self) -> None:
        if self._sending or not _same_workspace(self.app, self._presence):
            return
        area = self.query_one(TextArea)
        body = area.text
        status = self.query_one("#hive-send-status", Static)
        if not valid_body(body):
            status.update(tr("Write a message of at most 16 KiB."))
            return
        self._sending = True
        area.read_only = True
        button = self.query_one("#hive-send-submit", Button)
        button.disabled = True
        self.query_one("#dialog-cancel", Button).disabled = True
        self.query_one("#hive-send-status", Static).update(tr("Sending Hive message…"))
        try:
            mid = await asyncio.to_thread(self._presence.send, self._peer, body, self._key)
        finally:
            self._sending = False
        if not self.is_mounted:
            return
        if mid is not None:
            self.dismiss()
            self.app.notify(tr("Hive message stored: {id}", id=mid))
            return
        # Keep the submitted body read-only and retry with the same idempotency
        # key: a timeout could have happened after the upstream commit.
        status.update(tr("Send not confirmed. Retry the same message, or close."))
        button.disabled = False
        self.query_one("#dialog-cancel", Button).disabled = False
        button.focus()


def _usage(app) -> None:
    app.notify(tr("/hive inbox · /hive who · /hive read <id> · /hive send <nick> · /hive wake on|off"))


async def command(app, arg: str) -> None:
    presence = getattr(app, "_isymem_hive", None)
    if (not isinstance(presence, Presence) or not presence.joined
            or not _same_workspace(app, presence)):
        app.notify(tr("Hive is not connected in this window."), severity="warning")
        return
    screen = app.screen
    lane = app._foreground_lane()

    def same_view() -> bool:
        return (app.screen is screen and app._foreground_lane() is lane
                and _same_workspace(app, presence))

    parts = arg.split()
    if parts == ["wake", "off"]:
        app._hive_wake_target = None
        app.notify(tr("Hive wake off · notifications only."))
    elif parts == ["wake", "on"]:
        target = _target(app, presence)
        if target is None:
            app.notify(tr("Open a saved conversation before enabling Hive wake."), severity="warning")
            return
        app._hive_wake_target = target
        app.notify(tr("Hive wake on for this conversation · review only."))
    elif not parts or parts == ["inbox"]:
        app.push_screen(InboxDialog(presence))
    elif parts == ["who"]:
        peers = await asyncio.to_thread(presence.peers)
        if not same_view():
            return
        if peers is None:
            app.notify(tr("Hive peer list is unavailable."), severity="warning")
        else:
            app.notify(tr("Hive project: {project} · you: {nick}", project=presence.project,
                           nick=presence.nick))
            app._append("  " + (", ".join(peer.nick for peer in peers) if peers else tr("No other live peers.")))
    elif len(parts) == 2 and parts[0] == "read" and MESSAGE_ID.fullmatch(parts[1]):
        await open_message(app, presence, parts[1], expected=screen)
    elif len(parts) == 2 and parts[0] == "send" and NICK.fullmatch(parts[1]):
        peers = await asyncio.to_thread(presence.peers)
        matches = [peer for peer in (peers or ()) if peer.nick == parts[1]]
        if not same_view():
            return
        if len(matches) == 1:
            app.push_screen(SendDialog(presence, matches[0]))
        else:
            app.notify(tr("That peer is not live in this Hive project."), severity="warning")
    else:
        _usage(app)
