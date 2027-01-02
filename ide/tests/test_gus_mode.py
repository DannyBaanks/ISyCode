"""GUS across Qt, HTTP, the actual child loop and two distinct model endpoints."""
import json
from dataclasses import replace
import pytest

from core.gus import parse_plan, task_rows
from core.mobile_api import folder_id, chat_id
from tests.test_mobile_link import pair
from tests.test_mobile_desk import desk
from tests.test_subagentes_reales import FakeProvider, WRITE


@pytest.mark.parametrize("raw", ['{"tareas":[]}', '{}', '{"tareas":["a","A"]}',
                                  '{"tareas":["go"],"modelo":"other"}', '{"tareas":[{"tarea":"x"}]}',
                                  '{"tareas":["1","2","3","4"]}'])
def test_no_model_or_invalid_tasks_from_coordinator(raw):
    with pytest.raises(ValueError):
        parse_plan(raw)


@pytest.fixture
def team(desk, monkeypatch):
    window, link, session, ask, one, two = desk
    calls = []
    def script(child, step):
        calls.append(child)
        if child:
            return 0, WRITE if not step else "Entrega con evidencia"
        if len(calls) == 1:
            return 0, json.dumps({"tareas":["prepara la entrega", "compara las versiones"]})
        return 0, "La primera parte quedó lista y la segunda se rechazó."
    parent, delegate = FakeProvider(script), FakeProvider(script)
    registry = window.controller.provider_registry
    base = registry.get_config("mock")
    def config(name, model=None):
        return replace(base, name=name, model=model or base.model,
                       endpoint=delegate.url if name == "equipo" else parent.url)
    monkeypatch.setattr(registry, "get_config", config)
    monkeypatch.setattr(window.controller, "providers", lambda: {
        "mock":{"provider":"openai-compatible", "model":"mock-model"},
        "equipo":{"provider":"openai-compatible","model":"dev/v2"}})
    window._discovered_models["equipo"] = ["dev/v2","dev/v3"]
    yield window, link, session, ask, one, two, parent, delegate
    for worker in list(window._workers.values()):
        worker.cancel()
        worker.wait(3000)
    parent.server.shutdown()
    delegate.server.shutdown()


def test_choose_on_phone_and_deny_second_on_desktop(team, qtbot):
    window, link, session, ask, one, two, parent, delegate = team
    phone = pair(link)
    other = pair(link, "chat", str(two), "other")
    path = "folder/" + folder_id(one) + "/gus"
    window.gus_switch.click()
    assert window.ui_preferences.load()["gus"]
    window._set_permissions("auto")
    window._start_agent("implementar y revisar")
    qtbot.waitUntil(lambda: bool(window._waiting_approvals), timeout=10000)
    key = next(iter(window._waiting_approvals))
    entry = window._waiting_approvals[key]
    assert entry[2]["approval_kind"] == "gus_model"
    assert not entry[4].approve_button.isEnabled()
    assert window.panel_bar.side.current == "Tareas"
    assert delegate.children == 0 and parent.children == 0
    assert ask(phone.get, path)["tasks"][0]["status"] == "waiting"
    choice = {"approve": True,"provider":"equipo","model":"dev/v3"}
    endpoint = "approval/" + key
    assert ask(other.call,"GET",path)[0] == 403
    assert ask(other.call,"POST",endpoint,choice)[0] == 410
    assert ask(phone.call,"POST",endpoint,{"approve":True})[0] == 422
    assert ask(phone.call,"POST",endpoint,dict(choice,provider="mock"))[0] == 422
    assert not window.controller.subagent_manager.list()
    ask(phone.post, endpoint, choice)
    assert ask(phone.call,"POST",endpoint,choice)[0] == 410
    qtbot.waitUntil(lambda: len(window._waiting_approvals) == 2, timeout=15000)
    assert not (one/"nuevo.txt").exists()
    for _, _, args, _, card in list(window._waiting_approvals.values()):
        if args["approval_kind"] == "gus_model":
            card.reject_button.click()
        else:
            card.approve_button.click()
    qtbot.waitUntil(lambda: not window._workers, timeout=15000)
    assert (one/"nuevo.txt").read_text() == "hola\n"
    assert parent.children == 0 and delegate.children == 2
    assert delegate.model_ids == ["dev/v3", "dev/v3"]
    assert parent.model_ids == ["mock-model", "mock-model"]
    assert "Informes del equipo" not in str(window.controller.conversations.turn_wires(session))
    rows = ask(phone.get,path)["tasks"]
    assert {r["status"] for r in rows} == {"done","rejected"}
    done = next(r for r in rows if r["status"]=="done")
    assert (done["provider"], done["model"], done["result"]) == ("equipo","dev/v3","Entrega con evidencia")
    assert "segunda se rechazó" in window.controller.conversations.transcript(session)[-1]["content"]


def test_choose_on_pc_cancel_from_phone(team, qtbot):
    window, link, session, ask, one, _, parent, delegate = team
    phone = pair(link)
    chat = chat_id(one, session)
    ask(phone.post, "gus/"+chat+"/send", {"text":"haz dos tareas"})
    qtbot.waitUntil(lambda: bool(window._waiting_approvals),timeout=10000)
    card = next(iter(window._waiting_approvals.values()))[4]
    picker = card.model_choice
    picker.provider.setCurrentText("equipo")
    assert not card.approve_button.isEnabled()
    picker.model.setCurrentText("dev/v2")
    picker.provider.setCurrentText("mock")
    assert not card.approve_button.isEnabled()
    picker.provider.setCurrentText("equipo")
    picker.model.setCurrentText("dev/v3")
    assert card.approve_button.isEnabled()
    card.approve_button.click()
    qtbot.waitUntil(lambda: delegate.children == 1,timeout=15000)
    ask(phone.post, "chat/"+chat+"/stop")
    qtbot.waitUntil(lambda: not window._workers, timeout=10000)
    assert not (one/"nuevo.txt").exists()
    assert not window._waiting_approvals
    assert {r["status"] for r in task_rows(window.controller.conversations)} == {"cancelled"}
