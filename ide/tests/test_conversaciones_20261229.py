"""Auditoría del 29 dic 2026: los ocho fallos de las conversaciones, reproducidos usando el IDE."""
import asyncio, json, os, signal, sqlite3, subprocess, sys, textwrap, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QTextDocument
from PySide6.QtWidgets import QApplication, QWidget

from core.conversations import ConversationService, ConversationStore, replay_segments
from tests.test_branch_steer import make_agent
from tests.test_turnos_paralelos import FakeWorker, make_window, qapp  # noqa: F401
from ui.panels.chat import ApprovalCard, ChatPanel, MessageBubble, StreamingAssistantBubble, _render_markdown

DIFF = "--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-Hola\n+Buenas\n"


@pytest.fixture
def chat(qtbot):
    panel = ChatPanel()
    qtbot.addWidget(panel)
    panel.resize(900, 700)
    panel.show()
    qtbot.waitExposed(panel)
    return panel


@pytest.fixture
def window(qapp, monkeypatch, tmp_path, qtbot):  # noqa: F811
    folder = tmp_path / "PITON"
    folder.mkdir()
    win = make_window(qapp, monkeypatch, folder)
    win.resize(1366, 768)
    win.show()
    win.activateWindow()
    qtbot.waitUntil(win.isActiveWindow)
    yield win
    for worker in FakeWorker.instances:
        worker._running = False
    win.close()


def plain(markdown_text):
    document = QTextDocument()
    document.setHtml(_render_markdown(markdown_text))
    return [line.rstrip() for line in document.toPlainText().split("\n") if line.strip()]


def on_screen(win, kind):
    """In reading order, without the widgets of the conversation that just left."""
    layout = win.chat.messages_layout
    found = [layout.itemAt(i).widget() for i in range(layout.count())]
    return [w for w in found if isinstance(w, kind)]


def answers(win):
    return on_screen(win, StreamingAssistantBubble)


# --- 1. listas -----------------------------------------------------------------------------------

def test_a_list_right_after_a_paragraph_is_a_list(qapp):  # noqa: F811
    lines = plain("Esto encontré:\n- uno\n- dos\n  - dentro\n1. primero\n2. segundo")
    assert lines == ["Esto encontré:", "uno", "dos", "dentro", "primero", "segundo"]


def test_code_inside_a_list_keeps_its_lines(qapp):  # noqa: F811
    text = "Pasos:\n1. Prueba\n   ```python\n   def f():\n       return 1\n   ```\n2. Corre"
    assert plain(text) == ["Pasos:", "Prueba", "Copiar código", "def f():", "    return 1", "Corre"]


def test_everyday_markdown_of_a_model(qapp):  # noqa: F811
    html = _render_markdown("- [x] hecho\n- [ ] falta\n\n~~viejo~~ y https://example.com/a?b=1\nabre app.py")
    assert "☑ hecho" in html and "☐ falta" in html and "[x]" not in html
    assert "<s>viejo</s>" in html and 'href="https://example.com/a?b=1"' in html
    assert "app.py" in html and "app.py</a>" not in html  # a file, not a site
    assert "<br" in html  # a line break of the model is a line break
    assert 'href="isycode-copy:' not in _render_markdown("[pulsa](isycode-copy:cm0=)")
    assert "<table>" in _render_markdown("| a | b |\n| - | - |\n| 1 | 2 |")


# --- 2. nombres y resultados a la vista ----------------------------------------------------------

@pytest.mark.parametrize("width", [700, 900, 1366, 1920])
def test_the_name_and_the_result_of_a_card_can_be_seen(chat, qtbot, width):
    chat.resize(width, 700)
    chat.add_user_message("cambia el saludo")
    good = chat.add_tool_call("edit", {"path": "app.py", "old": "Hola", "new": "Buenas"})
    good.set_result(True, "")
    bad = chat.add_tool_call("read", {"path": "no.py"})
    bad.set_result(False, "", "no está", error_code="FILE_NOT_FOUND")
    assert not good.isVisible() and not bad.isVisible()
    chat._streaming_bubble.tools_toggle.click()
    approval = chat.add_approval_card("uno", "edit", {"path": "app.py"}, DIFF)
    qtbot.waitUntil(lambda: good.isVisible() and bad.isVisible())
    qtbot.wait(60)
    for label, text in ((approval._title_label, "[+/-] DIFF · Editar app.py"), (good.status_label, "✓ completada"),
                        (bad.status_label, "✗ Falló"), (good.header_label, "[+/-] DIFF · Reemplazar código")):
        assert label.text() == text
        assert label.visibleRegion().boundingRect().width() >= label.fontMetrics().horizontalAdvance(text)


