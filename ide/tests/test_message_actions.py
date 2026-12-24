"""Message actions, neon recommendations and conversation forking."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from core.conversations import ConversationStore
from core.recommendations import split_recommendations
from ui.panels.chat import (
    ChatPanel,
    MessageBubble,
    RecommendationRow,
    _render_markdown,
    decode_code_copy_href,
)

@pytest.fixture(scope="session")
def qapp():
    return QApplication.instance() or QApplication([])


MARKER = '<!--isycode-next:["Corre los tests", "Abre el PR", "Resume el cambio"]-->'


def test_recommendations_good_bad_absent():
    visible, recs = split_recommendations(f"Listo.\n\n{MARKER}")
    assert visible == "Listo."
    assert recs == ["Corre los tests", "Abre el PR", "Resume el cambio"]
    # Absent: untouched.
    assert split_recommendations("Sin marcador") == ("Sin marcador", [])
    # Malformed / wrong shape: marker stripped, no bubbles (fail-closed).
    for bad in (
        "Hola\n<!--isycode-next:no-json-->",
        'Hola\n<!--isycode-next:["solo una"]-->',
        'Hola\n<!--isycode-next:["a", "a", "b"]-->',
        'Hola\n<!--isycode-next:["a", "", "b"]-->',
        'Hola\n<!--isycode-next:[1, 2, 3]-->',
    ):
        visible, recs = split_recommendations(bad)
        assert visible == "Hola" and recs == []


def test_code_block_copy_link_roundtrip():
    html = _render_markdown("```python\nprint('hola')\n```")
    assert "Copiar código" in html
    href = html.split('href="', 1)[1].split('"', 1)[0]
    assert decode_code_copy_href(href) == "print('hola')\n"
    assert decode_code_copy_href("https://example.com") is None


def test_store_fork_copies_prefix_and_keeps_original(tmp_path):
    store = ConversationStore(tmp_path)
    session = store.create(provider="p", model="m", protocol="openai")
    turn = store.begin(session, "pregunta", "p", "m", "openai")
    store.append_response(session, turn, "respuesta")
    store.finish(turn, "completed")
    forked = store.fork(session, 1)
    assert [m["content"] for m in store.transcript(forked)] == ["pregunta"]
    assert len(store.transcript(session)) == 2  # original intact
    seeded = store.create_seeded(
        [{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}],
        provider="p", model="m")
    assert [m["role"] for m in store.transcript(seeded)] == ["user", "assistant"]


def test_message_bubble_actions_copy_and_signals(qapp):
    bubble = MessageBubble("**hola**", is_user=False)
    bubble.show()
    seen = []
    bubble.retry_requested.connect(lambda: seen.append("retry"))
    bubble.branch_requested.connect(lambda: seen.append("branch"))
    bubble.actions._buttons["copy"].click()
    assert QGuiApplication.clipboard().text() == "**hola**"
    assert bubble.actions._buttons["copy"].text() == "Copiado ✓"
    bubble.actions._buttons["retry"].click()
    bubble.actions._buttons["branch"].click()
    assert seen == ["retry", "branch"]


def test_chat_records_and_recommendation_row(qapp):
    panel = ChatPanel()
    panel.resize(900, 700)
    panel.show()
    panel.add_user_message("hazlo")
    panel.start_assistant_stream()
    panel.append_chunk(f"Hecho.\n\n{MARKER}")
    panel.end_assistant_stream()
    assert panel.message_records() == [
        {"role": "user", "content": "hazlo"},
        {"role": "assistant", "content": "Hecho."},  # marker hidden
    ]
    rows = panel.findChildren(RecommendationRow)
    assert len(rows) == 1 and len(rows[0].bubbles) == 3
    widths = [b.width() for b in rows[0].bubbles]
    assert max(widths) - min(widths) <= 1  # same size
    assert all(b.height() == 46 for b in rows[0].bubbles)
    sent = []
    panel.prompt_submitted.connect(sent.append)
    QTest.mouseClick(rows[0].bubbles[0], Qt.MouseButton.LeftButton)
    assert sent == ["Corre los tests"]


def test_neon_bubble_tooltip_has_full_text_and_marquee_overflows(qapp):
    long_text = "Revisa el panel de GitHub y mergea el PR cuando el CI termine de correr"
    row = RecommendationRow([long_text, "corta", "otra"])
    row.resize(600, 60)
    row.show()
    bubble = row.bubbles[0]
    assert long_text in bubble.toolTip()
    assert bubble._overflows()
    assert bubble._timer.isActive()  # neon sign scrolling
    bubble.enterEvent(None)
    assert not bubble._timer.isActive()  # hover pauses it


def test_retry_branch_signals_carry_record_index(qapp):
    panel = ChatPanel()
    panel.add_user_message("uno")
    panel.start_assistant_stream()
    panel.append_chunk("respuesta")
    panel.end_assistant_stream()
    seen = []
    panel.message_retry_requested.connect(lambda i: seen.append(("retry", i)))
    panel.message_branch_requested.connect(lambda i: seen.append(("branch", i)))
    bubbles = panel.findChildren(MessageBubble)
    bubbles[0].actions._buttons["branch"].click()
    assert seen == [("branch", 0)]
