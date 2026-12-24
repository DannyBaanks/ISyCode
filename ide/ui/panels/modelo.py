"""Pestaña Modelo: ficha editable por modelo, con origen y fuente por campo."""
from __future__ import annotations

import asyncio

from PySide6.QtWidgets import (QCheckBox, QComboBox, QFormLayout, QHBoxLayout,
                               QLabel, QLineEdit, QMessageBox, QPushButton,
                               QScrollArea, QVBoxLayout, QWidget, QFrame)

from core.model_profiles import FIELDS, ModelProfileStore, fetch_provider_values

LABELS = {
    "context_window": "Ventana de contexto (tokens)",
    "max_tokens": "Salida máxima max_tokens",
    "temperature": "Temperatura",
    "reasoning_effort": "Reasoning / esfuerzo",
    "price_input": "Precio entrada (USD/1M)",
    "price_output": "Precio salida (USD/1M)",
    "supports_tools": "Herramientas (tools)",
    "supports_vision": "Visión",
    "supports_stream": "Stream",
}
BOOL = {"supports_tools", "supports_vision", "supports_stream"}


class ModeloPanel(QWidget):
    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.controller = controller
        self.store = ModelProfileStore()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.addWidget(QLabel(
            "Edita cada modelo. Cada valor muestra su origen: manual, proveedor "
            "o default. Lo traído del proveedor se aprueba antes de aplicarse; "
            "lo manual siempre manda."))
        top = QHBoxLayout()
        self.provider_combo = QComboBox()
        self.provider_combo.currentTextChanged.connect(self._load)
        top.addWidget(self.provider_combo)
        self.model_edit = QLineEdit()
        self.model_edit.setPlaceholderText("modelo")
        self.model_edit.editingFinished.connect(self._load)
        top.addWidget(self.model_edit, 1)
        layout.addLayout(top)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget()
        form = QFormLayout(body)
        self.inputs, self.origins = {}, {}
        for field in FIELDS:
            widget = QCheckBox() if field in BOOL else QLineEdit()
            origin = QLabel("default")
            row = QHBoxLayout()
            row.addWidget(widget, 1)
            row.addWidget(origin)
            form.addRow(LABELS[field], row)
            self.inputs[field], self.origins[field] = widget, origin
        scroll.setWidget(body)
        layout.addWidget(scroll, 1)
        buttons = QHBoxLayout()
        save = QPushButton("Guardar manual")
        save.clicked.connect(self._save_manual)
        fetch = QPushButton("Traer del proveedor…")
        fetch.clicked.connect(self._fetch)
        buttons.addWidget(save)
        buttons.addWidget(fetch)
        layout.addLayout(buttons)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.refresh_providers()

    def refresh_providers(self):
        current = self.provider_combo.currentText()
        self.provider_combo.blockSignals(True)
        self.provider_combo.clear()
        self.provider_combo.addItems(sorted(self.controller.providers()))
        if current:
            self.provider_combo.setCurrentText(current)
        self.provider_combo.blockSignals(False)
        self._load()

    def _selection(self):
        provider = self.provider_combo.currentText()
        model = self.model_edit.text().strip()
        if not model and provider:
            model = self.controller.providers().get(provider, {}).get("model", "")
            self.model_edit.setText(model)
        return provider, model

    def _load(self, *_):
        provider, model = self._selection()
        profile = self.store.get(provider, model) if provider and model else {}
        for field in FIELDS:
            cell = profile.get(field) if isinstance(profile.get(field), dict) else {}
            value = cell.get("value")
            widget = self.inputs[field]
            if field in BOOL:
                widget.setChecked(bool(value))
            else:
                widget.setText("" if value is None else str(value))
            origin = cell.get("origin", "default")
            when = cell.get("updated_at", "")[:10]
            src = cell.get("source_url", "")
            self.origins[field].setText(origin + (f" · {when}" if when else "") + (f" · {src}" if src else ""))

    def _save_manual(self):
        provider, model = self._selection()
        if not provider or not model:
            self.status.setText("Elige proveedor y modelo.")
            return
        try:
            for field in FIELDS:
                widget = self.inputs[field]
                if field in BOOL:
                    self.store.set_field(provider, model, field, widget.isChecked(), origin="manual")
                    continue
                text = widget.text().strip()
                if not text:
                    continue
                value = int(text) if field in {"context_window", "max_tokens"} else \
                    float(text) if field != "reasoning_effort" else text
                self.store.set_field(provider, model, field, value, origin="manual")
            self.status.setText(f"Ficha guardada para {provider} · {model} (manual).")
        except ValueError as exc:
            self.status.setText(str(exc))
        self._load()

    def _fetch(self):
        provider, model = self._selection()
        if not provider or not model:
            self.status.setText("Elige proveedor y modelo.")
            return
        try:
            config = self.controller.provider_registry.get_config(provider, model)
            key = self.controller.secret_broker.get(provider)
            proposal = asyncio.run(fetch_provider_values(config, key))
        except Exception as exc:
            self.status.setText(f"No se pudo traer del proveedor: {exc}")
            return
        if not proposal:
            self.status.setText("El proveedor no expuso dígitos para este modelo; nada se inventó.")
            return
        lines = [f"{LABELS[f]}: {c['value']}  (fuente: {c.get('source_url','')})"
                 for f, c in proposal.items()]
        answer = QMessageBox.question(
            self, "Valores del proveedor",
            "Aplicar estos valores traídos del proveedor?\n\n" + "\n".join(lines))
        if answer != QMessageBox.StandardButton.Yes:
            self.status.setText("Propuesta descartada; no se aplicó nada.")
            return
        self.store.apply_proposal(provider, model, proposal, approved=True)
        self.status.setText("Valores del proveedor aplicados con su fuente.")
        self._load()
