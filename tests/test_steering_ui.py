import asyncio
import pytest
from isycode.tui import TUIApp
from isycode.user_defaults import UserDefaultsStore
from test_daily_tui import configure


def test_steering_keeps_the_prompt_before_the_steering_message_in_the_saved_session(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)
    UserDefaultsStore().update(new_workspace='recurring')
    monkeypatch.setattr("isycode.reasoning_options.steering_support", lambda provider, model: True)
    async def scenario():
        ready = asyncio.Event()
        snapshots = []
        async def complete(provider, messages, **kwargs):
            import copy
            snapshots.append(copy.deepcopy(messages))
            if len(snapshots) == 1:
                kwargs["on_chunk"]("content", "Partial reply")
                ready.set()
                await asyncio.Event().wait()
            kwargs["on_chunk"]("content", "Updated reply")
            return {"text": "Updated reply", "tool_calls": []}
        monkeypatch.setattr("isycode.tui.provider_complete", complete)
        app = TUIApp()
        async with app.run_test(size=(100, 40)) as pilot:
            await pilot.pause()
            prompt = app.query_one("#prompt-input")
            app._accept_prompt(prompt, "First instruction")
            await asyncio.wait_for(ready.wait(), 5)
            task = app._loop_task
            app._accept_prompt(prompt, "/steer New steering instruction")
            await asyncio.wait_for(task, 5)
            await pilot.pause()
            session = app._chat_session_owner.resume(app._active_chat_session_id)[1]
            pairs = [(m["role"], m["content"]) for m in session.messages]
            assert pairs == [("user", "First instruction"),
                             ("user", "New steering instruction"),
                             ("assistant", "Partial reply\n\nUpdated reply")]
            stamps = [m["sent_at"] for m in session.messages]
            assert stamps[0] <= stamps[1]
            assert session.title == "First instruction"
    asyncio.run(scenario())


def test_steer_cancels_only_provider_request_and_sends_updated_messages(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)
    monkeypatch.setattr("isycode.reasoning_options.steering_support", lambda provider, model: True)
    async def scenario():
        ready = asyncio.Event()
        cancelled = asyncio.Event()
        snapshots = []
        async def complete(provider, messages, **kwargs):
            import copy
            snapshots.append(copy.deepcopy(messages))
            if len(snapshots) == 1:
                kwargs["on_chunk"]("content", "Partial reply")
                ready.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    cancelled.set()
                    raise
            kwargs["on_chunk"]("content", "Updated reply")
            return {"text": "Updated reply", "tool_calls": []}
        monkeypatch.setattr("isycode.tui.provider_complete", complete)
        app = TUIApp()
        async with app.run_test(size=(100, 40)) as pilot:
            await pilot.pause()
            prompt = app.query_one("#prompt-input")
            app._accept_prompt(prompt, "First instruction")
            await asyncio.wait_for(ready.wait(), 5)
            task = app._loop_task
            app._accept_prompt(prompt, "/steer New steering instruction")
            await asyncio.wait_for(task, 5)
            await pilot.pause()
            assert cancelled.is_set()
            assert len(snapshots) == 2
            assert any(m.get("content") == "New steering instruction" for m in snapshots[1])
            assert any(m.get("content") == "Partial reply" for m in snapshots[1])
            assert "Updated reply" in app._history[-1]["content"]
    asyncio.run(scenario())


