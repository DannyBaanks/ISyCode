"""Regressions from the desktop audit, with private project fixtures."""
import json

import pytest
from PySide6.QtCore import Qt

from core.ide_state import project_state
from core.runtime.base import ExecutionResult
from ui.app import AppController
from ui.main_window import MainWindow
from ui.panels.tests import discover_project_tests


@pytest.fixture
def win(qtbot, tmp_path):
    root = tmp_path / "tienda"
    root.mkdir()
    (root / "app.py").write_text("print('tienda')")
    window = MainWindow(AppController(root))
    qtbot.addWidget(window)
    window.resize(1366, 768)
    window.show()
    return window


def test_test_verdict(win):
    panel = win.tests_panel
    for code, text, error, expected in (
        (1, "Ran 1 test in 0s\nFAILED (failures=1)", "", "Falló"),
        (5, "Ran 0 tests in 0s", "", "Sin casos"),
        (0, "no tests ran in 0.01s", "", "Sin casos"),
        (1, "", "USER_REJECTED", "Rechazado"),
        (1, "", "CANCELLED", "Cancelado"),
        (1, "", "TIMEOUT", "Tiempo agotado"),
        (0, "", "", "sin verificar"),
        (0, "1 passed in 1s", "", "1 aprobada"),
    ):
        panel._result(ExecutionResult(code == 0, stdout=text, returncode=code, error_code=error))
        assert expected in panel.last_run_label.text()
        assert "· OK" not in panel.last_run_label.text()


def test_workspace_roundtrip_with_floating_tests(win, tmp_path):
    a = win.controller.working_dir
    b = tmp_path / "agenda"
    b.mkdir()
    panel = win.tests_panel
    dialog = win.open_panel_window("Tests")
    panel.command.setText("npm run test:e2e")
    panel._result(ExecutionResult(False, stdout="F\nfallo tienda", returncode=1))
    win._on_tool_result({"tool": "read", "id": "lectura-tienda", "success": True})
    win._switch_workspace(str(b), animate=False)
    assert not panel.command.text() and not panel.output.toPlainText()
    assert not panel.sky.stars and "exit" not in panel.last_run_label.text()
    assert win.evidence_panel.receipts_tree.topLevelItemCount() == 0
    assert win.tools_panel.tree.topLevelItemCount() == 0
    win._switch_workspace(str(a), animate=False)
    assert panel.command.text() == "npm run test:e2e"
    assert "fallo tienda" in panel.output.toPlainText()
    assert win.evidence_panel.receipts_tree.topLevelItemCount() == 1
    dialog.close()


def test_receipts_from_command_store_and_live_event(win):
    page = win.evidence_panel
    directory = project_state(win.controller.working_dir) / "commands"
    directory.mkdir(parents=True, exist_ok=True)
    for number, code in enumerate((0, 1, 5)):
        request = f"{number:032x}"
        payload = dict(request=request, status="finished", returncode=code,
                       stdout="Ran 0 tests in 0.0s" if code == 5 else "", stderr="",
                       created="2026-12-28T12:00:00Z", identity={"argv": ["python3"]})
        (directory / f"{request}.json").write_text(json.dumps(payload))
    (directory / "bad.json").write_text("{")
    page.refresh_receipts()
    tree = page.receipts_tree
    assert tree.topLevelItemCount() == 3
    states = {tree.topLevelItem(i).text(2) for i in range(3)}
    assert "Falló" in states and "Sin casos" in states
    page.record_tool_receipt({"tool": "run_command", "id": "abc", "success": False,
                              "evidence": {"command": {"request": request}}})
    assert tree.topLevelItemCount() == 3
    assert "request" in tree.currentItem().data(0, Qt.ItemDataRole.UserRole)


def test_web_discovery_preserves_user_input(win):
    root = win.controller.working_dir
    (root / "package.json").write_text(json.dumps({"scripts": {"test:e2e": "playwright test"}}))
    (root / "playwright.config.ts").touch()
    win.panel_bar.show_title("Tests")
    panel = win.tests_panel
    assert panel.command.text() == "npm run test:e2e"
    panel.command.setText("npm run test:e2e -- --project mobile")
    win.panel_bar.show_title("Evidence")
    win.panel_bar.show_title("Tests")
    assert panel.command.text().endswith("--project mobile")


def test_detect_declared_suites_only(tmp_path):
    manifest = tmp_path / "package.json"
    manifest.write_text('{"scripts":{"start":"vite"}}')
    assert not discover_project_tests(tmp_path)["argv"]
    manifest.write_text('{"packageManager":"pnpm@10","scripts":{"test":"vitest","e2e":"playwright test"}}')
    info = discover_project_tests(tmp_path)
    assert info["argv"] == ["pnpm", "run", "test"]
    assert ["pnpm", "run", "e2e"] in info["choices"]
    manifest.write_text("{")
    assert not discover_project_tests(tmp_path)["argv"]