def test_a_very_long_name_never_widens_the_column(chat, qtbot):
    chat.resize(520, 700)
    chat.add_approval_card("uno", "edit", {"path": "a" * 180 + ".py"}, DIFF)
    chat.add_tool_call("x" * 160, {}).set_result(True, "")
    qtbot.wait(60)
    assert chat.messages_container.width() <= chat.scroll.viewport().width()


# --- 3. salir y volver con una herramienta corriendo ----------------------------------------------

def test_the_result_lands_after_leaving_and_coming_back(window, qtbot):
    window._start_agent("cambia el saludo")
    worker, session, folder = FakeWorker.instances[-1], window._session_id, window.controller.working_dir
    call = {"id": "c1", "tool": "read", "arguments": {"path": "app.py"}}
    worker.text_chunk.emit("Voy a ")
    worker.text_chunk.emit("leer. ")
    worker.tool_call.emit(call)
    window._new_session()
    qtbot.wait(20)  # the old card is really gone
    window._resume_session(session, str(folder))
    worker.tool_result.emit({**call, "success": True, "stdout": "a\nb\n"})
    worker.text_chunk.emit("Listo.")
    bubbles = answers(window)
    assert [b.visible_text() for b in bubbles] == ["Voy a leer. ", "Listo."]
    assert [c.status_label.text() for b in bubbles for c in b._tool_cards] == ["✓ completada"]
    assert [m["content"] for m in window.chat.message_records()][:2] == ["cambia el saludo", "Voy a leer. "]


def test_what_happened_while_away_is_drawn_once_and_in_order(window, qtbot):
    window._start_agent("revisa")
    worker, session, folder = FakeWorker.instances[-1], window._session_id, window.controller.working_dir
    worker.text_chunk.emit("antes ")
    window._new_session()
    call = {"id": "c1", "tool": "grep", "arguments": {"pattern": "x"}}
    worker.text_chunk.emit("fuera ")
    worker.tool_call.emit(call)
    worker.tool_result.emit({**call, "success": False, "stderr": "no", "error_code": "SEARCH_LIMIT"})
    worker.text_chunk.emit("sigue ")
    window._resume_session(session, str(folder))
    worker.text_chunk.emit("aquí")
    assert [b.visible_text() for b in answers(window)] == ["antes fuera ", "sigue aquí"]
    assert [c.status_label.text() for c in answers(window)[0]._tool_cards] == ["✗ Falló"]
    assert shown_prompts(window) == ["revisa"]
    assert window.chat.stop_button.isVisible()


def test_clearing_the_chat_with_a_tool_running_does_not_break_its_result(window, qtbot):
    window._start_agent("revisa")
    worker = FakeWorker.instances[-1]
    call = {"id": "c1", "tool": "read", "arguments": {"path": "a.py"}}
    worker.tool_call.emit(call)
    window._clear_chat()
    qtbot.wait(20)
    worker.tool_result.emit({**call, "success": True, "stdout": "a"})
    worker.text_chunk.emit("sigo")
    assert answers(window)[-1].visible_text() == "sigo"


# --- 4. el teclado es de quien lo está usando ------------------------------------------------------

def test_a_turn_that_ends_does_not_take_the_keyboard_from_the_editor(window, qtbot):
    (window.controller.working_dir / "app.py").write_text("x = 1\n")
    window._open_file(str(window.controller.working_dir / "app.py"))
    window.panel_bar.set_view("code")
    editor = window.editor_panel.editor
    window._start_agent("revisa")
    worker = FakeWorker.instances[-1]
    worker.text_chunk.emit("hola")
    editor.setFocus()
    qtbot.waitUntil(editor.hasFocus)
    worker._running = False
    worker.session_done.emit(window._session_id)
    worker.finished.emit()
    qtbot.wait(20)
    assert editor.hasFocus()
    qtbot.keyClicks(window.focusWidget(), "abc")
    assert window.chat.input.toPlainText() == "" and "abc" in editor.toPlainText()
    editor.setPlainText("x = 1\n")  # nothing to save when the window closes


