"""Explicit project test commands through common isolated host authority."""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QComboBox, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit,
                               QPushButton, QVBoxLayout, QWidget)
from core.runtime.base import ToolCall
from .. import theme
from ..run_results import verdict
from ..thread import HostToolWorker
from ..approval_dialog import request_decision
from ..constellation import Constellation
from ..widgets import format_command, mono_font, parse_command


def discover_project_tests(working_dir) -> dict:
    root = Path(working_dir)
    info = _local_tests(root)
    if not root.is_dir():
        return info
    web = _web_tests(root)
    if info["argv"] and web["argv"]:
        info["choices"] = [info["argv"], *web["choices"]]
        info["detail"] += " · " + web["detail"]
    return info if info["argv"] else web


def _local_tests(root: Path) -> dict:
    """Detect test framework and candidate test files without running code."""
    if not root.is_dir():
        return {"framework": "none", "count": 0, "argv": [], "detail": "Carpeta no disponible."}
    skip = {".git", ".venv", "venv", "node_modules", "__pycache__", "dist", "build", "target"}
    py_tests = []
    for sub in (root / "tests", root / "test", root):
        if not sub.is_dir():
            continue
        try:
            for item in sub.iterdir():
                if item.name in skip:
                    continue
                if item.is_file() and (item.name.startswith("test_") or item.name.endswith("_test.py")) and item.suffix == ".py":
                    py_tests.append(item.name)
        except OSError:
            continue
        if py_tests and sub != root:
            break
    if py_tests:
        has_pytest = (root / "pytest.ini").exists() or (root / "pyproject.toml").exists() or (root / "conftest.py").exists() or (root / "tests" / "conftest.py").exists()
        if has_pytest:
            return {"framework": "pytest", "count": len(py_tests), "argv": ["python3", "-m", "pytest", "-q"],
                    "detail": f"pytest detectado · {len(py_tests)} archivo(s) de prueba ({', '.join(sorted(py_tests)[:4])})"}
        return {"framework": "unittest", "count": len(py_tests), "argv": ["python3", "-B", "-m", "unittest", "discover", "-v"],
                "detail": f"unittest detectado · {len(py_tests)} archivo(s) de prueba ({', '.join(sorted(py_tests)[:4])})"}
    if (root / "build.zig").is_file():
        return {"framework": "zig", "count": 1, "argv": ["zig", "build", "test"],
                "detail": "Proyecto Zig detectado (build.zig) · comando sugerido: zig build test"}
    if (root / "Cargo.toml").is_file():
        return {"framework": "cargo", "count": 1, "argv": ["cargo", "test"],
                "detail": "Proyecto Rust detectado (Cargo.toml) · comando sugerido: cargo test"}
    return {"framework": "none", "count": 0, "argv": [], "detail": ""}


def _web_tests(root: Path) -> dict:
    manifest = root / "package.json"
    if manifest.is_file() and not manifest.is_symlink():
        try:
            if manifest.stat().st_size > 2_000_000:
                raise ValueError()
            package = json.loads(manifest.read_bytes())
            if not isinstance(package, dict):
                raise ValueError()
        except (ValueError, OSError, RecursionError):
            return {"framework": "none", "count": 0, "argv": [], "detail": "No se pudo leer package.json."}
        manager = str(package.get("packageManager", "")).split("@")[0]
        if manager not in ("npm", "pnpm", "yarn", "bun"):
            manager = next((name for lock, name in (("pnpm-lock.yaml", "pnpm"), ("yarn.lock", "yarn"),
                            ("bun.lock", "bun"), ("bun.lockb", "bun")) if (root / lock).is_file()), "npm")
        scripts = package.get("scripts")
        scripts = scripts if isinstance(scripts, dict) else {}
        names = [key for key, value in scripts.items()
                 if isinstance(value, str) and value.strip() and re.fullmatch(r"[\w][\w:.-]*", key)
                 and (re.fullmatch(r"(test|e2e|playwright)([:.-].+)?", key) or "playwright test" in value)]
        names.sort(key=lambda key: key != "test")
        choices = [[manager, "run", key] for key in names]
        playwright = any("playwright" in scripts[k] for k in names) or any(root.glob("playwright.config.*"))
        label = "Playwright" if playwright else "Node"
        detail = f"{label} · {manager} · {len(names)} scripts de prueba" if choices else f"{label} · sin script de pruebas declarado"
        return {"framework": manager, "count": len(names), "argv": choices[0] if choices else [],
                "choices": choices, "detail": detail}
    return {"framework": "none", "count": 0, "argv": [],
            "detail": "Sin pruebas detectadas. Introduce un comando o pide al agente que prepare una prueba."}


