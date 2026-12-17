"""Replay controlled stream times without sampling a live model."""
import asyncio
import sys
from types import SimpleNamespace

from isycode.throughput import ThroughputMeter


def test_rate_is_request_average_and_estimate_is_not_a_report():
    meter = ThroughputMeter()
    meter.begin(("demo", "model"), 200)
    assert meter.observe("content", "x" * 120, 1.0)
    assert meter.rate_line(0, False).startswith("~30.0 t/s")
    assert meter.last_rate is None and meter.first_delta_s == 1
    meter.observe("reasoning", "y" * 40, 2.0)
    assert meter.rate_line(0, False).startswith("~20.0 t/s")
    meter.finish({"completion_tokens": 100}, 4.0)
    assert meter.last_rate == 25 and meter.last_tokens == 100
    assert meter.rate_line(100, False).startswith("25.0 t/s")
    assert meter.measured_turns == 1 and not meter.measuring
    meter.begin(("demo", "other"), 70)
    assert meter.last_rate is None and not meter.samples
    meter.observe("content", "x" * 80, 1.0)
    meter.finish({}, 2.0)
    assert meter.last_tokens is None and meter.measured_turns == 1
    assert meter.rate_line(100, True).startswith("~10.0 t/s")
    meter.clear_sample()
    assert "~" not in meter.rate_line(100, True) and not meter.samples


def test_chunk_partition_does_not_change_estimate_and_no_text_is_retained():
    for parts in (["界" * 100], ["界"] * 100):
        meter = ThroughputMeter()
        meter.begin(("demo", "one"), 60)
        for part in parts:
            meter.observe("content", part, 0.5)
        meter.observe("content", "z" * 100, 1000.0)
        assert meter.output_bytes == 400 and len(meter.samples) <= 16
        assert "界" not in repr(vars(meter))


def test_cache_and_request_estimate_are_scoped_and_independent_of_session(tmp_path, monkeypatch):
    from isycode.tui import TUIApp, plain_text
    from test_daily_tui import configure

    configure(tmp_path, monkeypatch)
    calls = []
    provider = SimpleNamespace(name="openai", model="gpt-6-luna")
    tools = [{"type": "function", "function": {"name": "read", "description": "x" * 1200}}]

    async def complete(provider, messages, **options):
        calls.append(True)
        options["on_chunk"]("content", "abc" * 40)
        if len(calls) == 1:
            return {"text": "abc", "usage": {"input_tokens": 50, "cache_read_input_tokens": 1500,
                                             "cache_creation_input_tokens": 30, "output_tokens": 90}}
        return {"text": "abc", "usage": None}

    monkeypatch.setattr("isycode.tui.provider_complete", complete)

    async def run():
        app = TUIApp()
        async with app.run_test(size=(160, 40)):
            await app.wait_for_ready()
            monkeypatch.setattr(app, "_context_window", lambda: (2000, "live-catalog"))
            for prompt in ("first", "other"):
                await app._complete_accounted_chat(provider, [{"role": "user", "content": prompt}],
                                                  tools=tools, on_chunk=lambda *_: None)
                panel = plain_text(app.query_one("#usage-status"))
                if prompt == "first":
                    assert app._last_context_input_tokens == 1580
                    assert "79%" in panel and "1,580" in app._usage_status_text()
                    assert app._usage.input_tokens == 1580
                else:
                    assert app._last_context_input_tokens is None
                    assert "~" in panel and "79%" not in panel
                    assert app._throughput.estimated_input > 300
                    assert app._usage.input_tokens == 1580 and app._usage.unknown_requests == 1
    asyncio.run(run())


