import asyncio
import json

from core.conversations import ConversationStore, ConversationService
from core.agent.chat import IsycoAgentApp
from core.ide_state import migrate_provider_metadata, migrate_project_metadata


def test_tui_history_reopens_and_clear_starts_another_conversation(tmp_path):
    store = ConversationStore(tmp_path)
    session = store.create()
    turn = store.begin(session, "saved request", "fixture", "model", "openai")
    store.append_response(session, turn, "saved reply")
    store.finish(turn, "completed")
    async def run():
        app = IsycoAgentApp(working_dir=str(tmp_path))
        async with app.run_test() as pilot:
            assert app.conversation_id == session
            assert len(app.chat_log.lines) > 1
            await app.handle_command("/clear")
            assert app.conversation_id is None
            await app.handle_command("/resume " + session)
            assert app.conversation_id == session
            app.running = True
            await app.handle_command("/clear")
            assert app.conversation_id == session
            app.running = False
            await app.handle_command("/sessions")
            await pilot.pause()
            assert app.screen.__class__.__name__ == "ConversationsModal"
            await pilot.press("escape")
            await pilot.pause()
            assert app.screen.__class__.__name__ != "ConversationsModal"
    asyncio.run(run())


def test_provider_migration_is_additive_idempotent_and_preserves_source(tmp_path):
    import yaml
    source = tmp_path / "legacy.yaml"
    source.write_text(yaml.safe_dump({"providers": {"local": {"provider": "ollama", "model": "fixture", "api_key": "must-not-copy"}}}))
    original = source.read_bytes()
    target = tmp_path / "new/config.yaml"
    first = migrate_provider_metadata(source, target)
    assert first["imported"] == ["local"]
    assert "must-not-copy" not in target.read_text()
    assert migrate_provider_metadata(source, target)["imported"] == []
    saved = yaml.safe_load(target.read_text())
    saved["providers"]["local"]["model"] = "other"
    target.write_text(yaml.safe_dump(saved))
    before = target.read_bytes()
    assert migrate_provider_metadata(source, target)["conflicts"] == ["local"]
    assert target.read_bytes() == before and source.read_bytes() == original


def test_project_migration_retains_old_files_and_conflicts(tmp_path):
    legacy = tmp_path / ".isyvm"
    legacy.mkdir()
    (legacy / "mode.json").write_text(json.dumps({"mode": "coder"}))
    original = (legacy / "mode.json").read_bytes()
    result = migrate_project_metadata(tmp_path)
    assert result["imported"]
    target = tmp_path / ".isycode-ide/mode.json"
    assert target.read_bytes() == original
    assert migrate_project_metadata(tmp_path)["imported"] == []
    target.write_text(json.dumps({"mode": "plan"}))
    assert migrate_project_metadata(tmp_path)["conflicts"]
    assert (legacy / "mode.json").read_bytes() == original


def test_missing_process_identity_cannot_interrupt_live_turn(tmp_path, monkeypatch):
    import pytest
    monkeypatch.setattr(ConversationStore, "_process_start", staticmethod(lambda pid: ""))
    store = ConversationStore(tmp_path)
    other = ConversationStore(tmp_path)
    session = store.create()
    first = store.begin(session, "A", "fixture", "model", "openai")
    assert other.turn_status(session) == "running"
    with pytest.raises(ValueError, match="turno activo"):
        other.begin(session, "B", "fixture", "model", "openai")
    store.append_response(session, first, "ok")
    store.finish(first, "completed")
    assert other.turn_status(session) == "completed"


def test_interrupted_process_releases_session_without_procfs(tmp_path, monkeypatch):
    import subprocess
    import sys
    store = ConversationStore(tmp_path)
    session = store.create()
    child = """
from core.conversations import ConversationStore
import sys
store = ConversationStore(sys.argv[1])
store._process_start = lambda pid: ""
store.begin(sys.argv[2], "abandoned", "fixture", "model", "openai")
"""
    subprocess.run([sys.executable, "-c", child, str(tmp_path), session], check=True, timeout=30)
    assert store.turn_status(session) == "interrupted"
    second = store.begin(session, "B", "fixture", "model", "openai")
    store.finish(second, "completed")
    assert store.turn_status(session) == "completed"


