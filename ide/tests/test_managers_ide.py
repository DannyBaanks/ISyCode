"""Managers MCP/skills/hooks/memoria: acotados, sin secretos, con recibo."""
import json
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core.managers import (active_skill_guidance, list_hooks, list_memory,
                           list_skills, mcp_denied, read_memory, redact,
                           run_hook, sanitized_mcp_target, save_memory,
                           set_hook_enabled, set_mcp_permission,
                           set_skill_active, verify_receipts, receipts_path)
from core.tres_docs import compose_system_prompt

import pytest
from types import SimpleNamespace


def _set_hook_command(ws, command):
    path = ws / ".isycode" / "hooks.json"
    data = json.loads(path.read_text())
    data["hooks"]["PreToolUse"][0]["hooks"][0]["command"] = command
    path.write_text(json.dumps(data))


@pytest.mark.parametrize("command", [
    "printf " + "x" * 500 + "; printf hidden",
    "printf token=abc123",
])
def test_hook_rechaza_comando_redactado_o_truncado(tmp_path, monkeypatch, command):
    from core import managers
    ws = _workspace(tmp_path)
    home = tmp_path / "home"; home.mkdir()
    _set_hook_command(ws, command)
    row = list_hooks(ws, home=home)[0]
    assert row["command"] != row["raw_command"]
    calls = []
    monkeypatch.setattr(managers.subprocess, "run", lambda *a, **k: calls.append((a, k)))
    with pytest.raises(ValueError, match="comando no ejecutable"):
        run_hook(ws, row["id"], home=home)
    assert calls == []
    assert not receipts_path(ws).exists()


def test_hook_ejecuta_exactamente_comando_no_redactado(tmp_path, monkeypatch):
    from core import managers
    ws = _workspace(tmp_path)
    home = tmp_path / "home"; home.mkdir()
    row = list_hooks(ws, home=home)[0]
    calls = []
    def fake_run(args, **kwargs):
        calls.append((args, kwargs))
        return SimpleNamespace(returncode=0, stdout="ok", stderr="")
    monkeypatch.setattr(managers.subprocess, "run", fake_run)
    assert run_hook(ws, row["id"], home=home)["ok"]
    assert calls[0][0] == ["/bin/bash", "-lc", row["command"]]
    assert verify_receipts(receipts_path(ws))[0]


def test_dialogo_hook_usa_texto_plano_y_comando_exacto(monkeypatch):
    pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QMessageBox
    from ui.panels import isymcp
    seen = {}
    class Dialog:
        def __init__(self, parent): pass
        def setWindowTitle(self, value): pass
        def setTextFormat(self, value): seen["format"] = value
        def setText(self, value): seen["text"] = value
        def setStandardButtons(self, value): pass
        def setDefaultButton(self, value): seen["default"] = value
        def exec(self): return QMessageBox.StandardButton.Cancel
    class Panel:
        def _selected_hook(self):
            return {"enabled": True, "event": "test", "matcher": "*", "command": "printf '<b>literal</b>'", "raw_command": "printf '<b>literal</b>'"}
    monkeypatch.setattr(isymcp, "QMessageBox", Dialog)
    Dialog.StandardButton = QMessageBox.StandardButton
    isymcp.ISyMCPControlPanel._run_hook(Panel())
    assert seen["format"] == Qt.TextFormat.PlainText
    assert "printf '<b>literal</b>'" in seen["text"]
    assert seen["default"] == QMessageBox.StandardButton.Cancel


def test_dialogo_rechaza_redactado_sin_mostrar_secreto(monkeypatch):
    pytest.importorskip("PySide6.QtWidgets")
    from ui.panels import isymcp
    seen = []
    class Panel:
        hook_preview = SimpleNamespace(setPlainText=seen.append)
        def _selected_hook(self):
            return {"enabled": True, "command": "printf token=[redactado]", "raw_command": "printf token=abc123"}
    def unexpected(*args, **kwargs):
        raise AssertionError("no debe pedir aprobación ni ejecutar")
    monkeypatch.setattr(isymcp, "QMessageBox", unexpected)
    monkeypatch.setattr(isymcp, "ask", unexpected)
    isymcp.ISyMCPControlPanel._run_hook(Panel())
    assert len(seen) == 1 and "no ejecutable" in seen[0]
    assert "abc123" not in seen[0]


