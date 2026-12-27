"""Reconnection schedule and the retry button that used to do nothing.

Danny's schedule, from the first failure: every 5 s to 0:30, every 10 s to
1:30, every 30 s to 3:00. A provider retry-after larger than the next slot
wins. Auth, credit, permission, missing model and malformed requests fail
fast. The button bug: QPushButton.clicked(bool) overwrote the saved prompt
with False, so "Reintentar mismo modelo" silently did nothing.
"""
from __future__ import annotations

import asyncio
import json
import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import httpx
import pytest

import core.agent.run as run_module
from core.agent.providers.base import CompletionResponse, ProviderConfig, ProviderEvent
from core.agent.providers.failures import RETRY_OFFSETS, http_failure, retry_wait
from core.agent.providers.pace import Pace
from tests.test_swarm2_core import _collect, _make_agent, _SequenceProvider

ADAPTION = ProviderConfig("Adaption", "openai-compatible", "qwen4-35b-a3b",
                          "https://api.prod.adaptionlabs.ai/api/v1")
SPUR = ProviderConfig("SPUR", "openai-compatible", "spur-deepseek-v4", "https://ai.spuric.com/v1")
LIMIT = b'{"error":{"message":"Inference rate limit reached for this user; retry after 60 seconds"}}'


def _waits(exc, start=0.0):
    waits, elapsed = [], start
    while (wait := retry_wait(exc, elapsed)) is not None:
        waits.append(wait)
        elapsed += wait
    return waits, elapsed


def test_schedule_is_5_10_30_until_three_minutes():
    waits, elapsed = _waits(http_failure(SPUR, 503, {}, b""))
    assert waits == [5, 5, 5, 5, 5, 5, 10, 10, 10, 10, 10, 10, 30, 30, 30]
    assert elapsed == 180
    assert RETRY_OFFSETS == (5, 10, 15, 20, 25, 30, 40, 50, 60, 70, 80, 90, 120, 150, 180)


def test_transient_failures_retry_and_the_rest_fail_fast():
    for exc in (http_failure(ADAPTION, 429, {}, b""), http_failure(SPUR, 500, {}, b""),
                httpx.ReadTimeout(""), httpx.ConnectError("")):
        assert retry_wait(exc, 0) == 5
    for status in (400, 401, 402, 403, 404, 422):
        assert retry_wait(http_failure(SPUR, status, {}, b""), 0) is None, status


def test_retry_after_larger_than_the_slot_wins():
    exc = http_failure(ADAPTION, 429, {"retry-after": "60"}, LIMIT)
    assert retry_wait(exc, 0) == 60          # never before the provider asked
    assert retry_wait(exc, 60) == 60         # asked again from that failure
    assert retry_wait(exc, 120) == 60        # lands exactly on 3:00
    assert retry_wait(exc, 180) is None      # window used up
    assert retry_wait(http_failure(ADAPTION, 429, {"retry-after": "3600"}, b""), 0) is None
    # A shorter retry-after does not pull the schedule earlier.
    assert retry_wait(http_failure(ADAPTION, 429, {"retry-after": "2"}, b""), 0) == 5


def test_rate_limit_names_the_account_not_the_model():
    error = http_failure(ADAPTION, 429, {}, LIMIT)
    assert "tokens por minuto de tu cuenta" in str(error)
    assert "Cambiar de modelo dentro de Adaption no lo evita" in str(error)


class _Script(_SequenceProvider):
    def __init__(self, *steps):
        super().__init__([])
        self.steps = list(steps)

    async def stream_completion(self, messages, tools=None):
        self.seen_messages.append(json.loads(json.dumps(messages)))
        for event in self.steps.pop(0):
            if isinstance(event, Exception):
                raise event
            yield event


def _done(text=""):
    return ProviderEvent("completed", response=CompletionResponse(text, None, "stop"))


@pytest.fixture
def fake_clock(monkeypatch):
    """A clock only the pauses advance: three minutes in no time."""
    now = [1000.0]
    pauses = []

    async def pause(self, seconds, why, **kw):
        pauses.append((seconds, why, kw))
        now[0] += seconds
    monkeypatch.setattr(run_module.Agent, "_pause", pause)
    monkeypatch.setattr(run_module, "PACE", Pace(clock=lambda: now[0]))
    return now, pauses


def test_success_on_a_later_attempt_keeps_the_turn(tmp_path, fake_clock):
    now, pauses = fake_clock
    down = http_failure(SPUR, 503, {}, b"")
    provider = _Script([down], [down], [ProviderEvent("text", "listo"), _done("listo")])
    agent = _make_agent(tmp_path, provider)
    agent._clock = lambda: now[0]
    events = []
    agent.on_progress = events.append
    assert asyncio.run(_collect(agent.run("hola"))) == "listo"
    assert [wait for wait, _, _ in pauses] == [5, 5]
    assert [kw["attempt"] for _, _, kw in pauses] == [1, 2]
    assert agent.retry_state["attempts"] == 2