class TestsPanel(QWidget):
    result_ready = Signal(object)
    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.controller = controller
        self._worker = None
        self._root = None
        self._history = {}
        self._suggestion = ""
        self.busy_guard = lambda: False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        row = QHBoxLayout()
        self.discovery_label = QLabel("")
        self.discovery_label.setTextFormat(Qt.TextFormat.PlainText)
        self.discovery_label.setWordWrap(True)
        theme.set_role(self.discovery_label, "secondary")
        row.addWidget(self.discovery_label, 1)

        self.run_button = QPushButton("Revisar y ejecutar")
        self.run_button.setProperty("variant", "primary")
        self.run_button.setToolTip("Ejecuta la suite de pruebas del proyecto en copia aislada")
        self.run_button.clicked.connect(self.run)

        self.discover_button = QPushButton("Detectar pruebas")
        self.discover_button.clicked.connect(self.refresh_discovery)
        row.addWidget(self.discover_button)

        self.stop_button = QPushButton("Detener")
        self.stop_button.setProperty("variant", "danger")
        self.stop_button.setEnabled(False)
        self.stop_button.setVisible(False)
        self.stop_button.clicked.connect(self.cancel)
        row.addWidget(self.stop_button)
        row.addWidget(self.run_button)

        self.help_button = QPushButton("?")
        self.help_button.setObjectName("helpButton")
        self.help_button.setToolTip(
            "Tests: Descubre y ejecuta la suite de pruebas del proyecto en copia aislada,\n"
            "mostrando la salida estándar, error, exit code y fecha de la última ejecución."
        )
        row.addWidget(self.help_button)
        layout.addLayout(row)

        cmd_row = QHBoxLayout()
        cmd_label = QLabel("Comando")
        theme.set_role(cmd_label, "secondary")
        cmd_row.addWidget(cmd_label)
        self.suites = QComboBox()
        self.suites.setMaximumWidth(220)
        self.suites.setAccessibleName("Comandos de prueba detectados")
        self.suites.activated.connect(lambda i: self.command.setText(self.suites.itemText(i)))
        cmd_row.addWidget(self.suites)
        self.command = QLineEdit()
        self.command.setFont(mono_font(11))
        self.command.setPlaceholderText("por ejemplo: python3 -m unittest discover -v")
        self.command.returnPressed.connect(self.run)
        self.command.textEdited.connect(lambda text: self.suites.setCurrentIndex(self.suites.findText(text)))
        cmd_row.addWidget(self.command, 1)
        layout.addLayout(cmd_row)
        hint = QLabel("Se ejecuta en una copia aislada con las herramientas del sistema (sin venv, node_modules ni credenciales).")
        hint.setWordWrap(True)
        theme.set_role(hint, "muted")
        layout.addWidget(hint)
        self.last_run_label = QLabel()
        self.last_run_label.setTextFormat(Qt.TextFormat.PlainText)
        self.last_run_label.setWordWrap(True)
        theme.set_role(self.last_run_label, "muted")
        layout.addWidget(self.last_run_label)

        self.sky = Constellation()
        layout.addWidget(self.sky)
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setFont(mono_font(11))
        layout.addWidget(self.output, stretch=1)
        self.refresh_discovery()

    def refresh_discovery(self) -> None:
        root = self.controller.working_dir.resolve()
        changed = root != self._root
        if changed and self._root is not None:
            self._history[self._root] = (self.command.text(), self.last_run_label.text(),
                                         self.output.toPlainText(), self._suggestion)
            if len(self._history) > 12:
                self._history.pop(next(iter(self._history)))
        self._root = root
        info = discover_project_tests(root)
        self.discovery_label.setText(f"{root.name}: {info['detail']}")
        choices = info.get("choices", [])
        self.suites.clear()
        self.suites.addItems([format_command(argv) for argv in choices])
        self.suites.setVisible(len(choices) > 1)
        if changed:
            draft, stamp, output, self._suggestion = self._history.pop(
                root, ("", "Última ejecución: ninguna en esta sesión", "", ""))
            self.command.setText(draft)
            self.last_run_label.setText(stamp)
            self.output.setPlainText(output)
            self.sky.show_results(output)
        suggestion = format_command(info["argv"])
        if self.command.text() == self._suggestion:
            self.command.setText(suggestion)
        self._suggestion = suggestion
        self.suites.setCurrentIndex(self.suites.findText(self.command.text()))
        self.output.setPlaceholderText(
            f"Proyecto: {self.controller.working_dir}\n"
            f"Detección: {info['detail']}\n"
            f"Comando listo: {self.command.text()}\n\n"
            "Pulsa «Revisar y ejecutar» para correr la suite en copia aislada."
        )

    def run(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        if self.busy_guard():
            self.output.appendPlainText("Espera a que termine el agente o la operación Git antes de ejecutar pruebas.")
            return
        try:
            argv = parse_command(self.command.text())
            if not argv:
                raise ValueError()
        except ValueError:
            self.output.appendPlainText("Introduce un comando, por ejemplo: python3 -m pytest -q")
            return
        self.output.clear()
        self.last_run_label.setText("Ejecutando…")
        self.sky.begin()
        self.run_button.setEnabled(False)
        service, mode = self.controller.tool_execution, self.controller.mode()
        async def operation(approve):
            return await service.execute(ToolCall("run_command", {"argv": argv, "timeout": 120}, uuid.uuid4().hex),
                                         mode=mode, actor="HOST", approve=approve)
        worker = HostToolWorker(operation, parent=self)
        self._worker = worker
        worker.approval_requested.connect(self._approve)
        worker.root = self._root
        worker.ready.connect(self._result)
        worker.failed.connect(self._failed)
        worker.finished.connect(lambda w=worker: self._finished(w))
        self.stop_button.setEnabled(True)
        self.stop_button.setVisible(True)
        worker.start()

    def _approve(self, identifier, tool_name, arguments, diff):
        worker = self._worker
        if worker is not None and worker.isRunning():
            answer = request_decision(self, tool_name, arguments, diff)
            worker.resolve_approval(identifier, answer)

    def _current_run(self):
        sender = self.sender()
        return not isinstance(sender, HostToolWorker) or (
            sender is self._worker and sender.root == self.controller.working_dir.resolve())

    def _failed(self, message):
        if self._current_run():
            self.last_run_label.setText("Error de ejecución")
            self.output.appendPlainText(message)

    def _result(self, result):
        if not self._current_run():
            return
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        output = (result.stdout or "") + "\n" + (result.stderr or "")
        status = verdict(result.returncode, output, error=result.error_code, success=result.success)
        self.last_run_label.setText(f"{status} · exit {result.returncode} · {stamp}")
        self.sky.show_results(output)
        self.output.appendPlainText(result.stdout)
        self.output.appendPlainText(result.stderr)
        self.output.appendPlainText(f"\nResultado ({stamp}): exit {result.returncode} · {status}")
        self.output.appendPlainText("Consulta la salida y el número de pruebas descubiertas; exit 0 por sí solo no demuestra corrección.")
        self.result_ready.emit(result)

    def cancel(self):
        if self._worker is not None:
            self._worker.cancel()
            self.last_run_label.setText("Cancelado")
        self.output.appendPlainText("Cancelación solicitada.")

    def _finished(self, worker) -> None:
        if self._worker is worker:
            self._worker = None
            if self.sky.running:  # it ended without a result
                self.sky.show_results("")
            self.run_button.setEnabled(True)
            self.stop_button.setEnabled(False)
            self.stop_button.setVisible(False)
        worker.deleteLater()
