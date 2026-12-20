"""Values that used to stay in English on Spanish screens."""
from __future__ import annotations

import time

from isycode.localization import configure_locale
from isycode.model_card import Fact, display_value
from isycode.tui_screens_sessions import _short_date


def teardown_function(_):
    configure_locale("en")


def test_model_card_fixed_values_follow_the_language():
    configure_locale("es")
    assert display_value(Fact("Tools (model)", "Yes", "snapshot")) == "Sí"
    assert display_value(Fact("Cached input", "Not reported", "unknown")) == "No informado"
    assert display_value(Fact("Tools (route)", "Sent by ISyCode", "isycode")) == "Las envía ISyCode"
    assert display_value(Fact("Reasoning", "None · Low · High", "isycode")) == "Ninguno · Bajo · Alto"
    # Published names and prices are never translated.
    assert display_value(Fact("Model", "GPT 6 Luna", "isycode")) == "GPT 6 Luna"
    assert display_value(Fact("Input", "$0.10 / 1M tokens", "snapshot")) == "$0.10 / 1M tokens"


def test_session_dates_use_the_ui_language():
    stamp = time.mktime((2026, 1, 5, 9, 30, 0, 0, 0, -1))
    configure_locale("en")
    assert _short_date(stamp) == "Jan 05 09:30"
    configure_locale("es")
    assert _short_date(stamp) == "05 ene 09:30"
