"""Turnos simultáneos por conversación: steer solo en la suya.

Reproduce el reporte del 24 dic 2026: un turno corriendo en PITON y una
conversación nueva en FlowSight; el primer mensaje de FlowSight quedaba
como steer en cola del turno de PITON en vez de arrancar su propio turno.
Todo con carpetas temporales y workers/proveedores mockeados: ninguna
llamada real ni conversación real.
"""
import asyncio, os, sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).parent.parent))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication, QCheckBox, QDialog, QLabel, QPushButton

import ui.main_window as main_window_module
from ui.app import AppController
from ui.main_window import MainWindow


@pytest.fixture(scope="session")
def qapp():
    return QApplication.instance() or QApplication([])


class FakeWorker(QObject):
    """AgentWorker de mentira: corre hasta que el test lo detiene."""
    text_chunk = Signal(str)
    reasoning_chunk = Signal(str)
    usage_reported = Signal(dict)
    traffic = Signal(int)
    progress = Signal(dict)
    tool_call = Signal(dict)
    tool_result = Signal(dict)
    approval_requested = Signal(str, str, dict, str)
    agent_error = Signal(str)
    session_done = Signal(str)
    steer_applied = Signal(str)
    steer_leftover = Signal(str)
    finished = Signal()
    instances = []

    def __init__(self, controller, prompt, provider, model, max_turns=None,
                 parent=None, session_id="", attachments=None, compact_first=False):
        super().__init__(parent)
        self.working_dir = controller.working_dir
        self.prompt = prompt
        self.provider = provider
        self.model = model
        self.session_id = session_id
        self.approval_mode = "normal"
        self.allow_bash_session = False
        self.last_diagnostic = {}
        self._cancelled = False
        self._running = False
        self.steers = []
        self.resolved = []
        FakeWorker.instances.append(self)

    def isRunning(self):
        return self._running

    def isFinished(self):
        return not self._running

    def wait(self, _ms=None):
        return True

    def start(self):
        self._running = True

    def queue_steer(self, text, attachments=None):
        if self._cancelled or not self._running:
            return False
        self.steers.append(text)
        return True

    def cancel(self):
        self._cancelled = True
        self._running = False
        self.finished.emit()

    def finish(self):
        self._running = False
        self.finished.emit()

    def resolve_approval(self, approval_id, approved):
        self.resolved.append((approval_id, approved))
        return True

    def retry_now(self):
        return False


def make_window(qapp, monkeypatch, folder):
    FakeWorker.instances = []
    monkeypatch.setattr(main_window_module, "AgentWorker", FakeWorker)
    controller = AppController(folder)
    controller.provider_registry.get_config = lambda name, model=None: SimpleNamespace(
        provider_type="openai", name=name, model=model or "mock-model")
    win = MainWindow(controller=controller)
    for combo in (win.provider_combo, win.model_combo):
        combo.blockSignals(True)
    win.provider_combo.clear()
    win.provider_combo.addItem("mock", "mock")
    win.provider_combo.setCurrentIndex(0)
    win.model_combo.clear()
    win.model_combo.addItem("mock-model")
    win.model_combo.setCurrentText("mock-model")
    for combo in (win.provider_combo, win.model_combo):
        combo.blockSignals(False)
    return win


def system_texts(win):
    return [label.text() for label in win.chat.findChildren(QLabel)
            if label.objectName() == "systemMessage"]


