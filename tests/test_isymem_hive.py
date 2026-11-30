"""Tests for the isymem hive presence (src/isycode/isymem_hive.py).

Run: python3 -m pytest tests/test_isymem_hive.py -q
No network: a fake `isymem` stands in for the real CLI and records its argv.
"""

from __future__ import annotations

import json
import os
import sys
import textwrap
import time
from pathlib import Path

import pytest

from isycode.isymem_hive import Presence, notice_text, parse_event

FAKE = textwrap.dedent(
    '''#!/usr/bin/env python3
import json, os, sys, time

log = os.environ["FAKE_HIVE_LOG"]
with open(log, "a", encoding="utf-8") as fh:
    fh.write(" ".join(sys.argv[1:]) + "\\n")

if sys.argv[1:3] == ["hive", "join"]:
    print(json.dumps({"nick": "x", "created": True}))
    raise SystemExit(0)
if sys.argv[1:3] == ["hive", "leave"]:
    raise SystemExit(0)
if sys.argv[1:3] == ["hive", "listen"]:
    for i in range(int(os.environ.get("FAKE_MAIL", "3"))):
        print(json.dumps({"event": "mail", "id": f"m{i}", "from": "alfa", "type": "request", "subject": "s"}))
        sys.stdout.flush()
    print(json.dumps({"event": "listening"}))
    sys.stdout.flush()
    time.sleep(30)
raise SystemExit(1)
'''
)


@pytest.fixture()
def fake_isymem(tmp_path: Path) -> tuple[list[str], Path]:
    """A fake `isymem` run through the current interpreter: no shebang, no chmod.

    POSIX would let a bare script work, Windows would not, and the CI runs both.
    """
    script = tmp_path / "isymem_fake.py"
    script.write_text(FAKE, encoding="utf-8")
    return [sys.executable, str(script)], tmp_path / "hive.log"


def test_parse_event_ignores_non_json() -> None:
    assert parse_event("noise") is None
    assert parse_event("[]") is None
    assert parse_event('{"event": "mail"}') == {"event": "mail"}


def test_notice_text_plural() -> None:
    assert "1 mensaje" in notice_text(1)
    assert "2 mensajes" in notice_text(2)


def test_start_joins_and_stop_leaves(fake_isymem, tmp_path) -> None:
    command, log = fake_isymem
    env = dict(os.environ, FAKE_HIVE_LOG=str(log))
    seen: list[int] = []
    presence = Presence(
        project="demo", nick="isycode-test", isymem=command, cwd=str(tmp_path),
        env=env, on_notice=seen.append, quiet=1.0,
    )
    try:
        assert presence.start() is True
        assert presence.joined is True
        deadline = time.time() + 10
        while presence.messages < 3 and time.time() < deadline:
            time.sleep(0.05)
        assert presence.messages == 3
        deadline = time.time() + 10
        while not seen and time.time() < deadline:
            time.sleep(0.05)
        assert seen == [3], seen           # one notice for the burst, never one per message
    finally:
        presence.stop()

    calls = log.read_text(encoding="utf-8")
    assert "--harness isycode" in calls
    assert "join --nick isycode-test --project demo" in calls
    assert "leave --set idle" in calls
    assert presence.joined is False


def test_no_isymem_is_a_noop(tmp_path) -> None:
    presence = Presence(isymem=None, cwd=str(tmp_path), env={"PATH": ""})
    assert presence.start() is False
    assert presence.joined is False
    presence.stop()  # never raises


def test_autojoin_disabled(tmp_path, fake_isymem) -> None:
    command, log = fake_isymem
    presence = Presence(isymem=command, cwd=str(tmp_path), env={"ISYMEM_HIVE_AUTOJOIN": "0", "FAKE_HIVE_LOG": str(log)})
    assert presence.start() is False
    assert presence.reason == "disabled"
    assert not log.exists()


def test_notice_callback_failure_does_not_kill_listener(fake_isymem, tmp_path) -> None:
    command, log = fake_isymem
    env = dict(os.environ, FAKE_HIVE_LOG=str(log), FAKE_MAIL="2")

    def boom(_count: int) -> None:
        raise RuntimeError("tui is gone")

    presence = Presence(isymem=command, cwd=str(tmp_path), env=env, on_notice=boom, quiet=0.1)
    try:
        assert presence.start() is True
        deadline = time.time() + 5
        while presence.messages < 2 and time.time() < deadline:
            time.sleep(0.05)
        assert presence.messages == 2      # counted even though the callback raised
    finally:
        presence.stop()
