"""Regresiones de la auditoría de ISyCode IDE del 25 de diciembre."""
import asyncio
from types import SimpleNamespace
import pytest
from core.agent.providers.anthropic import AnthropicProvider
from core.conversations import ConversationService, ConversationStore
from tests.test_turnos_paralelos import make_window, FakeWorker
from PySide6.QtWidgets import QMessageBox
import ui.main_window as mw


@pytest.fixture
def folders(tmp_path, qapp, monkeypatch):
    a, b = tmp_path / "A", tmp_path / "B"
    a.mkdir()
    b.mkdir()
    (a / "a.txt").write_text("original")
    (a / "b.txt").write_text("segundo")
    window = make_window(qapp, monkeypatch, a)
    monkeypatch.setattr(QMessageBox, "question", lambda *args, **kwargs: QMessageBox.StandardButton.No)
    yield window, a, b
    window.editor_panel.reset_workspace(force=True)
    window.close()


def draft(window, a):
    editor = window.editor_panel
    window._open_file(str(a / "a.txt"))
    assert editor.current_text() == "original"
    editor.editor.setPlainText("borrador")
    assert editor.dirty()
    return editor


def test_open_twice(folders):
    window, a, b = folders
    editor = draft(window, a)
    window._open_file(str(a / "a.txt"))
    assert editor.current_text() == "borrador"


def test_close_without_discard(folders, qapp):
    window, a, b = folders
    window.show()
    qapp.processEvents()
    draft(window, a)
    assert not window.close(), "Se aceptó cerrar sin aceptar el descarte"


def test_refuse_switch_inactive_dirty_tab(folders):
    window, a, b = folders
    editor = draft(window, a)
    window._open_file(str(a / "b.txt"))
    assert editor.current_text() == "segundo"
    window._switch_workspace(str(b))
    assert editor.current_path.parent == a
    assert window.controller.working_dir == a


def test_attachment_stays_in_its_project(folders, monkeypatch):
    window, a, b = folders
    class Capture(FakeWorker):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.received = kwargs["attachments"]
    monkeypatch.setattr(mw, "AgentWorker", Capture)
    window.chat.attach_files([str(a / "a.txt")])
    window._switch_workspace(str(b))
    window.chat.input.setPlainText("mensaje para B")
    window.chat._submit()
    worker = Capture.instances[-1]
    assert worker.working_dir == b
    assert not list((b / ".isycode-ide/attachments").glob("*"))
    assert not worker.received


def test_steer_replay(tmp_path):
    from tests.test_branch_steer import make_agent
    from core.conversations import replay_segments
    store = ConversationStore(tmp_path)
    session = store.create()
    agent, provider = make_agent(tmp_path, session)
    async def run():
        return [c async for c in ConversationService(store).run_agent(agent, "hazlo")]
    asyncio.run(run())
    assert provider.calls == 2
    wire = list(store.turn_wires(session).values())[-1]
    assert [m["content"] for m in wire] == ["hazlo", "primera", "mejor en azul", "con steer"]
    view = [s["text"] for s in replay_segments(wire, store.events(session)) if s["kind"] == "text"]
    assert view == ["primera", "con steer"]


def test_anthropic_replay():
    from core.conversations import replay_segments
    call = SimpleNamespace(id="uno", name="read", arguments={"path": "a.txt"})
    response = SimpleNamespace(content="voy", tool_calls=[call])
    blocks = AnthropicProvider.build_tool_messages(None, response, [{"tool_call_id": "uno", "content": "hola"}])
    wire = [{"role": "user", "content": "lee"}, *blocks, {"role": "assistant", "content": "fin"}]
    events = [{"type": "tool_finished", "call_id": "uno", "tool": "read", "success": True}]
    cards = [s for s in replay_segments(wire, events) if s["kind"] == "tool"]
    assert cards[0]["result"] == "hola"


def test_untrack_only_the_selected_file(tmp_path, monkeypatch):
    """Prueba de selección en Git real. El único rm se convierte en dry-run."""
    from core.github_changes import ReviewedActions
    from tests.test_github_local import git, make

    root = make(tmp_path / "repo")
    for name in ("datos[1].bin", "datos1.bin"):
        (root / name).write_bytes(b"\0a")
    git(root, "add", ".")
    git(root, "commit", "-m", "dos archivos")
    (root / "datos[1].bin").write_bytes(b"\0b")
    sync = ReviewedActions(root)
    assert "datos[1].bin" in asyncio.run(sync.changes())[1]
    original = sync._git
    targeted = []

    async def preview(args, **kwargs):
        if args[0] != "rm":
            return await original(args, **kwargs)
        assert "--cached" in args
        result = await original(["rm", "--dry-run", *args[1:]], **kwargs)
        targeted.extend(result.stdout.decode().splitlines())
        return result

    monkeypatch.setattr(sync, "_git", preview)
    asyncio.run(sync.untrack(["datos[1].bin"], operator_approved=True))
    assert git(root, "diff", "--cached", "--name-only") == ""
    assert targeted == ["rm 'datos[1].bin'"]