@pytest.mark.parametrize("failure", ["unresolved", "timeout"])
def test_steer_recovers_from_a_transient_dns_failure(tmp_path, monkeypatch, failure):
    import threading
    from isycode import continuity_recovery
    from isycode.action_runtime import ProviderNetworkOwner
    from isycode.egress import EgressDenied, ReviewedDestination

    configure(tmp_path, monkeypatch)
    monkeypatch.setattr("isycode.reasoning_options.steering_support", lambda provider, model: True)
    waits = []

    async def no_wait(delay):
        waits.append(delay)

    monkeypatch.setattr(continuity_recovery, "wait_fixed", no_wait)
    if failure == "timeout":
        class OnlyTheSecondLookupIsShort:
            """The held lookup expires; the others keep the product's own limit.

            With one short limit for all, a busy runner also expired the retry,
            and the turn went on to a second retry that nobody caused.
            """
            normal, reads = ProviderNetworkOwner.DESTINATION_TIMEOUT_S, 0

            def __get__(self, owner, owner_type=None):
                self.reads += 1
                return 1.0 if self.reads == 2 else self.normal

        monkeypatch.setattr(ProviderNetworkOwner, "DESTINATION_TIMEOUT_S",
                            OnlyTheSecondLookupIsShort())

    reviews = []
    release_timeout = threading.Event()

    def review(url):
        reviews.append(url)
        if len(reviews) == 2:
            if failure == "unresolved":
                raise EgressDenied("provider host did not resolve")
            # Hold this lookup until the retry starts so a slow event loop
            # cannot let the worker finish before the destination timeout.
            release_timeout.wait(30)
        if failure == "timeout" and len(reviews) >= 3:
            release_timeout.set()
        return ReviewedDestination("api.openai.com", 443, ("93.184.216.34",), "https")

    monkeypatch.setattr("isycode.egress.review_destination", review)

    async def scenario():
        ready = asyncio.Event()
        snapshots = []

        async def complete(provider, messages, **kwargs):
            import copy
            snapshots.append(copy.deepcopy(messages))
            if len(snapshots) == 1:
                kwargs["on_chunk"]("content", "Partial reply")
                ready.set()
                await asyncio.Event().wait()
            kwargs["on_chunk"]("content", "Updated reply")
            return {"text": "Updated reply", "tool_calls": []}

        monkeypatch.setattr("isycode.tui.provider_complete", complete)
        app = TUIApp()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            prompt = app.query_one("#prompt-input")
            app._accept_prompt(prompt, "First instruction")
            await asyncio.wait_for(ready.wait(), 30)
            task = app._loop_task
            app._accept_prompt(prompt, "/steer New steering instruction")
            await asyncio.wait_for(task, 30)
            await pilot.pause()
            assert len(reviews) == 3, "the steered request should be retried once"
            assert len(waits) == 1 and waits[0] == 3.0
            assert len(snapshots) == 2
            assert any(m.get("content") == "New steering instruction" for m in snapshots[1])
            assert "Updated reply" in app._history[-1]["content"]
            assert app._queued_messages == []
            shown = "\n".join(str(row) for row in app._active_lane().lines)
            assert "Provider request DENY" not in shown
            assert "Response recovered after 1 automatic retry" in shown

    asyncio.run(scenario())


def test_steering_waits_for_running_tool_and_skips_unstarted_calls(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)
    monkeypatch.setattr("isycode.reasoning_options.steering_support", lambda provider, model: True)
    async def scenario():
        started, finish = asyncio.Event(), asyncio.Event()
        calls, requests = [], []
        async def complete(provider, messages, **kwargs):
            import copy
            requests.append(copy.deepcopy(messages))
            if len(requests) == 1:
                return {"text": "", "tool_calls": [{"id": str(i), "type": "function", "function": {"name": "workspace_read", "arguments": '{"path":"a.py"}'}} for i in range(2)]}
            kwargs["on_chunk"]("content", "Steered after tool")
            return {"text": "Steered after tool", "tool_calls": []}
        async def dispatch(self, call):
            calls.append(call["id"])
            started.set()
            await finish.wait()
            return call["id"], '{"status":"ok"}'
        monkeypatch.setattr("isycode.tui.provider_complete", complete)
        monkeypatch.setattr(TUIApp, "_dispatch_chat_tool", dispatch)
        app = TUIApp()
        async with app.run_test(size=(100, 40)) as pilot:
            await pilot.pause()
            prompt = app.query_one("#prompt-input")
            app._accept_prompt(prompt, "Read")
            await asyncio.wait_for(started.wait(), 5)
            task = app._loop_task
            app._accept_prompt(prompt, "/steer Change direction")
            await pilot.pause()
            assert not task.done() and not finish.is_set()
            finish.set()
            await asyncio.wait_for(task, 5)
            assert calls == ["0"]
            assert any(m.get("role") == "tool" and "skipped" in str(m.get("content")) for m in requests[1])
            assert any(m.get("content") == "Change direction" for m in requests[1])
    asyncio.run(scenario())


