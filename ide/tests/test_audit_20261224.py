"""What the 24 December audit found broken, one check each."""
from __future__ import annotations

from types import SimpleNamespace

import core.zigcore as zigcore
from core.malbolgato_states import state_for
from core.recommendations import split_recommendations
from ui.cat import pose_for


def test_malbolgato_tells_the_failure_and_the_question_before_the_tool():
    assert state_for("approval", "isycode_mcp_execute")[0] == "ask"
    assert state_for("error", "grep")[0] == "error"
    assert state_for("tool", "decide")[0] == "sit"  # "ci" is not inside "decide"
    assert state_for("tool", "isycode_github_ci")[1] == "CI"
    assert state_for("tool", "grep")[1] == "ZiGrep"
    assert state_for("tool", "isycode_see_image")[1] == "FlowSight"
    assert state_for("tool", "isycode_git_status")[1] == "Git"
    assert pose_for("tool", "write") == "type" and pose_for("provider_wait") == "think"
    assert pose_for("retrying") == "sit" and pose_for("approval", "run_command") == "ask"


def test_gzip_zgrep_is_not_ours(monkeypatch):
    answers = {"/usr/bin/zgrep": "zgrep (gzip) 1.13\n", "/opt/zigrep": "zgrep 0.7.0\n"}
    monkeypatch.setattr(zigcore.subprocess, "run",
                        lambda argv, **_: SimpleNamespace(returncode=0, stdout=answers[argv[0]]))
    monkeypatch.delenv("ISYCODE_ZGREP", raising=False)
    for found, expected in (({"zgrep": "/usr/bin/zgrep"}, None),
                            ({"zgrep": "/usr/bin/zgrep", "zigrep": "/opt/zigrep"}, "/opt/zigrep")):
        monkeypatch.setattr(zigcore, "_cache", {})
        monkeypatch.setattr(zigcore.shutil, "which", found.get)
        assert zigcore.find_zgrep() == expected


def test_half_written_suggestions_are_not_shown():
    assert split_recommendations('Listo.\n<!--isycode-next:["uno", "d') == ("Listo.", [])
    assert split_recommendations("Listo.\n<!--") == ("Listo.", [])
    assert split_recommendations("usa <!-- nota") == ("usa <!-- nota", [])


def test_copy_link_copies_and_only_web_links_open(qapp, monkeypatch):
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QGuiApplication
    from ui.panels import chat
    opened = []
    monkeypatch.setattr(chat.QDesktopServices, "openUrl", lambda url: opened.append(url.scheme()))
    browser = chat.AutoTextBrowser()
    assert not browser.openLinks() and not browser.openExternalLinks()
    browser._on_anchor(QUrl(chat._code_copy_href("print(1)")))
    assert QGuiApplication.clipboard().text() == "print(1)" and opened == []
    for link in ("https://example.invalid", "file:///etc/passwd", "ssh://x"):
        browser._on_anchor(QUrl(link))
    assert opened == ["https"]
    browser.deleteLater()


def test_model_sheet_keeps_undefined_as_undefined(qapp, tmp_path, monkeypatch):
    from core.model_profiles import ModelProfileStore
    from ui.panels.modelo import ModeloPanel
    controller = SimpleNamespace(providers=lambda: {"SPUR": {"model": "spur-glm-5-3"}, "Adaption": {"model": "qwen4-35b-a3b"}})
    panel = ModeloPanel(controller)
    panel.store = ModelProfileStore(tmp_path / "fichas.json")
    panel.show_model("SPUR", "spur-glm-5-3")
    panel.inputs["temperature"].setText("0,3")
    panel._save_manual()
    assert set(panel.store.get("SPUR", "spur-glm-5-3")) == {"temperature"}  # nothing else was decided
    panel.inputs["temperature"].setText("")
    panel._save_manual()
    assert panel.store.get("SPUR", "spur-glm-5-3") == {}
    panel.inputs["max_tokens"].setText("muchos")
    panel._save_manual()
    assert "escribe un número" in panel.status.text()
    panel.show_model("Adaption", "qwen4-35b-a3b")  # what is being typed is not thrown away
    assert panel.model_edit.text() == "spur-glm-5-3"
    panel.deleteLater()


def test_systems_are_asked_off_the_window(qapp, qtbot, monkeypatch):
    import threading
    from core.systems_registry import CATALOG, SystemState
    from ui.panels import systems
    where = []
    monkeypatch.setattr(systems, "probe_all", lambda: where.append(threading.current_thread()) or
                        [SystemState(CATALOG[0], "disponible", "responde")])
    panel = systems.SystemsPanel(None)
    qtbot.addWidget(panel)
    panel.show()
    qtbot.waitUntil(lambda: bool(panel.states), timeout=3000)
    assert where[0] is not threading.main_thread() and panel.refresh_button.isEnabled()
    panel.set_activity("tool", "grep")
    assert "ZiGrep" in panel.cat_label.text()


def test_a_connection_saved_with_a_model_of_another_provider_starts_on_one_that_exists(qapp, tmp_path):
    from ui.app import AppController
    from ui.main_window import MainWindow
    project = tmp_path / "proyecto"
    project.mkdir()
    controller = AppController(project)
    controller.provider_registry.add("SPUR", "openai-compatible", "deepseek-v4.1-flash-1017", endpoint="https://ai.spuric.com/v1")
    window = MainWindow(controller)
    window._refresh_provider_models()
    window.provider_combo.setCurrentIndex(window.provider_combo.findData("SPUR"))
    offered = ["hari-rlm", "spur-auto", "spur-glm-5-3"]
    window._on_models_discovered("SPUR", offered)
    assert window.model_combo.currentText() == "spur-glm-5-3"
    window.model_combo.setCurrentText("spur-auto")
    window._on_models_discovered("SPUR", offered)
    assert window.model_combo.currentText() == "spur-auto"  # what the person picks stays
    window.close()
    window.deleteLater()