def test_the_composer_still_gets_the_keyboard_inside_the_chat(window, qtbot):
    window._start_agent("revisa")
    worker = FakeWorker.instances[-1]
    window.chat.stop_button.setFocus()
    worker._running = False
    worker.session_done.emit(window._session_id)
    assert window.chat.input.hasFocus()


# --- 5. Y, N y Esc responden a la tarjeta ----------------------------------------------------------

def asking(window, qtbot):
    window.chat.input.setFocus()
    qtbot.waitUntil(window.chat.input.hasFocus)
    window._start_agent("cambia el saludo")
    worker = FakeWorker.instances[-1]
    worker.approval_requested.emit("uno", "edit", {"path": "app.py"}, DIFF)
    return worker, window.chat.active_approval_card()


@pytest.mark.parametrize("key,answer", [(Qt.Key.Key_Y, True), (Qt.Key.Key_N, False), (Qt.Key.Key_Escape, False)])
def test_the_keys_of_the_card_work_right_after_sending(window, qtbot, key, answer):
    worker, card = asking(window, qtbot)
    qtbot.wait(ApprovalCard.KEYS_AFTER_MS + 60)
    assert card.reject_button.hasFocus()
    qtbot.keyClick(window.focusWidget(), key)
    assert worker.resolved == [("uno", answer)]
    assert not worker._cancelled  # the turn goes on
    assert window.chat.input.hasFocus() and window.chat.input.toPlainText() == ""


def test_a_question_opens_no_loose_windows(window, qtbot):
    class Watch(QObject):
        opened = []

        def eventFilter(self, widget, event):
            if event.type() == QEvent.Type.Show and isinstance(widget, QWidget) and widget.isWindow():
                self.opened.append(widget.objectName())
            return False

    watch = Watch()
    QApplication.instance().installEventFilter(watch)
    try:
        asking(window, qtbot)
        FakeWorker.instances[-1].approval_requested.emit("dos", "bash", {"approval_kind": "command", "argv": ["ls"]}, "")
        qtbot.wait(30)
    finally:
        QApplication.instance().removeEventFilter(watch)
    assert watch.opened == [] and window.isActiveWindow()


def test_a_letter_already_on_its_way_decides_nothing(window, qtbot):
    worker, card = asking(window, qtbot)
    qtbot.keyClick(window.focusWidget(), Qt.Key.Key_Y)
    assert worker.resolved == [] and not card._decided


def test_writing_instead_of_answering_goes_to_the_composer(window, qtbot):
    worker, card = asking(window, qtbot)
    for letter in "hey":
        qtbot.keyClick(window.focusWidget(), letter)
    assert window.chat.input.toPlainText() == "hey" and worker.resolved == []


def test_a_pause_after_erasing_hands_the_keyboard_over(window, qtbot):
    window.chat.input.setFocus()
    window._start_agent("cambia el saludo")
    worker = FakeWorker.instances[-1]
    qtbot.keyClicks(window.chat.input, "y")
    qtbot.keyClick(window.chat.input, Qt.Key.Key_Backspace)
    worker.approval_requested.emit("uno", "edit", {"path": "app.py"}, DIFF)
    assert window.chat.input.hasFocus()
    card = window.chat.active_approval_card()
    qtbot.waitUntil(card.reject_button.hasFocus, timeout=3000)


def test_escape_while_writing_rejects_only_the_change(window, qtbot):
    window.chat.input.setFocus()
    window._start_agent("cambia el saludo")
    worker = FakeWorker.instances[-1]
    window.chat.input.setPlainText("y además")
    worker.approval_requested.emit("uno", "edit", {"path": "app.py"}, DIFF)
    assert window.chat.input.hasFocus()
    qtbot.keyClick(window.chat.input, Qt.Key.Key_Escape)
    assert worker.resolved == [("uno", False)] and not worker._cancelled
    assert window.chat.input.toPlainText() == "y además"
    qtbot.keyClick(window.chat.input, Qt.Key.Key_Escape)  # nothing left to answer: now it stops
    assert worker._cancelled