def _workspace(tmp_path):
    ws = tmp_path / "ws"; ws.mkdir()
    skill = ws / ".agents" / "skills" / "demo"; skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: demo\ndescription: Demo skill\n---\n# Demo\nUsa evidencia. token=abc123\n")
    hooks = ws / ".isycode"; hooks.mkdir()
    (hooks / "hooks.json").write_text(json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "printf hola"}]}]}}))
    memory = ws / "docs" / "agent" / "memory"; memory.mkdir(parents=True)
    (memory / "nota.md").write_text("# Nota\nclave del proyecto: evidencia primero\n")
    return ws


def test_redact_y_target_mcp_sin_secretos():
    assert "abc123" not in redact("token=abc123 Bearer abcdefgh123456")
    target = sanitized_mcp_target({"command": "srv", "args": ["--token=abc123"], "env": {"API_KEY": "abc123"}})
    assert "abc123" not in target and "API_KEY" not in target


def test_skill_activa_entra_al_prompt_y_recibo(tmp_path):
    ws = _workspace(tmp_path); home = tmp_path / "home"; home.mkdir()
    rows = list_skills(ws, home=home)
    assert rows[0]["slug"] == "demo" and not rows[0]["active"]
    set_skill_active(ws, "demo", True, home=home)
    guidance = active_skill_guidance(ws, home=home)
    assert "Skill: demo" in guidance and "abc123" not in guidance
    assert "Skill: demo" in compose_system_prompt(ws)
    ok, count, _ = verify_receipts(receipts_path(ws))
    assert ok and count == 1


def test_mcp_permission_deny(tmp_path):
    ws = _workspace(tmp_path)
    assert not mcp_denied(ws, "srv")
    set_mcp_permission(ws, "srv", "deny")
    assert mcp_denied(ws, "srv") and not mcp_denied(ws, "otro")


def test_hooks_listar_desactivar_y_ejecutar_aprobado(tmp_path):
    ws = _workspace(tmp_path); home = tmp_path / "home"; home.mkdir()
    hooks = list_hooks(ws, home=home)
    assert len(hooks) == 1 and hooks[0]["event"] == "PreToolUse" and hooks[0]["enabled"]
    result = run_hook(ws, hooks[0]["id"], home=home)
    assert result["ok"] and result["stdout"] == "hola"
    set_hook_enabled(ws, hooks[0]["id"], False, home=home)
    assert not list_hooks(ws, home=home)[0]["enabled"]
    try:
        run_hook(ws, hooks[0]["id"], home=home)
        raise AssertionError("hook desactivado ejecutado")
    except ValueError:
        pass


def test_memoria_buscar_editar_acotado_y_conflicto(tmp_path):
    ws = _workspace(tmp_path); home = tmp_path / "home"; home.mkdir()
    rows = list_memory(ws, "evidencia", home=home)
    assert len(rows) == 1 and rows[0]["name"] == "nota.md"
    loaded = read_memory(ws, rows[0]["path"], home=home)
    saved = save_memory(ws, rows[0]["path"], "# Nota\nactualizada\n", loaded["sha256"], home=home)
    assert saved["receipt"]["hash"]
    try:
        save_memory(ws, rows[0]["path"], "otra", loaded["sha256"], home=home)
        raise AssertionError("conflicto no detectado")
    except ValueError:
        pass
    outside = tmp_path / "fuera.md"; outside.write_text("x")
    try:
        read_memory(ws, outside, home=home)
        raise AssertionError("fuera de raiz leido")
    except ValueError:
        pass
    current = read_memory(ws, rows[0]["path"], home=home)
    try:
        save_memory(ws, rows[0]["path"], "token=abc123", current["sha256"], home=home)
        raise AssertionError("secreto guardado")
    except ValueError:
        pass


def test_panel_managers_tabs_y_slash(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    ws = _workspace(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir(exist_ok=True)
    from ui.app import AppController
    from ui.main_window import MainWindow
    win = MainWindow(AppController(str(ws)))
    panel = win.isymcp_panel
    assert [panel.tabs.tabText(i) for i in range(panel.tabs.count())] == [
        "Servidores MCP", "Skills", "Hooks", "Memoria", "Conectores"]
    assert panel.skills_table.rowCount() >= 1
    assert panel.hooks_table.rowCount() == 1
    assert panel.memory_table.rowCount() == 1
    registry = win._refresh_command_registry()
    for slash in ("mcp", "skills", "hooks", "memoria", "memory"):
        assert slash in registry.names(), slash
    panel.select_tab("hooks")
    assert panel.tabs.currentIndex() == 2
    panel.select_tab("memoria")
    assert panel.tabs.currentIndex() == 3
    win.close(); app.processEvents()
