"""The transcript column stays centred on the composer, cards included.

Regression: a Bash card whose output held a long URL/JSON line forced the
whole transcript container wider than the viewport (QLabel minimum width =
longest unbreakable line), so cards were clipped at the right and drifted
away from the centred composer column.
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QPoint
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from ui import theme
from ui.panels.chat import ChatPanel

COMMAND = ("cd /home/danny/Development/ISyCo_Git/ISyCode && gh run list "
           "--branch feat/isycompact-2412 --limit 30 --json "
           "databaseId,headSha,status,conclusion,workflowName,createdAt 2>&1 | head -60")
OUTPUT = "\n".join([
    "Tests (macOS) pending 0 https://github.com/DannyBaanks/ISyCode/actions/runs/51682970650/job/159762631774",
    '[{"conclusion":"","createdAt":"2026-12-24T23:02:48Z","databaseId":51682970650,'
    '"headSha":"39884d4ab2bc8ef27f3ffec06301f76d8c811c32","status":"in_progress"}]',
])


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance() or QApplication([])
    theme.apply_theme(app)
    return app


def _edges(panel, widget):
    point = widget.mapTo(panel, QPoint(0, 0))
    return point.x(), point.x() + widget.width()


@pytest.mark.parametrize("width,height", [(1680, 1000), (640, 1100)])
def test_tool_and_recovery_cards_align_with_composer(qapp, width, height):
    panel = ChatPanel()
    panel.resize(width, height)
    panel.show()
    QTest.qWait(50)
    try:
        panel.add_user_message("Hola, revisa el CI del PR 196")
        panel.append_chunk("Claro, reviso los checks.")
        cards = []
        for _ in range(3):
            card = panel.add_tool_call("bash", {"command": COMMAND})
            card.set_result(True, stdout=OUTPUT)
            cards.append(card)
        assert not cards[-1].isVisible()
        panel._streaming_bubble.tools_toggle.click()
        recovery = panel.add_recovery_card(
            "Error en el turno del agente",
            "AGENT_INTERNAL_ERROR · https://github.com/DannyBaanks/ISyCode/actions/"
            "runs/51682970650/job/159762631774 sin respuesta",
            [("Reintentar mismo modelo", lambda: None)],
        )
        QTest.qWait(200)
        assert cards[-1].isVisible()
        composer = _edges(panel, panel.composer_box)
        # Same centred column: identical left and right edges, never wider.
        assert _edges(panel, cards[-1]) == composer
        assert _edges(panel, recovery) == composer
        assert _edges(panel, panel._streaming_bubble) == composer
        assert panel.messages_container.width() <= panel.scroll.viewport().width()
        # The long output wraps inside the card instead of being clipped.
        assert cards[-1].console.width() <= cards[-1].width()
        assert cards[-1].console.height() > 40
    finally:
        panel.close()


def test_meter_and_composer_are_one_box(qapp):
    from ui.token_meter import TokenMeter

    panel = ChatPanel()
    meter = TokenMeter()
    panel.set_meter(meter)
    panel.resize(1680, 1000)
    panel.show()
    QTest.qWait(50)
    try:
        panel.add_user_message("Hola")  # leaves the empty state: meter shows
        QTest.qWait(50)
        assert meter.isVisible()
        # Inside the composer box, same edges, strip above the writing area:
        # the blue line at its bottom is the only divider, no gap, no border.
        assert meter.parentWidget() is panel.composer_box
        box_edges = _edges(panel, panel.composer_box)
        assert _edges(panel, meter) == (box_edges[0] + 1, box_edges[1] - 1)  # inside its border
        meter_bottom = meter.mapTo(panel, QPoint(0, meter.height())).y()
        input_top = panel.input.mapTo(panel, QPoint(0, 0)).y()
        assert 0 <= input_top - meter_bottom <= 8
        # The cat's home is the flat stretch over the tok/s counter.
        assert panel.life.meter is meter
        assert panel.life.home_x() > meter.flat_zones()[1]
    finally:
        panel.close()
