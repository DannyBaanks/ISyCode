"""The agent can ask one bounded question. The answer grants nothing."""
import asyncio
import json

from isycode.actions import ACTION_BY_ID
from isycode.tui import TUIApp
from test_daily_tui import configure


def test_asking_the_user_is_not_an_authority_action():
    assert not any("ask" in action_id or "question" in action_id for action_id in ACTION_BY_ID)


def test_question_screen_returns_a_choice_text_or_cancellation(tmp_path, monkeypatch, capsys):
    configure(tmp_path, monkeypatch)

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()

            async def wait_for_screen(screen_id):
                async def wait_until_visible():
                    while app.screen.id != screen_id:
                        await asyncio.sleep(0.01)

                await asyncio.wait_for(wait_until_visible(), timeout=10)
                await pilot.pause()

            choice = asyncio.create_task(app._dispatch_chat_tool({
                "id": "q1",
                "function": {"name": "ask_user", "arguments": json.dumps({
                    "question": "Which fix?",
                    "choices": ["Keep the sibling", "Stage only the probe"],
                })},
            }))
            await wait_for_screen("agent-question")
            await asyncio.wait_for(pilot.click("#ask-choice-1"), timeout=10)
            call_id, payload = await asyncio.wait_for(choice, timeout=10)
            assert call_id == "q1"
            assert json.loads(payload) == {
                "status": "answered", "choice": "Stage only the probe",
            }

            typed = asyncio.create_task(app._dispatch_chat_tool({
                "id": "q2",
                "function": {"name": "ask_user", "arguments": json.dumps({
                    "question": "Anything else?",
                })},
            }))
            await wait_for_screen("agent-question")
            answer = app.screen.query_one("#ask-text")
            assert answer.has_focus
            answer.value = "ship it"
            await asyncio.wait_for(pilot.click("#ask-submit"), timeout=10)
            assert json.loads((await asyncio.wait_for(typed, timeout=10))[1]) == {
                "status": "answered", "text": "ship it",
            }

            cancelled = asyncio.create_task(app._dispatch_chat_tool({
                "id": "q3",
                "function": {"name": "ask_user", "arguments": json.dumps({
                    "question": "Continue?",
                    "choices": ["Yes"],
                })},
            }))
            await wait_for_screen("agent-question")
            await asyncio.wait_for(pilot.press("escape"), timeout=10)
            body = json.loads((await asyncio.wait_for(cancelled, timeout=10))[1])
            assert body == {"status": "cancelled"}
            assert "choice" not in body and "text" not in body

    with capsys.disabled():
        asyncio.run(scenario())


def test_answer_reaches_provider_after_image_falls_back_to_flowsight(tmp_path, monkeypatch):
    from isycode import image_attachments
    from isycode.streaming import StreamError
    from test_flowsight_blind_bridge import PNG

    configure(tmp_path, monkeypatch)
    monkeypatch.setattr(image_attachments, "MAX_TURN_IMAGE_REQUESTS", 2)
    monkeypatch.setattr(image_attachments, "accepts_images", lambda *_: None)
    sent = []

    async def complete(provider, messages, **kwargs):
        user = next(m["content"] for m in messages if m["role"] == "user")
        sent.append(user)
        if len(sent) == 1:
            assert isinstance(user, list)
            raise StreamError("provider closed an incomplete completion stream")
        assert isinstance(user, str) and "FLOWSIGHT" in user
        if len(sent) == 2:
            text = "La captura muestra una terminal."
            kwargs["on_chunk"]("content", text)
            return {"text": text, "tool_calls": [{"id": "check", "function": {
                "name": "ask_user", "arguments": json.dumps({
                    "question": "¿Es correcto?", "choices": ["Sí", "No"]})}}]}
        answer = next(m for m in messages if m.get("tool_call_id") == "check")
        assert json.loads(answer["content"])["data"] == {"status": "answered", "choice": "No"}
        return {"text": "Gracias por corregirme.", "tool_calls": []}

    monkeypatch.setattr("isycode.tui.provider_complete", complete)

    async def scenario():
        app = TUIApp()
        async with app.run_test(size=(80, 24)) as pilot:
            await app.wait_for_ready()
            label = app._image_attachments.capture("image/png", PNG)
            task = asyncio.create_task(app._run_chat(f"{label} ¿Qué ves?"))
            async def wait_for_question():
                while app.screen.id != "agent-question" and not task.done():
                    await pilot.pause(0.05)

            await asyncio.wait_for(wait_for_question(), 10)
            await pilot.pause()
            await pilot.press("down")
            await pilot.click("#ask-minimize")
            await pilot.pause()
            assert not task.done() and len(sent) == 2
            await pilot.click("#ask-resume")
            await pilot.press("enter")
            await asyncio.wait_for(task, 10)
            assert len(sent) == 3
            assert app._history[-1]["content"] == "La captura muestra una terminal.\n\nGracias por corregirme."

    asyncio.run(scenario())