@pytest.mark.parametrize("failure", ["empty", "reasoning_only", "unsupported", "auth"])
def test_empty_steer_returns_to_queue_and_resumes_original_request(tmp_path, monkeypatch, failure):
    configure(tmp_path, monkeypatch)
    monkeypatch.setattr("isycode.reasoning_options.steering_support", lambda *args: None)
    async def scenario():
        ready = asyncio.Event()
        snapshots = []
        async def complete(provider, messages, **kwargs):
            import copy
            snapshots.append(copy.deepcopy(messages))
            if len(snapshots) == 1:
                ready.set()
                await asyncio.Event().wait()
            if len(snapshots) == 2:
                from isycode.providers import ProviderError
                if failure == "unsupported":
                    raise ProviderError("unsupported", 400, '{"error":{"code":"unsupported_steering"}}')
                if failure == "auth":
                    raise ProviderError("unauthorized", 401)
                if failure == "reasoning_only":
                    kwargs["on_chunk"]("reasoning", "working")
                    assert not list(app.query(".user-turn"))[-1].has_class("pending")
                return {"text": "", "tool_calls": []}
            kwargs["on_chunk"]("content", "Original completed")
            return {"text": "Original completed", "tool_calls": []}
        monkeypatch.setattr("isycode.tui.provider_complete", complete)
        app = TUIApp()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            task = asyncio.create_task(app._run_chat("Original"))
            app._loop_task = task
            await asyncio.wait_for(ready.wait(), 5)
            app._accept_prompt(app.query_one("#prompt-input"), "/steer Later idea")
            await asyncio.wait_for(task, 5)
            assert app._queued_messages == ["Later idea"]
            await pilot.pause()
            assert all(row[1] != "Later idea" for row in app._active_lane().lines)
            assert not list(app.query(".user-turn"))
            from isycode.capability_observations import observed
            assert observed("openai", "gpt-6-luna", "steer") is (False if failure == "unsupported" else None)
            assert len(snapshots) == (2 if failure == "auth" else 3)
            assert any(m.get("content") == "Later idea" for m in snapshots[1])
            if failure != "auth":
                assert not any(m.get("content") == "Later idea" for m in snapshots[2])
                assert app._history[-1]["content"] == "Original completed"
    asyncio.run(scenario())


def test_cancelled_thinking_turn_does_not_reuse_previous_thought_block(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)

    async def scenario():
        thinking_started = asyncio.Event()
        turn = {"n": 0}

        async def complete(provider, messages, **kwargs):
            turn["n"] += 1
            if turn["n"] == 1:
                kwargs["on_chunk"]("reasoning", "first turn thinking")
                thinking_started.set()
                await asyncio.Event().wait()
            kwargs["on_chunk"]("reasoning", "second turn thinking")
            kwargs["on_chunk"]("content", "Second done")
            return {"text": "Second done", "tool_calls": []}

        monkeypatch.setattr("isycode.tui.provider_complete", complete)
        app = TUIApp()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            from isycode.tui_widgets import ChatArea, ThoughtBlock
            t1 = asyncio.create_task(app._run_chat("First"))
            app._loop_task = t1
            await asyncio.wait_for(thinking_started.wait(), 5)
            await pilot.pause()
            blocks_after_1 = list(app.query_one(ChatArea).query(ThoughtBlock))
            assert len(blocks_after_1) == 1
            t1.cancel()
            await asyncio.gather(t1, return_exceptions=True)
            await pilot.pause()

            t2 = asyncio.create_task(app._run_chat("Second"))
            app._loop_task = t2
            await asyncio.wait_for(t2, 5)
            await pilot.pause()
            blocks_after_2 = list(app.query_one(ChatArea).query(ThoughtBlock))
            assert len(blocks_after_2) == 2
            assert blocks_after_2[0] is not blocks_after_2[1]
            assert "second turn thinking" not in str(blocks_after_2[0]._body.render())
            assert "second turn thinking" in str(blocks_after_2[1]._body.render())

    asyncio.run(scenario())