def test_the_question_of_another_conversation_never_takes_the_keyboard(window, qtbot):
    window._start_agent("primero")
    other = FakeWorker.instances[-1]
    window._new_session()
    window._start_agent("segundo")
    window.chat.input.setFocus()
    other.approval_requested.emit("uno", "edit", {"path": "app.py"}, DIFF)
    assert window.chat.input.hasFocus()


def test_the_buttons_of_a_long_change_stay_in_view(chat, qtbot):
    chat.resize(900, 420)
    for number in range(6):
        chat.add_user_message(f"mensaje {number}")
    diff = DIFF + "\n".join(f"+linea {n}" for n in range(80))
    card = chat.add_approval_card("uno", "edit", {"path": "app.py"}, diff)
    qtbot.wait(80)
    for button in (card.approve_button, card.reject_button):
        assert button.visibleRegion().boundingRect().height() >= button.height() - 1


# --- 6. un chat reabierto se ve como en vivo --------------------------------------------------------

def saved_turn(store, session, number=0, text="Listo."):
    prompt, call = f"pregunta {number}", f"c{number}"
    turn = store.begin(session, prompt, "mock", "mock-model", "openai")
    for kind in ("tool_started", "tool_finished"):
        store.append_event(session, turn, {"type": kind, "tool": "project_tree", "call_id": "project-bootstrap", "success": True})
        store.append_event(session, turn, {"type": kind, "tool": "edit", "call_id": call, "success": True})
    store.append_response(session, turn, text)
    envelope = {"success": True, "stdout": "Cambio aplicado: app.py", "stderr": "", "returncode": 0, "error_code": None,
                "evidence": {"proposal": {"path": "app.py", "line_start": 2}}}
    store.finish(turn, "completed", [
        {"role": "user", "content": prompt},
        {"role": "assistant", "content": "", "tool_calls": [{"id": call, "function": {"name": "editar", "arguments": json.dumps(
            {"accion": "reemplazar", "args": {"path": "app.py", "old": "Hola", "new": "Buenas"}})}}]},
        {"role": "tool", "tool_call_id": call, "content": json.dumps(envelope)},
        {"role": "assistant", "content": text}])
    return turn


def test_reopening_shows_the_same_cards_as_live(window, qtbot):
    store = window.controller.conversations
    session = store.create("vieja")
    saved_turn(store, session)
    window._resume_session(session)
    cards = [card for bubble in answers(window) for card in bubble._tool_cards]
    assert [(c.header_label.text(), c.args_label.text(), c.status_label.text()) for c in cards] == [
        ("[+/-] DIFF · Reemplazar código", "Archivo: app.py · cambio aplicado", "✓ completada")]
    details = cards[0].detail_area.toPlainText()
    assert '"stdout"' not in details and "accion" not in details and "Buenas" in details


def test_an_unknown_action_and_a_shortened_result_are_still_shown():
    wire = [{"role": "user", "content": "x"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "a", "function": {"name": "leer", "arguments": '{"accion": "nada"}'}},
                {"id": "b", "function": {"name": "leer", "arguments": '{"accion": "archivo", "args": {"path": "a.py"}}'}}]},
            {"role": "tool", "tool_call_id": "b", "content": '{"success": true, "stdout": "ab…[compactado: 9'}]
    first, second = replay_segments(wire, [])
    assert first["name"] == "leer" and first["arguments"] == {"accion": "nada"}
    assert second["name"] == "read" and second["arguments"] == {"path": "a.py"}
    assert second["result"].startswith('{"success": true')


# --- 7. guardar la respuesta por tandas --------------------------------------------------------------

def spy(store, monkeypatch):
    writes, real = [], store.append_response
    monkeypatch.setattr(store, "append_response", lambda *args: (writes.append(args[2]), real(*args))[1])
    return writes


