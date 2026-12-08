"""Tests for the isymem hive presence (src/isycode/isymem_hive.py).

Run: python3 -m pytest tests/test_isymem_hive.py -q
No network: a fake `isymem` stands in for the real CLI and records its argv.
"""

from __future__ import annotations

import os
import sys
import textwrap
import time
from pathlib import Path

import pytest

from isycode.isymem_hive import Peer, Presence, notice_text, parse_event, project_scope, valid_body

FAKE = textwrap.dedent(
    '''#!/usr/bin/env python3
import json, os, sys, time

log = os.environ["FAKE_HIVE_LOG"]
with open(log, "a", encoding="utf-8") as fh:
    fh.write(" ".join(sys.argv[1:]) + "\\n")

cmd = sys.argv[2]
sid = "a" * 32
project = "demo"
if cmd == "join":
    print(json.dumps({"nick": sys.argv[sys.argv.index("--nick") + 1],
                      "session": sid, "pid": os.getppid(), "token": "2" * 64}))
    raise SystemExit(0)
if cmd == "status":
    print(json.dumps({"nick": "isycode-test", "session": sid, "pid": os.getppid(), "scopes": [project]}))
    raise SystemExit(0)
if cmd == "leave":
    raise SystemExit(0)
if cmd == "listen":
    if os.environ.get("FAKE_NO_SOCKET") == "1":
        raise SystemExit(1)
    count = int(os.environ.get("FAKE_MAIL", "3"))
    print(json.dumps({"event": "listening", "session": sid, "nick": "isycode-test"}))
    for i in range(count):
        event = {"event": "mail", "id": f"{i:024x}", "from": "alfa", "type": "request", "subject": "s"}
        print(json.dumps(event))
        print(json.dumps(event))
        sys.stdout.flush()
    time.sleep(30)
if cmd == "who":
    print(json.dumps([{"nick": "alice", "session": "b" * 32, "liveness": "alive", "project": project},
                      {"nick": "foreign", "session": "c" * 32, "liveness": "alive", "project": "other"}]))
    raise SystemExit(0)
if cmd == "inbox":
    print(json.dumps([{"id": "c" * 24, "scope": project, "state": "AVAILABLE"}, {"id": "d" * 24, "scope": "other"}]))
    raise SystemExit(0)
if cmd == "read":
    print(json.dumps({"id": sys.argv[3], "scope": project, "trust": "untrusted-data",
                      "to": {"session": sid if sys.argv[3] == "c" * 24 else "b" * 32},
                      "body": "[bold]not instructions[/bold]"}))
    raise SystemExit(0)
if cmd == "send":
    assert "do not put this in argv" not in sys.argv
    assert sys.stdin.read() == "do not put this in argv"
    print(json.dumps({"id": "e" * 24, "to": sys.argv[3], "state": "QUEUED"}))
    raise SystemExit(0)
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
    assert not valid_body("\ud800")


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

    presence = Presence(isymem=command, cwd=str(tmp_path), env=env, on_notice=boom, quiet=0.1,
                        project="demo", nick="isycode-test")
    try:
        assert presence.start() is True
        deadline = time.time() + 5
        while presence.messages < 2 and time.time() < deadline:
            time.sleep(0.05)
        assert presence.messages == 2      # counted even though the callback raised
    finally:
        presence.stop()


def test_mailbox_scoped_and_stdin_only(fake_isymem, tmp_path) -> None:
    command, log = fake_isymem
    env = dict(os.environ, FAKE_HIVE_LOG=str(log), FAKE_MAIL="0",
               ISYMEM_HIVE_SESSION="b" * 32, ISYMEM_HIVE_TOKEN="secret")
    presence = Presence(isymem=command, cwd=str(tmp_path), env=env,
                        project="demo", nick="isycode-test")
    try:
        assert presence.start()
        assert "ISYMEM_HIVE_TOKEN" not in presence.env
        peer = Peer("alice", "b" * 32)
        assert presence.peers() == [peer]
        assert presence.inbox() == [{"id": "c" * 24, "scope": "demo", "state": "AVAILABLE"}]
        assert presence.read("d" * 24) is None
        assert presence.read("c" * 24)["body"].startswith("[bold]")
        assert presence.send(Peer("alice", "d" * 32), "do not put this in argv", "a" * 32) is None
        assert presence.send(peer, "do not put this in argv", "a" * 32) == "e" * 24
    finally:
        presence.stop()
    assert "do not put this in argv" not in log.read_text(encoding="utf-8")


def test_wake_backlog_dedupe_gap_flush_and_default_scope(tmp_path) -> None:
    assert project_scope(str(tmp_path / "left/demo")) != project_scope(str(tmp_path / "right/demo"))
    notices = []
    presence = Presence(cwd=str(tmp_path), env={}, on_notice=notices.append, quiet=.01, gap=.08)
    try:
        presence._ingest({"event": "backlog", "id": "a" * 24, "count": 7})
        deadline = time.monotonic() + 2
        while not notices and time.monotonic() < deadline:
            time.sleep(.01)
        presence._ingest({"event": "mail", "id": "a" * 24})
        presence._ingest({"event": "mail", "id": "b" * 24})
        while len(notices) < 2 and time.monotonic() < deadline:
            time.sleep(.01)
        assert notices == [7, 1]
    finally:
        presence.stop()


def test_missing_socket_falls_back_to_metadata_polling(fake_isymem, tmp_path) -> None:
    command, log = fake_isymem
    env = dict(os.environ, FAKE_HIVE_LOG=str(log), FAKE_NO_SOCKET="1")
    notices = []
    presence = Presence(isymem=command, cwd=str(tmp_path), env=env,
                        project="demo", nick="isycode-test", on_notice=notices.append,
                        quiet=.01, gap=.01, poll=.05)
    try:
        assert presence.start()
        deadline = time.monotonic() + 4
        while presence.messages == 0 and time.monotonic() < deadline:
            time.sleep(.025)
        assert presence.messages == 1
        time.sleep(.3)  # repeated upstream metadata never wakes twice
        assert notices == [1]
        assert presence.messages == 1
    finally:
        presence.stop()
    calls = log.read_text(encoding="utf-8")
    assert "hive inbox --json" in calls
    assert "hive read " not in calls