def test_exhaustion_at_three_minutes_raises_with_state(tmp_path, fake_clock):
    now, pauses = fake_clock
    down = http_failure(ADAPTION, 429, {}, b"")
    provider = _Script(*[[down]] * 20)
    agent = _make_agent(tmp_path, provider)
    agent._clock = lambda: now[0]
    with pytest.raises(Exception, match="tokens por minuto"):
        asyncio.run(_collect(agent.run("hola")))
    assert [wait for wait, _, _ in pauses] == [5] * 6 + [10] * 6 + [30] * 3
    assert agent.retry_state["exhausted"] is True
    assert agent.retry_state["attempts"] == 15
    assert agent.retry_state["elapsed"] == 180


def test_cancel_during_the_wait_stops_at_once(tmp_path):
    agent = _make_agent(tmp_path, _Script())

    async def scenario():
        task = asyncio.create_task(agent._pause(60, "esperando"))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    asyncio.run(scenario())
    assert agent._retry_waiting is False


def test_retry_now_never_beats_the_providers_wait(tmp_path):
    agent = _make_agent(tmp_path, _Script())
    assert agent.request_retry_now() is False  # nothing waiting

    async def scenario():
        task = asyncio.create_task(agent._pause(60, "esperando", not_before=60))
        await asyncio.sleep(0.05)
        assert agent.request_retry_now() is False  # provider asked for this wait
        agent._retry_not_before = agent._clock() - 1
        assert agent.request_retry_now() is True
        await asyncio.wait_for(task, timeout=2)  # the rest of the wait is skipped
    asyncio.run(scenario())


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def test_retry_button_click_really_calls_back(qapp):
    from PySide6.QtWidgets import QPushButton
    from ui.panels.chat import ChatPanel
    chat = ChatPanel()
    calls = []
    prompt = "hola mundo"
    card = chat.add_recovery_card("Error", "429", [
        ("Reintentar mismo modelo", lambda p=prompt: calls.append(p)),
        ("Revisar Providers", lambda: calls.append("providers")),
    ])
    buttons = {b.text(): b for b in card.findChildren(QPushButton)}
    buttons["Reintentar mismo modelo"].click()
    buttons["Revisar Providers"].click()
    assert calls == ["hola mundo", "providers"]  # not [False, ...]


def test_rate_card_offers_real_exits_and_retry_resumes(qapp, tmp_path, monkeypatch):
    from ui.app import AppController
    from ui.main_window import MainWindow
    win = MainWindow(controller=AppController(tmp_path))
    win._last_prompt = "revisa WINS"
    win._worker = SimpleNamespace(isRunning=lambda: False, isFinished=lambda: True, last_diagnostic={
        "kind": "rate",
        "retry": {"attempts": 15, "elapsed": 180, "exhausted": True,
                  "used_last_minute": 117_000, "ceiling": None, "context_tokens": 39_000}})
    started = []
    monkeypatch.setattr(win, "_start_agent", lambda prompt, **kw: started.append((prompt, kw)))
    win._on_agent_error("PROVIDER_HTTP_429 · límite de cuenta · paso 5 · provider_wait")
    card = win.chat.messages_layout.itemAt(win.chat.messages_layout.count() - 2).widget()
    assert hasattr(card, "provider_combo") and not hasattr(card, "model_combo")
    texts = [b.text() for b in card.action_buttons]
    assert "Compactar contexto y reintentar" in texts
    retry = card.action_buttons[texts.index("Reintentar mismo modelo")]
    retry.click()
    assert started and "Continúa exactamente" in started[0][0]  # resumes, never repeats the prompt
    assert started[0][1] == {"compact_first": False}
    win._worker = None


def test_countdown_leads_the_wait_note_so_elision_cannot_hide_it(tmp_path):
    """24 dic 2026 en vivo: «reintento 1 de 15» sin cuenta atrás visible.

    The countdown existed but rode at the end of a ~130-char note, and the
    meter strip elides on the right, so the wait looked frozen. The seconds
    left must lead the note, where no elision can cut them.
    """
    agent = _make_agent(tmp_path, _Script())
    events = []
    agent.on_progress = events.append
    note = ("Adaption llegó al límite de tokens por minuto de tu cuenta; "
            "reintento 1 de 15 · ~134k tok/min enviados por este IDE (estimado)")

    async def scenario():
        task = asyncio.create_task(agent._pause(60, note, attempt=1))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    asyncio.run(scenario())
    waiting = [e for e in events if e.get("phase") == "retrying"]
    assert waiting, "the pause must report progress while it waits"
    first = waiting[0]
    assert first["countdown"] == 60
    assert first["note"].startswith("sigo en 60 s"), first["note"]
    assert "reintento 1 de 15" in first["note"]