def run_chunks(store, tmp_path, produce):
    session = store.create()
    agent, _provider = make_agent(tmp_path, session)
    agent.run = lambda _prompt: produce(agent)
    return session, ConversationService(store).run_agent(agent, "hazlo")


def test_many_fragments_are_a_few_writes_and_no_text_is_lost(tmp_path, monkeypatch):
    store = ConversationStore(tmp_path)
    writes = spy(store, monkeypatch)

    async def produce(_agent):
        for number in range(3000):
            yield f"{number} "

    async def go():
        session, stream = run_chunks(store, tmp_path, produce)
        return session, "".join([chunk async for chunk in stream])

    session, seen = asyncio.run(go())
    assert store.transcript(session)[-1]["content"] == seen == "".join(f"{n} " for n in range(3000))
    assert store.turn_status(session) == "completed"
    assert len(writes) < 60


def test_a_quiet_stream_is_saved_without_waiting_for_more(tmp_path):
    store = ConversationStore(tmp_path)

    async def produce(_agent):
        yield "uno "
        yield "dos"
        await asyncio.sleep(30)

    async def go():
        session, stream = run_chunks(store, tmp_path, produce)
        assert [await anext(stream), await anext(stream)] == ["uno ", "dos"]
        waiting = asyncio.ensure_future(anext(stream))
        await asyncio.sleep(0.6)
        saved = store.transcript(session)[-1]["content"]
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        return session, saved

    session, saved = asyncio.run(go())
    assert saved == "uno dos"
    assert store.turn_status(session) == "cancelled"


@pytest.mark.parametrize("ending", ["cancel", "error", "close"])
def test_every_way_of_ending_saves_the_last_fragment(tmp_path, ending):
    store = ConversationStore(tmp_path)

    async def produce(_agent):
        for number in range(50):
            yield f"{number},"
        if ending == "error":
            raise RuntimeError("se cortó")
        await asyncio.sleep(30)

    async def go():
        session, stream = run_chunks(store, tmp_path, produce)
        got = [await anext(stream) for _ in range(50)]
        if ending == "close":
            await stream.aclose()
        else:
            last = asyncio.ensure_future(anext(stream))
            await asyncio.sleep(0)
            if ending == "cancel":
                last.cancel()
            with pytest.raises((asyncio.CancelledError, RuntimeError)):
                await last
        return session, "".join(got)

    session, got = asyncio.run(go())
    assert store.transcript(session)[-1]["content"] == got


def test_text_and_events_keep_their_order(tmp_path):
    store = ConversationStore(tmp_path)
    order = []

    async def produce(agent):
        yield "antes "
        yield "de leer"
        agent.tool_execution.on_event({"type": "tool_started", "tool": "read", "call_id": "c"})
        order.append(store.transcript(session)[-1]["content"])
        yield " después"

    session = None

    async def go():
        nonlocal session
        session, stream = run_chunks(store, tmp_path, produce)
        async for _chunk in stream:
            pass

    asyncio.run(go())
    assert order == ["antes de leer"]
    assert store.transcript(session)[-1]["content"] == "antes de leer después"


def test_a_failed_write_keeps_its_text_for_the_next_one(tmp_path, monkeypatch):
    store = ConversationStore(tmp_path)
    real, calls = store.append_response, []

    def flaky(*args):
        calls.append(args[2])
        if len(calls) == 2:
            raise sqlite3.OperationalError("database is locked")
        return real(*args)

    monkeypatch.setattr(store, "append_response", flaky)

    async def produce(_agent):
        yield "a"
        yield "b"
        await asyncio.sleep(0.5)  # the timer tries "b" and fails
        yield "c"

    async def go():
        session, stream = run_chunks(store, tmp_path, produce)
        async for _chunk in stream:
            pass
        return session

    assert store.transcript(asyncio.run(go()))[-1]["content"] == "abc"