def test_conversacion_nueva_en_otra_carpeta_arranca_su_turno(qapp, monkeypatch, tmp_path):
    piton = tmp_path / "PITON"; piton.mkdir()
    flow = tmp_path / "FlowSight"; flow.mkdir()
    win = make_window(qapp, monkeypatch, piton)
    win._start_agent("trabaja en PITON")
    worker_piton = FakeWorker.instances[-1]
    session_piton = win._session_id
    assert worker_piton.isRunning() and session_piton

    # Danny cambia a FlowSight y abre conversación nueva: sin sesión todavía.
    win._switch_workspace(str(flow))
    assert win._session_id is None
    win._start_agent("Hola me auditas flowsight")

    # Su mensaje NO es steer del turno de PITON: arranca el suyo.
    assert worker_piton.steers == []
    assert len(FakeWorker.instances) == 2
    worker_flow = FakeWorker.instances[-1]
    assert worker_flow is not worker_piton
    assert worker_flow.working_dir == flow.resolve()
    assert worker_flow.session_id and worker_flow.session_id != session_piton
    assert worker_piton.isRunning() and worker_flow.isRunning()
    assert len(win._workers) == 2

    # Sidebar: cada carpeta dice su «1 corriendo», también la que no es la
    # abierta ni está enlazada en GitHub.
    groups = {Path(g["folder"]).name: g for g in win._conversation_groups()}
    assert groups["PITON"]["running"] == {session_piton}
    assert groups["FlowSight"]["running"] == {worker_flow.session_id}
    win.conversations_panel.refresh()
    headers = [b.text() for b in win.conversations_panel.findChildren(QPushButton)]
    assert any("PITON" in t and "1 corriendo" in t for t in headers)
    assert any("FlowSight" in t and "1 corriendo" in t for t in headers)
    win.close()


def test_steer_solo_en_su_conversacion_y_detener_no_mata_la_otra(qapp, monkeypatch, tmp_path):
    piton = tmp_path / "PITON"; piton.mkdir()
    flow = tmp_path / "FlowSight"; flow.mkdir()
    win = make_window(qapp, monkeypatch, piton)
    win._start_agent("turno PITON")
    worker_piton, session_piton = FakeWorker.instances[-1], win._session_id
    win._switch_workspace(str(flow))
    win._start_agent("turno FlowSight")
    worker_flow, session_flow = FakeWorker.instances[-1], win._session_id

    # Steer viendo FlowSight: solo al turno de FlowSight.
    win._start_agent("steer para flow")
    assert worker_flow.steers == ["steer para flow"]
    assert worker_piton.steers == []

    # Volver a PITON: steer solo a PITON; Detener solo detiene PITON.
    win._resume_session(session_piton, str(piton))
    assert win._worker is worker_piton
    win._start_agent("steer para piton")
    assert worker_piton.steers == ["steer para piton"]
    assert worker_flow.steers == ["steer para flow"]
    win._stop_agent()
    assert worker_piton._cancelled and not worker_piton.isRunning()
    assert worker_flow.isRunning() and not worker_flow._cancelled

    # Y al revés: Detener en FlowSight no toca lo demás.
    win._resume_session(session_flow, str(flow))
    assert win._worker is worker_flow
    win._stop_agent()
    assert worker_flow._cancelled and not worker_flow.isRunning()
    assert win._workers == {}
    win.close()


def test_dos_conversaciones_misma_carpeta_a_la_vez_con_aviso(qapp, monkeypatch, tmp_path):
    folder = tmp_path / "PITON"; folder.mkdir()
    win = make_window(qapp, monkeypatch, folder)
    win._start_agent("primera conversación")
    first, session_first = FakeWorker.instances[-1], win._session_id
    win._new_session()
    assert win._session_id is None
    win._start_agent("segunda conversación")
    assert first.steers == []
    assert len(FakeWorker.instances) == 2
    second, session_second = FakeWorker.instances[-1], win._session_id
    assert session_second and session_second != session_first
    assert first.isRunning() and second.isRunning()
    # Guard visible: misma carpeta, escrituras serializadas / stale negado.
    assert any("misma carpeta" in t and "serializ" in t for t in system_texts(win))
    groups = win._conversation_groups()
    assert groups[0]["running"] == {session_first, session_second}
    win.conversations_panel.refresh()
    headers = [b.text() for b in win.conversations_panel.findChildren(QPushButton)]
    assert any("2 corriendo" in t for t in headers)
    win.close()


def test_running_worker_sin_sesion_no_es_ninguno(qapp, monkeypatch, tmp_path):
    folder = tmp_path / "PITON"; folder.mkdir()
    win = make_window(qapp, monkeypatch, folder)
    win._start_agent("turno")
    worker, session = FakeWorker.instances[-1], win._session_id
    # Una conversación nueva (session_id None) no tiene turno: nunca debe
    # heredar el de otra conversación/carpeta como destino de steer.
    assert win._running_worker(folder, None) is None
    assert win._running_worker(folder, "otra-sesion") is None
    assert win._running_worker(folder, session) is worker
    assert win._agent_busy(folder, None) is False
    assert win._agent_busy() is True  # global: alguien corre, para guards globales
    win.close()


