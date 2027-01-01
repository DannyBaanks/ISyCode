"""Steer/queue con foto pegada: persistencia segura y llegada al modelo."""
import base64, os, struct
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import pytest
from core.attachment_router import stage_attachment
from core.plan_queue import PlanQueueStore

def _png():
    ihdr = struct.pack(">IIBBBBB", 16, 12, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + ihdr + b"\x00\x00\x00\x00"

def test_store_steer_y_queue_con_adjunto_sin_base64(tmp_path):
    staged = stage_attachment(tmp_path, raw_bytes=_png(), filename="foto.png")
    store = PlanQueueStore(tmp_path)
    item = store.enqueue("s1", "mira esta foto", kind="steer", attachments=[str(staged)])
    assert item["attachments"][0]["name"].endswith("foto.png")
    raw = (tmp_path / ".isycode-ide" / "plan-queue.json").read_text()
    assert base64.b64encode(_png()).decode() not in raw
    # editar texto y convertir a queue conserva el adjunto; cancelar no reclama
    store.update_queue("s1", item["id"], text="mira bien", kind="queue")
    claimed = store.claim_next_queue("s1")
    assert claimed["attachments"][0]["path"] == str(staged)
    q = store.enqueue("s1", "otra", kind="queue", attachments=[str(staged)])
    store.cancel_queue("s1", q["id"])
    assert store.pending("s1") == []
    # límites: fuera del workspace/adjuntos, demasiados, imagen falsa
    outside = tmp_path.parent / "fuera.png"; outside.write_bytes(_png())
    with pytest.raises(ValueError):
        store.enqueue("s1", "x", kind="steer", attachments=[str(outside)])
    with pytest.raises(ValueError):
        store.enqueue("s1", "x", kind="steer", attachments=[str(staged)] * 6)
    with pytest.raises(ValueError):
        stage_attachment(tmp_path, raw_bytes=b"no es png", filename="falsa.png")
    with pytest.raises(ValueError):
        stage_attachment(tmp_path, raw_bytes=b"x" * (8_000_001), filename="grande.bin")

def test_agent_apply_steer_con_foto_llega_al_siguiente_paso(tmp_path):
    from core.agent.run import Agent, AgentContext
    from core.policy import PolicyEngine
    from core.runtime import RuntimeRegistry
    from core.secret_broker import SecretBroker
    from core.agent import ProviderRegistry
    staged = stage_attachment(tmp_path, raw_bytes=_png(), filename="foto.png")
    ctx = AgentContext(provider_name="x", model="m", system_prompt="",
                       working_dir=str(tmp_path), session_id="s1")
    broker = SecretBroker()
    agent = Agent(ctx, ProviderRegistry(broker), PolicyEngine(),
                  RuntimeRegistry(tmp_path), broker)
    assert agent.queue_steer("mira esta foto", attachments=[str(staged)])
    assert agent._apply_steers() == ["mira esta foto"]
    content = agent.messages[-1]["content"]
    assert "mira esta foto" in content
    assert "isycode_see_image" in content and "token=att_" in content  # ruta FlowSight
    assert base64.b64encode(_png()).decode() not in content

def test_mainwindow_steer_con_foto_pegada_turno_corriendo(tmp_path):
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from ui.app import AppController
    from ui.main_window import MainWindow
    controller = AppController(tmp_path)
    session = controller.conversations.create(title="Frente")
    win = MainWindow(controller); win._session_id = session
    class FakeWorker:
        def queue_steer(self, text, attachments=None):
            controller.plan_queue_store.enqueue(session, text, kind="steer",
                                                attachments=attachments)
            return True
    win._running_worker = lambda *a, **k: FakeWorker()
    win.chat.attach_image_bytes(_png(), "pegada.png")
    win.chat.input.setPlainText("mira la foto")
    win.chat.send_button.click(); app.processEvents()
    pending = controller.plan_queue_store.pending(session, "steer")
    assert [q["text"] for q in pending] == ["mira la foto"]
    assert pending[0]["attachments"] and pending[0]["attachments"][0]["name"].endswith("pegada.png")
    assert win.chat._pending_attachments == []
    win.close()

def test_dispatch_queue_con_adjunto_lo_pasa_al_turno(tmp_path):
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from ui.app import AppController
    from ui.main_window import MainWindow
    controller = AppController(tmp_path)
    session = controller.conversations.create(title="Frente")
    staged = stage_attachment(tmp_path, raw_bytes=_png(), filename="foto.png")
    controller.plan_queue_store.enqueue(session, "revisa", kind="queue",
                                        attachments=[str(staged)])
    win = MainWindow(controller); win._session_id = session
    seen = {}
    win._running_worker = lambda *a, **k: seen.get("worker")
    def fake_start(prompt, attachments=None, **kw):
        seen["prompt"] = prompt; seen["attachments"] = attachments
        seen["worker"] = object()
    win._start_agent = fake_start
    assert win._dispatch_queued_prompt() is True
    assert seen == {"prompt": "revisa", "attachments": [str(staged)], "worker": seen["worker"]}
    win.close()