def test_meter_resizes_and_never_carries_a_rate_to_another_model(tmp_path, monkeypatch):
    from isycode.tui import TUIApp, plain_text
    from test_daily_tui import configure

    configure(tmp_path, monkeypatch)

    async def run():
        app = TUIApp()
        async with app.run_test(size=(190, 46)) as pilot:
            await app.wait_for_ready()
            monkeypatch.setattr(app, "_context_window", lambda: (262144, "live-catalog"))
            meter = app._throughput
            meter.begin(app._effective_lane_model(), 44000)
            for i in range(16):
                meter.observe("reasoning", "x" * (4 + i * 8), i / 2 + 0.25)
            app._refresh_usage()
            widget = app.query_one("#usage-status")
            assert "~" in plain_text(widget) and "t/s" in plain_text(widget)
            usage = {"prompt_tokens": 44564, "completion_tokens": 350}
            meter.finish(usage, 10)
            app._usage.record(usage)
            app._refresh_usage()
            for size in [(190, 46), (80, 24), (120, 40), (190, 46)]:
                await pilot.resize_terminal(*size)
                await pilot.pause()
                lines = plain_text(widget).splitlines()
                assert len(lines) <= widget.content_size.height
                if size[0] >= 112 and not app._ascii_only and not app._reduced_motion:
                    assert len(lines) == widget.content_size.height == 5
                    assert widget.region.bottom == app.query_one("#activity-status").region.bottom
                    assert "10s" in lines[-1]
                assert all(len(line) <= widget.content_size.width for line in lines), (size, widget.content_size, lines)
                assert "35.0 t/s" in plain_text(widget) and "17%" in plain_text(widget)
            app._reduced_motion = True
            app._refresh_usage()
            assert not any(0x2800 <= ord(c) <= 0x28ff for c in plain_text(widget))
            monkeypatch.setattr(app, "_effective_lane_model", lambda: ("other", "model"))
            app._refresh_usage()
            assert "35.0" not in plain_text(widget) and "17%" not in plain_text(widget)
    asyncio.run(run())


def test_meter_ascii_and_unicode_fit_narrow_columns():
    from rich.cells import cell_len

    from isycode.context_meter import usage_panel, usage_row

    for width in range(12, 46):
        for ascii_only in (True, False):
            for render in (usage_panel, usage_row):
                text = render([], width, "~34.2 t/s · 1.33M +? tok", provider_limit_tokens=262144,
                              limit_source="snapshot", estimate=44400, samples=[3, 1, 2, 0] * 4,
                              ascii_only=ascii_only).plain
                assert not ascii_only or text.isascii()
                assert all(cell_len(row) <= width for row in text.splitlines())
                assert "~34.2 t/s" in text


def test_live_rate_accounts_for_gaps_and_stops_after_finish():
    meter = ThroughputMeter()
    meter.begin(("demo", "one"), 8)
    meter.started_at = 10
    meter.observe("content", "x" * 400, 1)
    assert meter.tick(14)
    assert meter.display_rate() == "~25.0 t/s" and meter.samples[-1] == 0
    meter.finish({"completion_tokens": 100}, 5)
    assert not meter.tick(20) and meter.display_rate() == "20.0 t/s"


def test_claude_partial_usage_never_fabricates_a_zero(tmp_path, monkeypatch):
    from isycode.claude_connector import ClaudeConnector
    from test_claude_undeclared_tool import _Process

    connector = ClaudeConnector(sys.executable, tmp_path / "home")

    async def fake_spawn(argv, stdin=False):
        return _Process([{"type": "result", "subtype": "success", "result": "ok",
                          "usage": {"input_tokens": 10, "cache_read_input_tokens": 15}}])

    monkeypatch.setattr(connector, "_spawn", fake_spawn)
    response = asyncio.run(connector.complete("auto", [{"role": "user", "content": "hi"}], tools=[]))
    assert response["usage"] == {"prompt_tokens": 25}

def test_volume_chart_uses_time_buckets_and_keeps_rate_independent():
    from rich.cells import cell_len
    from isycode.context_meter import usage_panel

    def render(samples, **kw):
        return usage_panel([], 28, "~34.2 t/s · 1.33M +? tok", provider_limit_tokens=1000,
                           reported_tokens=170, samples=samples, height=5, elapsed_s=65, **kw).plain.splitlines()

    burst = [0, 40, 0, 20] * 4
    lines = render(burst)
    assert len(lines) == 5 and all(cell_len(row) == 28 for row in lines)
    assert "17%" in lines[1] and "~34.2 t/s" in lines[-1] and "1m 05s" in lines[-1]
    assert lines == render([n * 10 for n in burst])
    assert lines[2:4] != render(list(reversed(burst)))[2:4]
    assert lines[-1] == render([0] * 16)[-1]
    assert not any(0x2800 <= ord(c) <= 0x28ff for c in "".join(render([0] * 16)))
    assert render([80])[2][:-1].strip(" ·") == ""
    assert len(render([])) == 3
    assert "".join(render(burst, ascii_only=True)).isascii()