def test_modo_de_otra_carpeta_no_se_bloquea_por_un_turno_ajeno(qapp, monkeypatch, tmp_path):
    piton = tmp_path / "PITON"; piton.mkdir()
    flow = tmp_path / "FlowSight"; flow.mkdir()
    win = make_window(qapp, monkeypatch, piton)
    win._start_agent("turno PITON")
    win._switch_workspace(str(flow))
    assert win.controller.mode() == "plan"
    win._set_mode("coder")
    assert win.controller.mode() == "coder"
    # En la carpeta del turno activo el modo sí se conserva hasta que termine.
    win._switch_workspace(str(piton))
    assert win.controller.mode() == "plan"
    win._set_mode("coder")
    assert win.controller.mode() == "plan"
    assert any("turno activo" in t for t in system_texts(win))
    win.close()


def test_aprobaciones_se_enrutan_a_su_conversacion_y_dicen_origen(qapp, monkeypatch, tmp_path):
    piton = tmp_path / "PITON"; piton.mkdir()
    flow = tmp_path / "FlowSight"; flow.mkdir()
    win = make_window(qapp, monkeypatch, piton)
    win._start_agent("turno PITON")
    worker_piton = FakeWorker.instances[-1]
    win._switch_workspace(str(flow))
    win._start_agent("turno FlowSight")
    worker_flow = FakeWorker.instances[-1]

    # La aprobación del turno en segundo plano (PITON) se ve estando en
    # FlowSight, dice de dónde viene y su respuesta va solo a PITON.
    win._on_approval_requested("appr-piton", "write", {"path": "a.py"},
                               "--- a/a.py\n+++ b/a.py\n", worker=worker_piton)
    card = win.chat.active_approval_card()
    origin = getattr(card, "origin_label", None)
    assert origin is not None and "PITON" in origin.text()
    card.approve_button.click()
    assert worker_piton.resolved == [("appr-piton", True)]
    assert worker_flow.resolved == []
    win.close()


def test_bash_de_otra_conversacion_no_pisa_el_permiso_de_la_otra(qapp, monkeypatch, tmp_path):
    piton = tmp_path / "PITON"; piton.mkdir()
    flow = tmp_path / "FlowSight"; flow.mkdir()
    win = make_window(qapp, monkeypatch, piton)
    win._start_agent("turno PITON")
    worker_piton = FakeWorker.instances[-1]
    win._switch_workspace(str(flow))
    win._start_agent("turno FlowSight")
    worker_flow = FakeWorker.instances[-1]
    for worker in (worker_piton, worker_flow):
        worker.approval_mode = "auto"

    seen_titles = []
    def accept_with_switch(dialog):
        seen_titles.append(dialog.windowTitle())
        toggle = dialog.findChild(QCheckBox, "bashSessionSwitch")
        assert toggle is not None
        toggle.setChecked(True)
        return QDialog.DialogCode.Accepted
    monkeypatch.setattr(QDialog, "exec", accept_with_switch)

    win._on_approval_requested("bash-piton", "bash", {"approval_kind": "bash"},
                               "comando en PITON", worker=worker_piton)
    win._on_approval_requested("bash-flow", "bash", {"approval_kind": "bash"},
                               "comando en FlowSight", worker=worker_flow)
    assert worker_piton.resolved == [("bash-piton", "conversation")]
    assert worker_flow.resolved == [("bash-flow", "conversation")]
    assert any("PITON" in t for t in seen_titles)
    assert any("FlowSight" in t for t in seen_titles)
    # El permiso «esta conversación» de cada una convive; no se pisan.
    assert (worker_piton.session_id, str(piton.resolve())) in win._bash_allow_sessions
    assert (worker_flow.session_id, str(flow.resolve())) in win._bash_allow_sessions
    win.close()