def test_retry_repeated_instruction_after_failed_start(folders):
    window, a, b = folders
    store = window.controller.conversations
    window._session_id = session = store.create()
    turn = store.begin(session, "verifica", "mock", "mock-model", "openai")
    store.append_response(session, turn, "todo bien")
    store.finish(turn, "completed")
    # Segundo intento sin fila en turns, como en test_audit_20261225.py:120.
    window._start_agent("verifica")
    window._worker.finish()
    window._retry_last_prompt("verifica", resume=True)
    assert window._worker.prompt == "verifica"


def test_crlf_save(folders):
    window, a, b = folders
    path = a / "dos.txt"
    path.write_bytes(b"uno\r\ndos\r\n")
    window._open_file(str(path))
    editor = window.editor_panel
    assert editor.current_path == path
    assert not editor.dirty()
    editor.editor.setPlainText("uno\ntres\n")
    assert editor.save(), editor.message_label.text()
    assert path.read_bytes() == b"uno\r\ntres\r\n"


def test_force_lease_keeps_reviewed_head(tmp_path, monkeypatch):
    """Usa la misma llamada del panel. Intercepta todo push antes de ejecutar Git."""
    from core.github_local import LocalActions
    from core.github_service import GitHubError
    from tests.test_github_local import make, git

    root = make(tmp_path / "repo")
    sync = LocalActions(root)
    target = "a" * 40
    pushes = []

    async def divergence(repo):
        return dict(branch="main", remote="origin", target=target,
                    head=git(root, "rev-parse", "HEAD"))

    async def capture(args, **kwargs):
        assert args[0] == "push"
        pushes.append(args[-1].split(":")[0])
        return SimpleNamespace(returncode=0)

    async def rescue(branch, head):
        return "simulado"

    monkeypatch.setattr(sync, "divergence", divergence)
    monkeypatch.setattr(sync, "_git", capture)
    monkeypatch.setattr(sync, "_rescue_branch", rescue)
    reviewed = asyncio.run(divergence("Fixture/faro"))
    (root / "extra.txt").write_text("posterior a la revisión")
    git(root, "add", "extra.txt")
    git(root, "commit", "-m", "posterior")
    try:
        asyncio.run(sync.force_with_lease("Fixture/faro", reviewed["target"], reviewed=reviewed, operator_approved=True))
    except GitHubError:
        assert not pushes
        return
    assert pushes == [reviewed["head"]], "El HEAD actual cambió y no es el que se revisó"


def test_distinct_attachments_with_same_name(tmp_path, monkeypatch):
    from core import attachment_router
    monkeypatch.setattr(attachment_router, "time", SimpleNamespace(time=lambda: 12345.678))
    paths = []
    for folder in ("A", "B"):
        source = tmp_path / folder / "nota.txt"
        source.parent.mkdir()
        source.write_text(folder)
        paths.append(attachment_router.stage_attachment(tmp_path / "proyecto", source_path=source))
    assert [p.read_text() for p in paths] == ["A", "B"]


def test_save_all_on_close(folders, monkeypatch):
    window, a, b = folders
    editor = draft(window, a)
    window._open_file(str(a / "b.txt"))
    editor.editor.setPlainText("otro cambio")
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.SaveAll)
    assert window.close()
    assert (a / "a.txt").read_text() == "borrador"
    assert (a / "b.txt").read_text() == "otro cambio"


def test_reload_and_save_all_protect_local_and_external_work(folders, monkeypatch):
    window, a, b = folders
    editor = draft(window, a)
    (a / "a.txt").write_text("externo")
    assert not editor.reload_current_file()
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.SaveAll)
    assert not window.close()
    assert editor.current_text() == "borrador"
    assert (a / "a.txt").read_text() == "externo"


def test_draft_roundtrip_by_workspace_and_session(folders):
    window, a, b = folders
    chat = window.chat
    session = window.controller.conversations.create()
    chat.input.setPlainText("borrador de A")
    chat.attach_files([str(a / "a.txt")])
    window._resume_session(session)
    assert not chat.input.toPlainText() and not chat._pending_attachments
    chat.input.setPlainText("sesión A")
    chat.attach_image_bytes(b"captura")
    window._switch_workspace(str(b))
    assert not chat.input.toPlainText() and not chat._pending_attachments
    window._resume_session(session, str(a))
    assert chat.input.toPlainText() == "sesión A"
    assert chat._pending_attachments[0]["raw"] == b"captura"
    window._new_session()
    assert chat.input.toPlainText() == "borrador de A"
    assert chat._pending_attachments[0]["path"] == str(a / "a.txt")


def test_steer_in_window_keeps_message_order(folders):
    window, a, b = folders
    store = window.controller.conversations
    session = store.create()
    from tests.test_branch_steer import make_agent
    agent, _ = make_agent(a, session)

    async def run():
        return [c async for c in ConversationService(store).run_agent(agent, "hazlo")]

    asyncio.run(run())
    window._resume_session(session)
    assert [m["content"] for m in window.chat.message_records()] == [
        "hazlo", "primera", "mejor en azul", "con steer"]


def test_retry_knows_which_attempt_was_saved(folders):
    window, a, b = folders
    store = window.controller.conversations
    window._start_agent("verifica")
    worker = window._worker
    session = window._session_id
    turn = store.begin(session, "verifica", "mock", "mock-model", "openai")
    store.finish(turn, "failed")
    worker.saved_turn_id = turn
    worker.finish()
    window._retry_last_prompt("verifica", resume=True)
    assert window._worker.prompt == window._RESUME_PROMPT