def test_chained_steer_is_accepted_while_previous_steer_is_active(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)
    monkeypatch.setattr("isycode.reasoning_options.steering_support", lambda provider, model: True)

    async def scenario():
        ready1 = asyncio.Event()
        ready2 = asyncio.Event()
        snapshots = []

        async def complete(provider, messages, **kwargs):
            import copy
            snapshots.append(copy.deepcopy(messages))
            if len(snapshots) == 1:
                ready1.set()
                await asyncio.Event().wait()
            if len(snapshots) == 2:
                ready2.set()
                await asyncio.Event().wait()
            kwargs["on_chunk"]("content", "Final steered answer")
            return {"text": "Final steered answer", "tool_calls": []}

        monkeypatch.setattr("isycode.tui.provider_complete", complete)
        app = TUIApp()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            task = asyncio.create_task(app._run_chat("Initial"))
            app._loop_task = task
            await asyncio.wait_for(ready1.wait(), 5)
            prompt = app.query_one("#prompt-input")
            app._accept_prompt(prompt, "/steer First steer")
            await asyncio.wait_for(ready2.wait(), 5)
            app._accept_prompt(prompt, "/steer Second steer")
            await asyncio.wait_for(task, 5)
            assert len(snapshots) == 3
            assert any(m.get("content") == "First steer" for m in snapshots[2])
            assert any(m.get("content") == "Second steer" for m in snapshots[2])

    asyncio.run(scenario())


@pytest.mark.parametrize("boundary", ["thinking", "before_tools", "during_tool", "after_last_tool"])
def test_enter_joins_the_current_turn_at_a_safe_boundary(tmp_path, monkeypatch, boundary):
    from isycode.tui import plain_text

    configure(tmp_path, monkeypatch)
    monkeypatch.setattr("isycode.reasoning_options.steering_support", lambda *_: None)

    async def scenario():
        ready, release = asyncio.Event(), asyncio.Event()
        sent, executed = [], []
        received, finish = asyncio.Event(), asyncio.Event()
        respond, streaming = asyncio.Event(), asyncio.Event()

        async def complete(provider, messages, **kwargs):
            sent.append([m.copy() for m in messages])
            if len(sent) == 1:
                kwargs["on_chunk"]("reasoning", "working")
                if boundary in {"thinking", "before_tools"}:
                    ready.set()
                    await release.wait()
                if boundary == "thinking":
                    kwargs["on_chunk"]("content", "old answer")
                    kwargs["on_chunk"]("content", "stale delta")
                    await asyncio.Event().wait()
                count = 1 if boundary == "after_last_tool" else 2
                return {"text": "", "tool_calls": [
                    {"id": str(i), "type": "function", "function": {
                        "name": "workspace_read", "arguments": '{"path":"a.py"}'}} for i in range(count)]}
            received.set()
            await respond.wait()
            if boundary in {"thinking", "during_tool"}:
                kwargs["on_chunk"]("reasoning", "reviewing the new request")
            else:
                kwargs["on_chunk"]("content", "Updated")
            streaming.set()
            await finish.wait()
            return {"text": "Updated", "tool_calls": []}

        async def dispatch(self, call):
            executed.append(call["id"])
            ready.set()
            await release.wait()
            return call["id"], '{"status":"ok","text":"previous result"}'

        monkeypatch.setattr("isycode.tui.provider_complete", complete)
        monkeypatch.setattr(TUIApp, "_dispatch_chat_tool", dispatch)
        app = TUIApp()
        async with app.run_test(size=(120, 40)) as pilot:
            await app.wait_for_ready()
            prompt = app.query_one("#prompt-input")
            app._accept_prompt(prompt, "Start")
            task = app._loop_task
            await asyncio.wait_for(ready.wait(), 5)
            prompt.load_text("Use smaller batches")
            await pilot.press("enter")
            assert app._queued_messages == ["Use smaller batches"]
            assert "Use smaller batches" in app.query_one("#queued-box").title
            assert not task.done() and len(sent) == 1
            assert not any("Use smaller batches" in str(row) for row in app._active_lane().lines)
            prompt.load_text("unfinished draft")
            release.set()
            await asyncio.wait_for(received.wait(), 5)
            await pilot.pause()
            assert app._loop_task is task and not app._queued_messages
            assert [m["content"] for m in sent[1] if m["role"] == "user"][-1] == "Use smaller batches"
            assert not any("stale delta" in str(m) for m in sent[1])
            assert executed == (["0"] if boundary in {"during_tool", "after_last_tool"} else [])
            results = [m for m in sent[1] if m["role"] == "tool"]
            if boundary == "during_tool":
                assert "previous result" in results[0]["content"] and "skipped" in results[1]["content"]
            assert "Pending" in str(list(app.query(".user-turn"))[-1].border_subtitle)
            respond.set()
            await asyncio.wait_for(streaming.wait(), 5)
            await pilot.pause()
            assert not task.done()
            card = list(app.query(".user-turn"))[-1]
            assert not card.has_class("pending") and not card.border_subtitle
            app._repaint_conversation()
            await pilot.pause()
            card = list(app.query(".user-turn"))[-1]
            assert plain_text(card) == "Use smaller batches"
            assert not card.has_class("pending") and not card.border_subtitle
            finish.set()
            await asyncio.wait_for(task, 5)
            await pilot.pause()
            assert prompt.text == "unfinished draft" and len(sent) == 2
            assert [plain_text(card) for card in app.query(".user-turn")] == ["Start", "Use smaller batches"]
            assert not list(app.query(".user-turn"))[-1].border_subtitle
            assert not any("steer" in str(row).lower() for row in app._active_lane().lines)
    asyncio.run(scenario())


