"""/compact manual con isycompact: cápsula, checkpoint, recibo, fail-closed."""
from __future__ import annotations

import json
import os
import stat
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core import compact_receipts, isycompact
from core.conversations import ConversationService, ConversationStore


@pytest.fixture
def fake_engine(tmp_path, monkeypatch):
    if sys.platform == "win32":
        pytest.skip("the fake engine is a script with a shebang")
    fake = tmp_path / "isycompact-fake"
    fake.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        "messages = json.load(sys.stdin)\n"
        "if sys.argv[1] == 'texto':\n"
        "    print('# Conversación completa (isycompact/1)')\n"
        "    for i, m in enumerate(messages):\n"
        "        print(f'## {i + 1} {m.get(\"role\")}')\n"
        "        print(m.get('content', ''))\n"
        "else:\n"
        "    checkpoint = {'role': 'user', 'content': '<conversation-checkpoint>\\n<summary>\\n## Objective\\n- arreglar pago.py (L1)\\n</summary>\\n</conversation-checkpoint>'}\n"
        "    print(json.dumps([checkpoint, messages[-1]]))\n"
        "    print('corte=3 antes=90000 despues=900', file=sys.stderr)\n",
        encoding="utf-8")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("ISYCODE_ISYCOMPACT_BIN", str(fake))
    monkeypatch.delenv("ISYCODE_ISYCOMPACT", raising=False)
    return fake


def _seeded(tmp_path):
    store = ConversationStore(tmp_path)
    messages = []
    for n in range(8):
        messages.append({"role": "user", "content": f"pedido {n} arreglar pago.py " + "contexto " * 120})
        messages.append({"role": "assistant", "content": f"respuesta {n} " + "detalle " * 120})
    session = store.create_seeded(messages, title="pago")
    return store, session, messages


def test_manual_compact_capsule_checkpoint_receipt_and_original_intact(tmp_path, fake_engine):
    store, session, messages = _seeded(tmp_path)
    before_transcript = store.transcript(session)
    result = ConversationService(store).compact_now(session, focus="no perder el foco-secreto de pago")
    assert result["tokens_after_est"] < result["tokens_before_est"]
    assert "arreglar pago.py" in result["capsule"]
    assert "foco-secreto" in result["capsule"]
    # Original history is never deleted or rewritten.
    assert store.transcript(session) == before_transcript
    # Checkpoint: full numbered text on disk, citable.
    kept = open(result["checkpoint_path"], encoding="utf-8").read()
    assert kept.startswith("# Conversación completa (isycompact/")
    assert "## 1 user" in kept and "pedido 0" in kept and "respuesta 7" in kept
    # Next turn sends capsule + recent, not the whole original again.
    wire = store.wire_history(session, "")
    assert "conversation-checkpoint" in wire[0]["content"]
    assert "foco-secreto" in wire[0]["content"]
    assert wire[-1]["content"] == messages[-1]["content"]
    assert "pedido 0" not in json.dumps(wire)
    # A message after the compaction is appended once, after the capsule.
    store.queue_message(session, "sigue con pago")
    wire = store.wire_history(session, "")
    assert wire[-1] == {"role": "user", "content": "sigue con pago"}
    assert json.dumps(wire).count("pedido 0") == 0
    # Receipt: hash-chain, no focus/capsule in clear.
    raw = compact_receipts.receipts_path(tmp_path).read_text(encoding="utf-8")
    assert "foco-secreto" not in raw and result["receipt_hash"] in raw
    assert compact_receipts.verify_chain(compact_receipts.receipts_path(tmp_path)) == (True, 1, "")
    # Capsule event replays after a restart.
    events = [e["payload"] for e in store.events(session) if e["kind"] == "compaction"]
    assert len(events) == 1 and events[0]["through_seq"] == len(messages)