def test_core_dos_sesiones_misma_carpeta_en_paralelo(tmp_path):
    from core.agent.run import Agent, AgentContext
    from core.agent.providers import ProviderRegistry, ProviderConfig
    from core.agent.providers.base import BaseProvider, CompletionResponse
    from core.conversations import ConversationService, ConversationStore
    from core.policy import PolicyEngine
    from core.runtime import RuntimeRegistry
    from core.secret_broker import SecretBroker

    counter = {"active": 0, "max": 0}
    class SlowProvider(BaseProvider):
        async def complete(self, messages, tools=None):
            counter["active"] += 1
            counter["max"] = max(counter["max"], counter["active"])
            await asyncio.sleep(0.05)
            counter["active"] -= 1
            return CompletionResponse(content="listo", finish_reason="stop")
        async def stream(self, messages, tools=None):
            yield "x"

    store = ConversationStore(tmp_path)
    jobs = []
    for name in ("a", "b"):
        session = store.create()
        broker = SecretBroker()
        registry = ProviderRegistry(broker, config_path=tmp_path / f"config-{name}.yaml")
        registry.add("mock", "openai", "mock-model")
        provider = SlowProvider(ProviderConfig(name="mock", provider_type="openai",
            model="mock-model", endpoint="http://mock"), broker)
        registry.from_config = lambda config, p=provider: p
        registry.get_config = lambda n, model=None: ProviderConfig(
            name="mock", provider_type="openai", model="mock-model", endpoint="http://mock")
        ctx = AgentContext(provider_name="mock", model="mock-model", system_prompt="test",
                           working_dir=str(tmp_path), max_turns=3, mode="plan", session_id=session)
        agent = Agent(ctx, registry, PolicyEngine(), RuntimeRegistry(tmp_path), broker,
                      on_approval=lambda call: asyncio.sleep(0, result=True))
        jobs.append((session, ConversationService(store).run_agent(agent, f"hola {name}")))

    async def go():
        async def drain(gen):
            return [c async for c in gen]
        return await asyncio.gather(*(drain(gen) for _s, gen in jobs))
    results = asyncio.run(go())
    assert counter["max"] == 2  # de verdad a la vez, misma carpeta y misma DB
    assert all(results)
    for (session, _gen), name in zip(jobs, ("a", "b")):
        texts = [m["content"] for m in store.transcript(session)]
        assert f"hola {name}" in texts


def test_escritura_misma_carpeta_serializa_o_niega_visible(tmp_path):
    from core.ide_state import project_state, state_lock
    from core.proposals import ProposalError, ProposalService
    target = tmp_path / "a.txt"
    target.write_text("uno\n", encoding="utf-8")
    service = ProposalService(tmp_path)
    proposal = service.prepare("edit", {"path": "a.txt", "old": "uno", "new": "dos"})
    # Otro turno tiene el lock de edición de la carpeta: negación visible.
    with state_lock(project_state(tmp_path) / "workspace-edit.lock"):
        with pytest.raises(ValueError, match="otra operación"):
            service.apply(proposal)
    assert target.read_text(encoding="utf-8") == "uno\n"
    service.apply(proposal)
    assert target.read_text(encoding="utf-8") == "dos\n"
    # Propuesta preparada sobre una base que otro turno ya cambió: stale.
    stale = service.prepare("edit", {"path": "a.txt", "old": "dos", "new": "tres"})
    target.write_text("otro turno escribió\n", encoding="utf-8")
    with pytest.raises(ProposalError, match="STALE_PROPOSAL"):
        service.apply(stale)
    assert target.read_text(encoding="utf-8") == "otro turno escribió\n"


def test_paneles_de_carpeta_no_se_bloquean_por_turno_ajeno(qapp, monkeypatch, tmp_path):
    piton = tmp_path / "PITON"; piton.mkdir()
    flow = tmp_path / "FlowSight"; flow.mkdir()
    win = make_window(qapp, monkeypatch, piton)
    win._start_agent("turno PITON")
    # En la carpeta del turno, Tests/Cambios sí esperan.
    assert win.tests_panel.busy_guard() is True
    assert win.changes_panel.busy_guard() is True
    win._switch_workspace(str(flow))
    # En otra carpeta no: el turno ajeno no bloquea esta carpeta.
    assert win.tests_panel.busy_guard() is False
    assert win.changes_panel.busy_guard() is False
    # Ajustes actualiza el IDE entero: sigue global a propósito.
    assert win.settings_panel.busy_guard() is True
    win.close()
