"""Real local HTTP from mobile through Qt and back, with a streaming model fixture."""
import threading
from http.server import ThreadingHTTPServer
from uuid import uuid4

from core.agent.providers import ProviderConfig
from core.mobile_share import MobileShare
from tests.test_audit_20261225 import _Server
from tests.test_mobile_share import call, pair
from tests.test_turnos_paralelos import system_texts
from ui.app import AppController
from ui.main_window import MainWindow


def test_only_reviewed_draft_starts_one_turn(qtbot, monkeypatch, tmp_path):
    monkeypatch.setattr("ui.panels.navegador.WEBENGINE_AVAILABLE", False)
    start = MobileShare.start
    monkeypatch.setattr(MobileShare, "start", lambda self: start(self, port=0))
    controller = AppController(tmp_path)
    store = controller.conversations
    other = store.create(title="B")
    session = store.create(title="A")
    window = MainWindow(controller)
    qtbot.addWidget(window)
    window._resume_session(session)
    for combo, name in ((window.provider_combo, "mock"), (window.model_combo, "mock-model")):
        combo.blockSignals(True)
        combo.clear()
        combo.addItem(name, name)
        combo.setCurrentIndex(0)
        combo.blockSignals(False)
        if combo is window.provider_combo:
            window._on_provider_changed(name)
    window.show()

    with ThreadingHTTPServer(("127.0.0.1", 0), _Server) as model:
        threading.Thread(target=model.serve_forever, daemon=True).start()
        config = ProviderConfig(name="mock", provider_type="openai-compatible", model="mock-model",
                                auth="none", endpoint=f"http://127.0.0.1:{model.server_port}/v1")
        monkeypatch.setattr(controller.provider_registry, "get_config", lambda *a, **kw: config)
        try:
            window._share_mobile_chat()
            dialog = window._mobile_dialog
            host = dialog.share
            key = pair(host)
            dialog._refresh()
            dialog.authorize_button.click()
            proposal = {"request_id": str(uuid4()), "text": "soy ALFA"}
            for _ in range(2):
                assert call(host, "ide/messages", key, proposal)[0] == 202
            dialog._refresh()
            dialog.copy_button.click()
            assert store.transcript(session) == []
            assert window.chat.input.toPlainText() == proposal["text"]
            window.chat.send_button.click()
            assert window._worker is not None, system_texts(window)
            qtbot.waitUntil(lambda: store.turn_status(session) == "completed", timeout=15000)
            qtbot.waitUntil(lambda: not window._workers, timeout=5000)
            assert call(host, "ide/messages", key, proposal) == (200, {"status": "accepted"})
            assert host.inbox.pending() is None
            status, thread = call(host, "ide/thread", key)
            assert status == 200 and thread["state"] == "completed"
            assert [m["role"] for m in thread["messages"]] == ["user", "assistant"]
            assert "ALFA11" in thread["messages"][1]["text"]
            assert store.transcript(other) == []
        finally:
            window.close()
            model.shutdown()
