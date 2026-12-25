"""Conversations as branches, free navigation data, and steer mid-turn."""
import asyncio, os, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core.agent.run import Agent, AgentContext
from core.agent.providers import ProviderRegistry, ProviderConfig
from core.agent.providers.base import BaseProvider, CompletionResponse
from core.conversations import ConversationService, ConversationStore
from core.policy import PolicyEngine
from core.runtime import RuntimeRegistry
from core.secret_broker import SecretBroker


class SteerProvider(BaseProvider):
    def __init__(self, config, broker, agent_box, delay=0.0):
        super().__init__(config, broker)
        self.calls = 0; self.agent_box = agent_box; self.delay = delay; self.seen = []
    async def complete(self, messages, tools=None):
        self.calls += 1
        self.seen.append([m.get("content") for m in messages])
        if self.delay: await asyncio.sleep(self.delay)
        if self.calls == 1:
            self.agent_box["agent"].queue_steer("mejor en azul")
            return CompletionResponse(content="primera", finish_reason="stop")
        return CompletionResponse(content="con steer", finish_reason="stop")
    async def stream(self, messages, tools=None):
        yield "x"


def make_agent(tmp, session, delay=0.0):
    broker = SecretBroker()
    registry = ProviderRegistry(broker, config_path=tmp / "config.yaml")
    registry.add("mock", "openai", "mock-model")
    box = {}
    provider = SteerProvider(ProviderConfig(name="mock", provider_type="openai",
        model="mock-model", endpoint="http://mock"), broker, box, delay)
    registry.from_config = lambda config: provider
    registry.get_config = lambda name, model=None: ProviderConfig(
        name="mock", provider_type="openai", model="mock-model", endpoint="http://mock")
    ctx = AgentContext(provider_name="mock", model="mock-model", system_prompt="test",
                       working_dir=str(tmp), max_turns=5, mode="coder", session_id=session)
    agent = Agent(ctx, registry, PolicyEngine(), RuntimeRegistry(tmp), broker,
                  on_approval=lambda call: asyncio.sleep(0, result=True))
    box["agent"] = agent
    return agent, provider


def test_steer_applies_next_step_and_persists_in_order(tmp_path):
    store = ConversationStore(tmp_path)
    session = store.create(branch="fix/x", pr_number=197, pr_state="OPEN")
    agent, provider = make_agent(tmp_path, session)
    async def go():
        return [c async for c in ConversationService(store).run_agent(agent, "hazlo")]
    chunks = asyncio.run(go())
    assert provider.calls == 2
    assert "mejor en azul" in provider.seen[1]
    transcript = [(m["role"], m["content"]) for m in store.transcript(session)]
    assert ("user", "mejor en azul") in transcript
    assert any(e["payload"]["type"] == "user_steer" for e in store.events(session))
    row = store.list()[0]
    assert row["branch"] == "fix/x" and row["pr_number"] == 197


def test_two_conversations_run_in_parallel(tmp_path):
    async def go():
        jobs = []
        for name in ("a", "b"):
            folder = tmp_path / name; folder.mkdir()
            store = ConversationStore(folder)
            session = store.create()
            agent, _ = make_agent(folder, session, delay=0.05)
            jobs.append(ConversationService(store).run_agent(agent, f"hola {name}"))
        async def drain(gen): return [c async for c in gen]
        return await asyncio.gather(*(drain(j) for j in jobs))
    results = asyncio.run(go())
    assert len(results) == 2 and all(results)


def test_leftover_steer_queued_for_next_turn(tmp_path):
    store = ConversationStore(tmp_path)
    session = store.create()
    store.queue_message(session, "para luego")
    history = store.wire_history(session, "openai")
    assert {"role": "user", "content": "para luego"} in history


def test_branch_panel_groups_and_pr_chip(tmp_path):
    from PySide6.QtWidgets import QApplication, QPushButton
    app = QApplication.instance() or QApplication([])
    from ui.app import AppController
    from ui.panels.conversations import ConversationsPanel
    panel = ConversationsPanel(AppController(tmp_path))
    panel.groups_provider = lambda: [
        {"folder": "/repos/ISyCode", "label": "ISyCode", "current": True,
         "running": {"s1"}, "sessions": [
            {"id": "s1", "title": "Arregla CI", "updated": "2026-12-24T18:00", "provider": "UTIM",
             "model": "deepseek", "branch": "fix/pr195", "pr_number": 197, "pr_state": "OPEN"},
            {"id": "s2", "title": "Hola", "updated": "2026-12-24T17:00", "provider": "UTIM",
             "model": "deepseek", "branch": "", "pr_number": None, "pr_state": ""}]},
        {"folder": "/repos/WINS", "label": "WINS", "current": False, "running": set(), "sessions": []}]
    panel.set_current("s1", "/repos/ISyCode")
    texts = [b.text() for b in panel.findChildren(QPushButton)]
    assert any("ISyCode" in t and "1 corriendo" in t for t in texts)
    assert any("PR #197" in t for t in texts)
    assert sum("PR #" in t for t in texts) == 1  # no invented chip
    panel.resize(300, 500); panel.show(); app.processEvents()
    pix = panel.grab()
    out = Path.home() / "Pictures/isycode-pr195/conversaciones-branch.png"
    out.parent.mkdir(parents=True, exist_ok=True); pix.save(str(out))
    assert out.exists()