def test_auto_followups_preserve_order_on_rejection_without_repeating(tmp_path, monkeypatch):
    from isycode.tui import plain_text
    from isycode.localization import configure_locale

    configure(tmp_path, monkeypatch)
    monkeypatch.setattr("isycode.reasoning_options.steering_support", lambda *_: None)

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(100, 34)) as pilot:
            await app.wait_for_ready()
            configure_locale("es")
            task = asyncio.create_task(asyncio.Event().wait())
            app._loop_task = app._chat_turn_task = task
            prompt = app.query_one("#prompt-input")
            try:
                for msg in ("primero", "segundo", "segundo"):
                    app._accept_prompt(prompt, msg)
                app._queued_messages.append("next turn only")
                app._accept_prompt(prompt, "tercero")
                assert app._take_turn_followups()
                assert app._pending_steering == ["primero", "segundo", "segundo"]
                assert app._queued_messages == ["next turn only", "tercero"]
                app._repaint_conversation()
                await pilot.pause()
                assert all("Pendiente" in str(card.border_subtitle) for card in app.query(".user-turn"))
                app._update_followups(["primero", "segundo"], status="responding")
                assert [card.has_class("pending") for card in app.query(".user-turn")] == [False, False, True]
                app._return_steering_to_queue(app._pending_steering)
                app._pending_steering.clear()
                await pilot.pause()
                assert not app._take_turn_followups()
                assert app._queued_messages == ["primero", "segundo", "segundo", "next turn only", "tercero"]
                assert not list(app.query(".user-turn"))
                assert "volvió a la cola" in plain_text(app.query_one("#queue-warning"))
                assert "steer" not in str(app._active_lane().operational_log).lower()
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                app._loop_task = app._chat_turn_task = None
                configure_locale("en")
    asyncio.run(scenario())


def test_enter_waits_for_a_separate_turn_when_model_cannot_take_followups(tmp_path, monkeypatch):
    from isycode.tui import plain_text

    configure(tmp_path, monkeypatch)
    monkeypatch.setattr("isycode.reasoning_options.steering_support", lambda *_: False)

    async def scenario():
        ready, release, next_turn = asyncio.Event(), asyncio.Event(), asyncio.Event()
        turns = []

        async def complete(provider, messages, **kwargs):
            turns.append(app._loop_task)
            if len(turns) == 1:
                kwargs["on_chunk"]("reasoning", "thinking")
                ready.set()
                await release.wait()
                kwargs["on_chunk"]("content", "First answer")
                await asyncio.sleep(0)
                return {"text": "First answer", "tool_calls": []}
            assert messages[-1]["content"].endswith("Next question")
            next_turn.set()
            return {"text": "Second answer", "tool_calls": []}

        monkeypatch.setattr("isycode.tui.provider_complete", complete)
        app = TUIApp()
        async with app.run_test(size=(80, 24)) as pilot:
            await app.wait_for_ready()
            prompt = app.query_one("#prompt-input")
            app._accept_prompt(prompt, "First question")
            await asyncio.wait_for(ready.wait(), 5)
            prompt.load_text("Next question")
            await pilot.press("enter")
            release.set()
            await asyncio.wait_for(next_turn.wait(), 5)
            await asyncio.wait_for(turns[-1], 5)
            await pilot.pause()
            assert len(turns) == 2 and turns[0] is not turns[1]
            assert [plain_text(card) for card in app.query(".user-turn")] == ["First question", "Next question"]
            assert not app._queued_messages and not app._pending_steering
    asyncio.run(scenario())
