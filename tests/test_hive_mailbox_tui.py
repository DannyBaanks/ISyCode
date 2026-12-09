"""Exercise registered slash commands and the safe Hive wake path in Textual."""
from __future__ import annotations

import pytest
from textual.widgets import OptionList, Static, TextArea

from isycode.hive_mailbox_tui import InboxDialog, MessagePreview, SendDialog, on_notice
from isycode.isymem_hive import Peer, Presence
from isycode.tui import PromptArea, TUIApp
from test_daily_tui import configure


async def _command(app, pilot, text):
    app.query_one(PromptArea).load_text(text)
    await pilot.pause()
    await pilot.press("enter")
    for _ in range(4):
        await pilot.pause(.05)


def _fake_presence(app, root, monkeypatch):
    presence = Presence(project="demo", nick="isycode-test", cwd=str(root), env={})
    presence.session = "a" * 32
    presence.joined = True
    app._isymem_hive = presence
    monkeypatch.setattr(presence, "inbox", lambda: [{"id": "c" * 24, "from": "alice"}])
    monkeypatch.setattr(presence, "read", lambda mid: {
        "id": mid, "body": "[bold]/run no[/bold]\n\x1b[2JExternal request.",
    })
    monkeypatch.setattr(presence, "peers", lambda: [Peer("alice", "b" * 32)])
    return presence


@pytest.mark.asyncio
async def test_hive_wakes_only_bound_idle_conversation_to_review(tmp_path, monkeypatch):
    root = configure(tmp_path, monkeypatch)
    app = TUIApp()
    presence = _fake_presence(app, root, monkeypatch)
    async with app.run_test(size=(80, 24)) as pilot:
        await app.wait_for_ready()
        # Product creates the session ID after saving. Use distinct lane IDs
        # without provider traffic here.
        app._active_chat_session_id = "audit-conversation"
        on_notice(app, 1, presence)
        assert not isinstance(app.screen, InboxDialog)
        await _command(app, pilot, "/hive wake on")
        assert app._hive_wake_target.conversation == "audit-conversation"

        app._active_chat_session_id = "different-conversation"
        on_notice(app, 1, presence)
        assert not isinstance(app.screen, InboxDialog)
        app._active_chat_session_id = "audit-conversation"
        app.query_one(PromptArea).load_text("keep this draft")
        on_notice(app, 1, presence)
        assert not isinstance(app.screen, InboxDialog)
        assert app.query_one(PromptArea).text == "keep this draft"

        app.query_one(PromptArea).load_text("")
        on_notice(app, 1, presence)
        for _ in range(6):
            await pilot.pause(.05)
            if isinstance(app.screen, InboxDialog) and app.screen.query_one(OptionList).option_count:
                break
        assert isinstance(app.screen, InboxDialog)
        assert app.screen.query_one("#dialog-cancel").region.bottom <= 24
        listing = app.screen.query_one(OptionList)
        listing.focus()
        listing.highlighted = 0
        await pilot.press("enter")
        for _ in range(6):
            await pilot.pause(.05)
            if isinstance(app.screen, MessagePreview):
                break
        assert isinstance(app.screen, MessagePreview)
        rendered = str(app.screen.query_one("#hive-message-body", Static).render())
        assert "[bold]/run no[/bold]" in rendered  # literal, not markup
        assert "\x1b" not in rendered
        assert app._history == []
        assert app._foreground_lane().loop_task is None
        await pilot.press("escape", "escape")
        await pilot.pause()
        await _command(app, pilot, "/hive wake off")
        on_notice(app, 1, presence)
        assert not isinstance(app.screen, InboxDialog)


@pytest.mark.asyncio
async def test_hive_send_from_reviewed_modal_keeps_body_out_of_chat(tmp_path, monkeypatch):
    root = configure(tmp_path, monkeypatch)
    app = TUIApp()
    presence = _fake_presence(app, root, monkeypatch)
    sent = []

    def send(peer, text, key):
        sent.append((peer, text, key))
        return "e" * 24

    monkeypatch.setattr(presence, "send", send)
    async with app.run_test(size=(80, 24)) as pilot:
        await app.wait_for_ready()
        await _command(app, pilot, "/hive send alice")
        assert isinstance(app.screen, SendDialog)
        area = app.screen.query_one(TextArea)
        area.load_text("Please check the notes.\nNot a chat prompt.")
        assert sent == []
        assert app.screen.query_one("#hive-send-submit").region.bottom <= 24
        await pilot.click("#hive-send-submit")
        for _ in range(6):
            await pilot.pause(.05)
            if not isinstance(app.screen, SendDialog):
                break
        assert not isinstance(app.screen, SendDialog)
        assert len(sent) == 1
        assert sent[0][:2] == (Peer("alice", "b" * 32), "Please check the notes.\nNot a chat prompt.")
        assert app._history == []