@pytest.mark.skipif(not hasattr(signal, "SIGKILL"), reason="needs SIGKILL")
def test_killing_the_ide_mid_answer_loses_at_most_the_last_instant(tmp_path):
    script = textwrap.dedent("""
        import asyncio, sys
        from pathlib import Path
        sys.path.insert(0, sys.argv[2])
        from tests.test_conversaciones_20261229 import ConversationStore, run_chunks
        folder = Path(sys.argv[1])
        async def produce(_agent):
            for number in range(10_000):
                yield f"{number},"
                await asyncio.sleep(0.01)
        async def go():
            session, stream = run_chunks(ConversationStore(folder), folder, produce)
            print(session, flush=True)
            async for chunk in stream:
                print(chunk, flush=True)
        asyncio.run(go())
    """)
    child = subprocess.Popen([sys.executable, "-c", script, str(tmp_path), str(Path(__file__).parent.parent)],
                             stdout=subprocess.PIPE, text=True)
    try:
        session = child.stdout.readline().strip()
        shown, until = [], None
        while until is None or time.monotonic() < until:
            shown.append(child.stdout.readline().strip())
            until = until or time.monotonic() + 1.5
    finally:
        child.kill()
        shown += child.stdout.read().split()
        child.wait()
    store = ConversationStore(tmp_path)
    saved = store.transcript(session)[-1]["content"].split(",")[:-1]
    assert saved == [str(n) for n in range(len(saved))]
    assert len(shown) - len(saved) < 60  # 0.25 s at 100 fragments a second, with room for a slow machine
    assert store.turn_status(session) == "interrupted"


# --- 8. abrir un chat largo ---------------------------------------------------------------------------

@pytest.fixture
def long_chat(window, qtbot):
    store = window.controller.conversations
    session = store.create("larga")
    for number in range(40):
        saved_turn(store, session, number, text=f"respuesta {number}")
    window._resume_session(session)
    qtbot.wait(80)
    return window


def shown_prompts(win):
    return [bubble.text for bubble in on_screen(win, MessageBubble)]


def test_a_long_chat_opens_at_its_end_with_the_last_turns(long_chat):
    chat = long_chat.chat
    assert shown_prompts(long_chat) == [f"pregunta {n}" for n in range(40 - chat.TURNS_SHOWN, 40)]
    bar = chat.scroll.verticalScrollBar()
    assert bar.maximum() - bar.value() <= 40
    assert "28 turnos" in chat._earlier_button.text()


def test_reading_up_brings_the_rest_without_moving_the_page(long_chat, qtbot):
    chat = long_chat.chat
    bar = chat.scroll.verticalScrollBar()
    first = next(b for b in on_screen(long_chat, MessageBubble) if b.text == "pregunta 28")
    bar.setValue(0)
    where = first.mapTo(chat.scroll.viewport(), first.rect().topLeft()).y()
    qtbot.waitUntil(lambda: len(shown_prompts(long_chat)) == 24)
    qtbot.wait(500)
    assert abs(first.mapTo(chat.scroll.viewport(), first.rect().topLeft()).y() - where) <= 40
    while chat._earlier:
        chat.show_earlier()
    assert shown_prompts(long_chat) == [f"pregunta {n}" for n in range(40)]
    assert chat._earlier_button is None
    assert [m["content"] for m in chat.message_records()] == [
        text for n in range(40) for text in (f"pregunta {n}", f"respuesta {n}")]


def test_branching_a_long_chat_keeps_the_messages_not_drawn(long_chat):
    bubble = next(b for b in on_screen(long_chat, MessageBubble) if b.text == "pregunta 35")
    long_chat.chat.show_earlier()  # its place among the records changed since it was drawn
    bubble.branch_requested.emit()
    copied = long_chat.controller.conversations.transcript(long_chat._session_id)
    assert [m["content"] for m in copied] == [
        text for n in range(35) for text in (f"pregunta {n}", f"respuesta {n}")] + ["pregunta 35"]


def test_older_messages_arrive_without_touching_the_running_turn(long_chat, qtbot):
    window = long_chat
    window._start_agent("una más")
    worker = FakeWorker.instances[-1]
    worker.text_chunk.emit("escribiendo ")
    window.chat.show_earlier()
    worker.text_chunk.emit("todavía")
    assert answers(window)[-1].visible_text() == "escribiendo todavía"
    assert window.chat.stop_button.isVisible()
    assert shown_prompts(window)[-1] == "una más"

