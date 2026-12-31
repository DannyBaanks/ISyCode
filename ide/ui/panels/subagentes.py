"""Panel Subagentes: selección GUI + tarjetas de hijos en vivo.

Avanzado→Subagentes. Lanzar desde aquí es acto humano explícito; el hijo
corre con aprobaciones denegadas (lee/busca, no escribe ni ejecuta sin
tarjeta del padre agente). Los lanzados por el agente piden tarjeta cada
vez (kind=subagent, nunca auto) y sus acciones sensibles vuelven a pedir.
Sin heredar grants de navegador/iPhone; sin sub-subagentes.
"""
from __future__ import annotations

import asyncio

from PySide6.QtCore import QSize, Qt, QThread, QTimer, Signal
from PySide6.QtWidgets import (QComboBox, QFrame, QHBoxLayout, QLabel,
                               QListWidget, QListWidgetItem, QPlainTextEdit,
                               QPushButton, QScrollArea, QSpinBox, QSplitter,
                               QVBoxLayout, QWidget)

from core.subagents import (DEFAULT_MAX_STEPS, DEFAULT_TIMEOUT_S,
                            DEFAULT_TOKEN_BUDGET, TERMINAL)
from ui import theme
from ui.icons import model_icon, provider_icon
from ui.subagent_runner import deny_approval, make_runner

_STATUS = {
    "queued": ("EN COLA", "background:#713f12;color:#fef9c3"),
    "running": ("CORRIENDO", "background:#4c1d95;color:#ede9fe"),
    "done": ("LISTO", "background:#14532d;color:#dcfce7"),
    "failed": ("FALLÓ", "background:#7f1d1d;color:#fee2e2"),
    "cancelled": ("CANCELADO", "background:#374151;color:#e5e7eb"),
    "timeout": ("TIMEOUT", "background:#7f1d1d;color:#fee2e2"),
    "budget": ("PRESUPUESTO", "background:#713f12;color:#fef9c3"),
}


class _ChildWorker(QThread):
    finished_child = Signal(str)

    def __init__(self, controller, record, parent=None):
        super().__init__(parent)
        self._controller, self._record = controller, record

    def run(self):
        manager = self._controller.subagent_manager
        runner = make_runner(self._controller, deny_approval)(self._record, None)
        try:
            asyncio.run(manager.run(self._record, runner))
        except Exception:
            pass  # el estado/recibo ya quedó en el manager
        self.finished_child.emit(self._record.id)


