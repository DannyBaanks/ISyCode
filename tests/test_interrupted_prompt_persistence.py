"""A turn interrupted before its answer still leaves the user's words in the conversation.

Closing the app, a cancelled request or a provider drop used to persist the tool
notes and the UI state but not the prompt, so reopening the conversation showed
0 messages and the agent was the only one that remembered what was asked.
"""
import asyncio

from isycode import continuity_recovery
from isycode.streaming import StreamError
from isycode.tui import TUIApp
from isycode.tui_widgets import ChatArea, SelectableText
from isycode.user_defaults import UserDefaultsStore
from test_daily_tui import configure


def _provider(monkeypatch):
    calls = {"n": 0}

    async def complete(provider, messages, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            return {"text": "", "tool_calls": [{"id": "c1", "type": "function",
                    "function": {"name": "workspace_read", "arguments": '{"path":"noted.py"}'}}]}
        raise StreamError("dropped mid-turn")

    async def dispatch(call):
        return call["id"], '{"status":"ok"}'

    monkeypatch.setattr("isycode.tui.provider_complete", complete)
    return calls, dispatch


def _saved(owner, sid):
    outcome, session = owner.resume(sid)
    assert outcome.decision == "ALLOW" and session is not None
    return session


def test_interrupted_turn_saves_the_prompt_and_does_not_duplicate_it_on_retry(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)
    UserDefaultsStore().update(new_workspace="recurring")

    async def no_wait(_delay):
        return None

    monkeypatch.setattr(continuity_recovery, "wait_fixed", no_wait)
    calls, dispatch = _provider(monkeypatch)

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(100, 40)) as pilot:
            await app.wait_for_ready()
            monkeypatch.setattr(app, "_dispatch_chat_tool_impl", dispatch)
            app._start_new_conversation()
            await pilot.pause()

            await app._run_chat("recuerda esto")
            assert app._interrupted_turn is not None
            sid = app._active_chat_session_id
            assert sid is not None
            saved = _saved(app._chat_session_owner, sid)
            assert [(m["role"], m["content"]) for m in saved.messages] == [
                ("user", "recuerda esto")]

            # A retry of the same unanswered prompt continues that message.
            calls["n"] = 0
            await app._run_chat("recuerda esto")
            saved = _saved(app._chat_session_owner, sid)
            assert [m["content"] for m in saved.messages] == ["recuerda esto"]

            # Reopening cold shows the user's words instead of an empty transcript.
            app._start_new_conversation()
            await pilot.pause()
            app._lanes.pop(sid, None)
            await app._resume_chat_session(sid)
            await pilot.pause()
            cards = [widget.selection_text for widget
                     in app.query_one(ChatArea).query(SelectableText).filter(".user-turn")]
            assert "recuerda esto" in cards

    asyncio.run(scenario())


def test_a_completed_turn_still_saves_one_prompt_and_its_answer(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)
    UserDefaultsStore().update(new_workspace="recurring")

    async def no_wait(_delay):
        return None

    monkeypatch.setattr(continuity_recovery, "wait_fixed", no_wait)
    seen = {"n": 0}

    async def complete(provider, messages, **kwargs):
        seen["n"] += 1
        return {"text": "la respuesta", "tool_calls": []}

    monkeypatch.setattr("isycode.tui.provider_complete", complete)

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(100, 40)) as pilot:
            await app.wait_for_ready()
            app._start_new_conversation()
            await pilot.pause()
            await app._run_chat("una pregunta")
            sid = app._active_chat_session_id
            saved = _saved(app._chat_session_owner, sid)
            assert [(m["role"], m["content"]) for m in saved.messages] == [
                ("user", "una pregunta"), ("assistant", "la respuesta")]
            # Asking the same thing again after an answer is a new message.
            await app._run_chat("una pregunta")
            saved = _saved(app._chat_session_owner, sid)
            assert [m["role"] for m in saved.messages] == [
                "user", "assistant", "user", "assistant"]

    asyncio.run(scenario())


def test_submit_during_workspace_startup_saves_the_first_prompt(tmp_path, monkeypatch):
    """Even when startup is slow the first provider call sees a saved prompt."""
    configure(tmp_path, monkeypatch)
    UserDefaultsStore().update(new_workspace="recurring")

    async def scenario():
        app = TUIApp()
        initialize = app._initialize_workspace
        started, release = asyncio.Event(), asyncio.Event()
        observed = []

        async def delayed_initialize():
            started.set()
            await release.wait()
            await initialize()

        async def complete(provider, messages, **kwargs):
            saved = _saved(app._chat_session_owner, app._active_chat_session_id)
            observed.extend(m["content"] for m in saved.messages)
            return {"text": "done", "tool_calls": []}

        monkeypatch.setattr(app, "_initialize_workspace", delayed_initialize)
        monkeypatch.setattr("isycode.tui.provider_complete", complete)
        async with app.run_test(size=(100, 40)):
            await asyncio.wait_for(started.wait(), 30)
            turn = asyncio.create_task(app._run_chat("first prompt"))
            try:
                await asyncio.sleep(0)
                assert not app.ready and not turn.done()
            finally:
                release.set()
            await asyncio.wait_for(turn, 30)
            assert observed == ["first prompt"]
            saved = _saved(app._chat_session_owner, app._active_chat_session_id)
            assert [m["content"] for m in saved.messages] == ["first prompt", "done"]

    asyncio.run(scenario())