@pytest.mark.parametrize("off", ["switch", "missing"])
def test_fail_closed_disabled_or_missing_binary(tmp_path, fake_engine, monkeypatch, off):
    store, session, _ = _seeded(tmp_path)
    before = store.wire_history(session, "")
    if off == "switch":
        monkeypatch.setenv("ISYCODE_ISYCOMPACT", "0")
        needle = "ISYCODE_ISYCOMPACT=0"
    else:
        monkeypatch.setenv("ISYCODE_ISYCOMPACT_BIN", str(tmp_path / "no-existe"))
        monkeypatch.setenv("PATH", str(tmp_path / "sin-path"))
        needle = "no se encontró el binario"
    with pytest.raises(ValueError, match="Historial intacto") as caught:
        ConversationService(store).compact_now(session, focus="algo")
    assert needle in str(caught.value)
    assert store.wire_history(session, "") == before
    assert [e for e in store.events(session) if e["kind"] == "compaction"] == []
    raw = compact_receipts.receipts_path(tmp_path).read_text(encoding="utf-8")
    assert '"result": "refused"' in raw


def test_nothing_to_compact_and_running_turn_refused(tmp_path, fake_engine):
    store = ConversationStore(tmp_path)
    session = store.create_seeded([{"role": "user", "content": "hola"},
                                   {"role": "assistant", "content": "qué tal"}])
    with pytest.raises(ValueError, match="Nada que compactar"):
        ConversationService(store).compact_now(session)
    store2, session2, _ = _seeded(tmp_path / "otro")
    turn = store2.begin(session2, "sigue", "p", "m", "")
    with pytest.raises(ValueError, match="turno corriendo"):
        ConversationService(store2).compact_now(session2)
    store2.finish(turn, "completed", [])


def test_auto_compact_same_mechanism_leaves_receipt(tmp_path, fake_engine, monkeypatch):
    monkeypatch.setenv("ISYCODE_ISYCOMPACT_LIMITE_CHARS", "200")
    store, session, messages = _seeded(tmp_path)
    service = ConversationService(store)
    compacted = service._compacted_history(session, messages)
    assert "conversation-checkpoint" in compacted[0]["content"]
    raw = compact_receipts.receipts_path(tmp_path).read_text(encoding="utf-8")
    assert '"trigger": "auto-turno"' in raw
    assert compact_receipts.verify_chain(compact_receipts.receipts_path(tmp_path))[0]


@pytest.mark.skipif(isycompact.binary_path() is None, reason="isycompact is not built here")
def test_real_engine_manual_compact(tmp_path, monkeypatch):
    monkeypatch.delenv("ISYCODE_ISYCOMPACT_BIN", raising=False)
    monkeypatch.delenv("ISYCODE_ISYCOMPACT", raising=False)
    store, session, _ = _seeded(tmp_path)
    result = ConversationService(store).compact_now(session, focus="pago.py")
    assert result["tokens_after_est"] < result["tokens_before_est"]
    assert "pago.py" in result["capsule"]
    kept = open(result["checkpoint_path"], encoding="utf-8").read()
    assert "pedido 0" in kept


def test_gui_command_shows_capsule_and_replays_it(tmp_path, fake_engine):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication, QLabel
    from ui.app import AppController
    from ui.main_window import MainWindow
    app = QApplication.instance() or QApplication([])
    store, session, _ = _seeded(tmp_path)
    win = MainWindow(AppController(tmp_path))
    try:
        win._session_id = session
        registry = win._refresh_command_registry()
        spec = registry.get("/compact")
        assert spec is not None and spec.args_hint == "[foco]"
        win._command_compact("cuidar pago.py")
        app.processEvents()
        bodies = [label.text() for label in win.chat.findChildren(QLabel)
                  if label.objectName() == "compactCapsuleBody"]
        assert bodies and "tokens estimados" in bodies[-1]
        assert "Recibo hash-chain" in bodies[-1] and "cuidar pago.py" in bodies[-1]
        # Restart: a fresh window replays the capsule from the store.
        win2 = MainWindow(AppController(tmp_path))
        try:
            win2._resume_session(session, reveal=False)
            app.processEvents()
            bodies2 = [label.text() for label in win2.chat.findChildren(QLabel)
                       if label.objectName() == "compactCapsuleBody"]
            assert bodies2 and "tokens estimados" in bodies2[-1]
        finally:
            win2.close()
    finally:
        win.close()