def test_run_agent_records_user_attachments_without_stalling_turn(tmp_path):
    from types import SimpleNamespace

    store = ConversationStore(tmp_path)
    session = store.create()
    service = ConversationService(store)

    class FakeAgent:
        def __init__(self):
            self.session_id = session
            self.ctx = SimpleNamespace(
                provider_config=SimpleNamespace(name="nvidia", model="m1", provider_type="openai"),
                provider_name="nvidia",
                model="m1",
                history=[],
            )
            self.tool_execution = SimpleNamespace(on_event=None)
            self.on_reasoning = None
            self.messages = []

        async def run(self, prompt: str):
            yield f"ok:{prompt}"

    async def exercise():
        chunks = []
        async for part in service.run_agent(FakeAgent(), "que ves", attachments=[str(tmp_path / "captura.png")]):
            chunks.append(part)
        assert "".join(chunks) == "ok:que ves"
        # A second turn in the same session must not fail with active-turn lock.
        chunks2 = []
        async for part in service.run_agent(FakeAgent(), "otra", attachments=[str(tmp_path / "captura2.png")]):
            chunks2.append(part)
        assert "".join(chunks2) == "ok:otra"

    asyncio.run(exercise())
    events = store.events(session)
    att_events = [e["payload"] for e in events if e["kind"] == "user_attachments"]
    assert len(att_events) == 2
    assert att_events[0]["paths"] == [str(tmp_path / "captura.png")]
    assert store.turn_status(session) == "completed"


def test_long_history_is_compacted_without_ai_and_full_text_kept(tmp_path, monkeypatch):
    import os
    import stat
    import sys

    fake = tmp_path / "isycompact-fake"
    fake.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        "mode = sys.argv[1]\n"
        "messages = json.load(sys.stdin)\n"
        "if mode == 'texto':\n"
        "    print('# Conversación completa (isycompact/1)')\n"
        "    print()\n"
        "    for i, m in enumerate(messages):\n"
        "        print(f'## {i + 1} usuario')\n"
        "        print(m.get('content', ''))\n"
        "        print()\n"
        "else:\n"
        "    checkpoint = {'role': 'user', 'content': '<conversation-checkpoint>\\n<summary>\\n## Objective\\n- seguir\\n</summary>\\n</conversation-checkpoint>'}\n"
        "    print(json.dumps([checkpoint, messages[-1]]))\n"
        "    print('corte=3 antes=9000 despues=300', file=sys.stderr)\n",
        encoding="utf-8")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("ISYCODE_ISYCOMPACT_BIN", str(fake))
    monkeypatch.setenv("ISYCODE_ISYCOMPACT_LIMITE_CHARS", "200")

    store = ConversationStore(tmp_path)
    session = store.create()
    service = ConversationService(store)
    history = [{"role": "user", "content": "pedido viejo " + "x" * 500},
               {"role": "assistant", "content": "respuesta vieja " + "y" * 500},
               {"role": "user", "content": "pedido reciente"}]
    compacted = service._compacted_history(session, history)
    assert compacted[-1] == history[-1]
    assert "conversation-checkpoint" in compacted[0]["content"]
    texto = store.path.parent / "isycompact" / f"{session}.txt"
    assert "pedido viejo" in texto.read_text(encoding="utf-8")

    # Disabled: the original history goes out untouched.
    monkeypatch.setenv("ISYCODE_ISYCOMPACT", "0")
    assert service._compacted_history(session, history) == history
    assert os.environ["ISYCODE_ISYCOMPACT"] == "0"
