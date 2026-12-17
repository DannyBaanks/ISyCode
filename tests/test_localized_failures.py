"""Failure, recovery and tool-state text follows the chosen language."""
import pytest

from isycode.localization import configure_locale
from isycode.providers import ProviderError
from isycode.tui import TUIApp
from isycode.tui_theme import GREEN, RED, _semantic_box_title


@pytest.fixture
def spanish():
    configure_locale("es")
    yield
    configure_locale("en")


def _span_text(title, word):
    plain = title.plain
    return next(span for span in title.spans if plain[span.start:span.end] == word)


def test_tool_states_are_translated_but_keep_their_color(spanish):
    done = _semantic_box_title("workspace_run · Exit 0 · 1s")
    failed = _semantic_box_title("git_diff · app.py · Failed · <1s")

    assert done.plain == "workspace_run · Salida 0 · 1s"
    assert str(_span_text(done, "Salida 0").style) == GREEN
    assert failed.plain == "git_diff · app.py · Falló · <1s"
    assert str(_span_text(failed, "Falló").style) == RED


def test_provider_failure_is_translated(spanish):
    text = TUIApp._provider_failure(ProviderError("fixture", status=401), "Chat")

    assert text == ("Chat falló · APIKEY: Las credenciales del proveedor faltan, "
                    "no son válidas o fueron rechazadas · HTTP 401.")


def test_english_source_text_is_unchanged():
    configure_locale("en")

    assert _semantic_box_title("workspace_run · Exit 0 · 1s").plain == "workspace_run · Exit 0 · 1s"
    assert TUIApp._provider_failure(ProviderError("fixture", status=401), "Chat") == (
        "Chat failed · APIKEY: Provider credentials are missing, invalid or rejected · HTTP 401.")


def test_codex_usage_limit_only_displays_fresh_exhausted_window(spanish, monkeypatch):
    import datetime as dt
    from isycode.codex_connector import CodexTurnError

    now = dt.datetime.now(dt.timezone.utc)
    reset = now + dt.timedelta(hours=2)
    bucket = {"family": "primary", "reset_time": reset.isoformat(), "remaining_pct": 0}
    snapshot = {"updated_at": now.isoformat(), "buckets": [bucket]}
    monkeypatch.setattr("isycode.provider_quotas.get_provider_quota", lambda _: snapshot)
    error = CodexTurnError({"codexErrorInfo": "usageLimitExceeded", "message": "SECRET"})
    text = TUIApp._provider_failure(error, "Chat")
    assert "Agotaste la cuota de Codex" in text and "SECRET" not in text
    assert reset.astimezone().strftime("%Y-%m-%d %H:%M:%S") in text and "/retry" in text
    bucket["remaining_pct"] = 70
    assert "hora local" not in TUIApp._provider_failure(error, "Chat")
    bucket["remaining_pct"] = 0
    snapshot["updated_at"] = (now - dt.timedelta(hours=1)).isoformat()
    assert "hora local" not in TUIApp._provider_failure(error, "Chat")
    snapshot["updated_at"] = now.isoformat()
    bucket["reset_time"] = "SECRET"
    assert "SECRET" not in TUIApp._provider_failure(error, "Chat")