class SubagentesPanel(QWidget):
    def __init__(self, controller=None, parent=None):
        super().__init__(parent)
        self.controller = controller
        self.available = controller is not None
        self._workers: list[_ChildWorker] = []
        self._signature = None
        self._expanded: set[str] = set()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)
        title = QLabel("Subagentes")
        theme.set_role(title, "cardTitle")
        layout.addWidget(title)
        hint = QLabel(
            "Hijos acotados en segundo plano. El agente los lanza con "
            "subagentes(accion=\"lanzar\") y te pide tarjeta cada vez; "
            "desde aquí lanzas tú (sus escrituras/comandos se deniegan). "
            "Sin heredar navegador/iPhone ni lanzar sub-subagentes.")
        hint.setWordWrap(True)
        theme.set_role(hint, "secondary")
        layout.addWidget(hint)
        split = QSplitter(Qt.Orientation.Horizontal)
        split.addWidget(self._build_selector())
        split.addWidget(self._build_cards())
        split.setStretchFactor(0, 2)
        split.setStretchFactor(1, 3)
        layout.addWidget(split, 1)
        self.refresh_providers()
        self.refresh_cards(force=True)
        self._timer = QTimer(self)
        self._timer.setInterval(600)
        self._timer.timeout.connect(self.refresh_cards)
        self._timer.start()

    # -- selección -------------------------------------------------------
    def _build_selector(self):
        card = QFrame()
        box = QVBoxLayout(card)
        box.setContentsMargins(14, 14, 14, 14)
        box.setSpacing(8)
        label = QLabel("PROVEEDOR · elige conexión")
        theme.set_role(label, "sectionLabel")
        box.addWidget(label)
        self.provider_list = QListWidget()
        self.provider_list.setAccessibleName("Conexiones para el subagente")
        self.provider_list.setIconSize(QSize(24, 24))
        self.provider_list.currentItemChanged.connect(self._provider_changed)
        box.addWidget(self.provider_list, 1)
        self.refresh_button = QPushButton("Actualizar conexiones")
        self.refresh_button.setProperty("variant", "ghost")
        self.refresh_button.clicked.connect(self.refresh_providers)
        box.addWidget(self.refresh_button)
        model_label = QLabel("MODELO")
        theme.set_role(model_label, "sectionLabel")
        box.addWidget(model_label)
        self.model_combo = QComboBox()
        self.model_combo.setEditable(True)
        self.model_combo.setAccessibleName("Modelo del subagente")
        self.model_combo.setToolTip("Modelo configurado de la conexión; puedes escribir otro ID exacto")
        box.addWidget(self.model_combo)
        task_label = QLabel("TAREA")
        theme.set_role(task_label, "sectionLabel")
        box.addWidget(task_label)
        self.task_input = QPlainTextEdit()
        self.task_input.setAccessibleName("Tarea del subagente")
        self.task_input.setPlaceholderText("Trabajo separable y acotado, con evidencia…")
        self.task_input.setMaximumHeight(90)
        box.addWidget(self.task_input)
        limits = QHBoxLayout()
        self.mode_combo = QComboBox()
        self.mode_combo.addItem("PLAN · solo leer", "plan")
        self.mode_combo.addItem("CODER · acciones con tarjeta", "coder")
        self.mode_combo.setAccessibleName("Modo del subagente")
        limits.addWidget(self.mode_combo, 1)
        self.steps_spin = self._spin(1, 50, DEFAULT_MAX_STEPS, "Pasos máximos")
        self.timeout_spin = self._spin(10, 1800, DEFAULT_TIMEOUT_S, "Timeout en segundos")
        self.tokens_spin = self._spin(1000, 1000000, DEFAULT_TOKEN_BUDGET, "Presupuesto de tokens")
        self.tokens_spin.setSingleStep(1000)
        for caption, spin in (("pasos", self.steps_spin),
                              ("timeout s", self.timeout_spin),
                              ("tokens", self.tokens_spin)):
            col = QVBoxLayout()
            cap = QLabel(caption)
            theme.set_role(cap, "sectionLabel")
            col.addWidget(cap)
            col.addWidget(spin)
            limits.addLayout(col)
        box.addLayout(limits)
        self.launch_button = QPushButton("Lanzar subagente")
        self.launch_button.setProperty("variant", "accent")
        self.launch_button.setAccessibleName("Lanzar subagente con la selección")
        self.launch_button.clicked.connect(self.launch_manual)
        box.addWidget(self.launch_button)
        self.notice = QLabel("")
        self.notice.setWordWrap(True)
        box.addWidget(self.notice)
        return card

    def _spin(self, low, high, value, name):
        spin = QSpinBox()
        spin.setRange(low, high)
        spin.setValue(value)
        spin.setAccessibleName(name)
        return spin

    def refresh_providers(self):
        if self.controller is None:
            return
        current = self._selected_provider()
        self.provider_list.clear()
        for name, config in sorted(self.controller.providers().items()):
            model = str(config.get("model") or "")
            item = QListWidgetItem(provider_icon(name, config, size=24),
                                   f"{name} · {model}")
            item.setData(Qt.ItemDataRole.UserRole, name)
            item.setToolTip(f"{name}\n{config.get('provider', '')} · {model}")
            item.setSizeHint(QSize(0, 38))
            self.provider_list.addItem(item)
            if name == current:
                self.provider_list.setCurrentItem(item)
        if self.provider_list.currentRow() < 0 and self.provider_list.count():
            self.provider_list.setCurrentRow(0)
        self._provider_changed()

    def _selected_provider(self):
        item = self.provider_list.currentItem() if hasattr(self, "provider_list") else None
        return item.data(Qt.ItemDataRole.UserRole) if item else ""

    def _provider_changed(self, *_args):
        if self.controller is None or not hasattr(self, "model_combo"):
            return
        name = self._selected_provider()
        config = self.controller.providers().get(name, {})
        model = str(config.get("model") or "")
        self.model_combo.clear()
        if model:
            self.model_combo.addItem(model_icon(model, size=18), model)
        self.model_combo.setCurrentText(model)

    def launch_manual(self):
        if self.controller is None:
            return None
        provider = self._selected_provider()
        model = self.model_combo.currentText().strip()
        task = self.task_input.toPlainText().strip()
        if not provider or not model or not task:
            self.notice.setText("Elige conexión, modelo y escribe la tarea.")
            return None
        manager = self.controller.subagent_manager
        try:
            record = manager.prepare(
                parent="panel", provider=provider, model=model,
                mode=self.mode_combo.currentData(), task=task,
                max_steps=self.steps_spin.value(),
                timeout_s=self.timeout_spin.value(),
                token_budget=self.tokens_spin.value())
        except ValueError as exc:
            self.notice.setText(str(exc))
            return None
        manager._receipt(record, "lanzar", "manual", approval="humano-panel")
        worker = _ChildWorker(self.controller, record, self)
        worker.finished_child.connect(lambda _id: self.refresh_cards(force=True))
        self._workers.append(worker)
        worker.start()
        self.notice.setText(f"Lanzado {record.id} · {provider} · {model}")
        self.refresh_cards(force=True)
        return record

    # -- tarjetas --------------------------------------------------------
    def _build_cards(self):
        card = QFrame()
        box = QVBoxLayout(card)
        box.setContentsMargins(14, 14, 14, 14)
        box.setSpacing(8)
        row = QHBoxLayout()
        label = QLabel("HIJOS · en vivo")
        theme.set_role(label, "sectionLabel")
        row.addWidget(label, 1)
        self.cancel_all_button = QPushButton("Cancelar todos")
        self.cancel_all_button.setProperty("variant", "ghost")
        self.cancel_all_button.clicked.connect(self._cancel_all)
        row.addWidget(self.cancel_all_button)
        box.addLayout(row)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.cards_host = QWidget()
        self.cards_box = QVBoxLayout(self.cards_host)
        self.cards_box.setContentsMargins(0, 0, 0, 0)
        self.cards_box.setSpacing(8)
        self.cards_box.addStretch(1)
        scroll.setWidget(self.cards_host)
        box.addWidget(scroll, 1)
        return card

    def _cancel_all(self):
        if self.controller is not None:
            self.controller.subagent_manager.cancel_all()
            self.refresh_cards(force=True)

    def bind_workspace(self, _path=None):
        self._signature = None
        self.refresh_providers()
        self.refresh_cards(force=True)

    def refresh_cards(self, force=False):
        if self.controller is None or not hasattr(self, "cards_box"):
            return
        rows = self.controller.subagent_manager.list()
        signature = tuple((r["id"], r["status"], r["last_event"],
                           r["total_tokens"], r["id"] in self._expanded)
                          for r in rows)
        if not force and signature == self._signature:
            return
        self._signature = signature
        while self.cards_box.count() > 1:
            item = self.cards_box.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        if not rows:
            empty = QLabel("Sin subagentes todavía. Lanza uno aquí o pídele al "
                           "agente subagentes(accion=\"lanzar\", …).")
            empty.setWordWrap(True)
            theme.set_role(empty, "secondary")
            self.cards_box.insertWidget(0, empty)
            return
        for index, row in enumerate(reversed(rows)):
            self.cards_box.insertWidget(index, self._card(row))

    def _card(self, row):
        frame = QFrame()
        frame.setObjectName("subagentCard")
        box = QVBoxLayout(frame)
        box.setContentsMargins(12, 10, 12, 10)
        box.setSpacing(6)
        head = QHBoxLayout()
        icon = QLabel()
        config = {}
        if self.controller is not None:
            config = self.controller.providers().get(row["provider"], {})
        icon.setPixmap(provider_icon(row["provider"], config, size=22).pixmap(22, 22))
        head.addWidget(icon)
        title = QLabel(f"{row['id']} · {row['provider']} · {row['model']}")
        title.setWordWrap(True)
        theme.set_role(title, "cardTitle")
        head.addWidget(title, 1)
        status_text, style = _STATUS.get(row["status"], (row["status"].upper(), ""))
        pill = QLabel(status_text)
        pill.setStyleSheet(style + ";border-radius:8px;padding:2px 8px;font-weight:600")
        pill.setAccessibleName(f"Estado {status_text}")
        head.addWidget(pill)
        box.addLayout(head)
        cost = "costo desconocido" if row["cost_usd"] is None else f"~${row['cost_usd']:.4f}"
        meta = QLabel(
            f"{row['mode']} · {row['elapsed_s']:.0f} s · "
            f"{row['total_tokens']} tokens · {cost} · "
            f"padre {row['parent'][:28]}")
        meta.setWordWrap(True)
        theme.set_role(meta, "secondary")
        box.addWidget(meta)
        task = QLabel(row["task_preview"])
        task.setWordWrap(True)
        box.addWidget(task)
        event = QLabel(f"Último: {row['last_event']}")
        event.setWordWrap(True)
        theme.set_role(event, "secondary")
        box.addWidget(event)
        if row["error"]:
            error = QLabel(row["error"])
            error.setWordWrap(True)
            box.addWidget(error)
        actions = QHBoxLayout()
        toggle = QPushButton("Ocultar resultado" if row["id"] in self._expanded
                             else "Ver resultado / eventos")
        toggle.setProperty("variant", "ghost")
        toggle.clicked.connect(lambda _c=False, cid=row["id"]: self._toggle(cid))
        actions.addWidget(toggle)
        if row["status"] not in TERMINAL:
            cancel = QPushButton("Cancelar")
            cancel.clicked.connect(lambda _c=False, cid=row["id"]: self._cancel(cid))
            actions.addWidget(cancel)
        actions.addStretch(1)
        box.addLayout(actions)
        if row["id"] in self._expanded and self.controller is not None:
            record = self.controller.subagent_manager.get(row["id"])
            detail = QPlainTextEdit()
            detail.setReadOnly(True)
            detail.setAccessibleName(f"Resultado de {row['id']}")
            text = "\n".join(row["events"])
            if record is not None and record.result:
                text += "\n\n--- resultado ---\n" + record.result
            detail.setPlainText(text or "(sin eventos todavía)")
            detail.setMaximumHeight(220)
            box.addWidget(detail)
        return frame

    def _toggle(self, child_id):
        self._expanded.symmetric_difference_update({child_id})
        self.refresh_cards(force=True)

    def _cancel(self, child_id):
        if self.controller is not None:
            self.controller.subagent_manager.cancel(child_id)
            self.refresh_cards(force=True)
