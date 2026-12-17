"""Small things a person reads at a glance: the meter, the thought preview and the Flow chip."""
from __future__ import annotations

from isycode.context_meter import _rate_parts, usage_row
from isycode.tui_widgets import _plain_preview


def test_meter_says_waiting_instead_of_dots():
    speed, total = _rate_parts("measuring t/s · 30 tok", ascii_only=False)
    assert speed == "waiting" and "·" not in speed and total == "30 tok"
    assert _rate_parts("measuring t/s · 30 tok", ascii_only=True)[0].isascii()


def test_incomplete_total_reads_as_a_lower_bound():
    assert _rate_parts("4.0 t/s · 1.33M +? tok", ascii_only=False)[1] == "≥1.33M tok"
    assert _rate_parts("4.0 t/s · 1.33M +? tok", ascii_only=True)[1] == ">=1.33M tok"
    row = usage_row([], 40, "t/s — · 30 +? tok", ascii_only=False).plain
    assert "+?" not in row and "≥30" in row


def test_thought_preview_drops_markdown_marks():
    raw = "## Plan\n**Primero** leo `tui.py` y [la guía](https://example.com)\n- paso uno\n> nota"
    assert _plain_preview(raw) == "Plan Primero leo tui.py y la guía paso uno nota"
    assert _plain_preview("2 * 3 = 6, a_b stays") == "2 * 3 = 6, a_b stays"


def test_flow_chip_takes_the_warning_color():
    from isycode.tui_app_rail import workspace_chip_style
    from isycode.tui_theme import CYAN, MUTED, YELLOW

    assert YELLOW in workspace_chip_style("Flow")
    assert workspace_chip_style("Classic") == CYAN and workspace_chip_style("Security") == MUTED
