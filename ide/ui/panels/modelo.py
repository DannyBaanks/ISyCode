"""Pestaña Modelo: ficha editable por modelo, con origen y fuente por campo."""
from __future__ import annotations

import asyncio

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (QComboBox, QFormLayout, QFrame, QHBoxLayout, QLabel, QLineEdit,
                               QMessageBox, QPushButton, QScrollArea, QVBoxLayout, QWidget)

from core.efforts import level_label, lookup as known_efforts, valid_level
from core.model_facts import lookup
from core.model_profiles import FIELDS, ModelProfileStore, fetch_provider_values

from .. import theme
from ..background import ask
from ..icons import provider_icon

LABELS = {
    "context_window": "Ventana de contexto (tokens)",
    "max_tokens": "Salida máxima (tokens)",
    "temperature": "Temperatura",
    "reasoning_effort": "Esfuerzo de razonamiento",
    "price_input": "Precio de entrada (USD/1M)",
    "price_output": "Precio de salida (USD/1M)",
    "supports_tools": "Herramientas",
    "supports_vision": "Visión",
    "supports_stream": "Respuesta en vivo",
}
YES_NO = (("Sin definir", None), ("Sí", True), ("No", False))
CHOICES = {
    "supports_tools": YES_NO, "supports_vision": YES_NO, "supports_stream": YES_NO,
    "reasoning_effort": (("Automático", None),),  # the rest comes from the provider: see _offer_efforts
}
#: What the provider's list already told the IDE, shown as a hint where nothing is set.
KNOWN = {"context_window": "context", "max_tokens": "output", "price_input": "price_in", "price_output": "price_out"}
ORIGINS = {"manual": "puesto por ti", "proveedor": "del proveedor"}



class ModeloPanel(QWidget):
    saved = Signal(str, str)   # provider, model

    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.controller = controller
        self.store = ModelProfileStore()
        self._shown = ("", "")
        self._saved: dict = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)
        intro = QLabel("La ficha del modelo con el que hablas. Lo que pongas aquí manda; "
                       "lo que dejes sin definir usa lo que dice el proveedor.")
        intro.setWordWrap(True)
        theme.set_role(intro, "muted")
        layout.addWidget(intro)
        top = QHBoxLayout()
        self.provider_combo = QComboBox()
        self.provider_combo.currentTextChanged.connect(self._provider_changed)
        top.addWidget(self.provider_combo, 1)
        self.model_edit = QLineEdit()
        self.model_edit.setPlaceholderText("modelo")
        self.model_edit.editingFinished.connect(self._load)
        top.addWidget(self.model_edit, 2)
        layout.addLayout(top)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget()
        form = QFormLayout(body)
        self.inputs, self.origins = {}, {}
        for field in FIELDS:
            if field in CHOICES:
                widget = QComboBox()
                for label, value in CHOICES[field]:
                    widget.addItem(label, value)
            else:
                widget = QLineEdit()
            if field == "reasoning_effort":
                widget.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
                widget.editTextChanged.connect(self._effort_typed)
            origin = QLabel("")
            theme.set_role(origin, "muted")
            origin.setMinimumWidth(110)
            row = QHBoxLayout()
            row.addWidget(widget, 1)
            row.addWidget(origin)
            form.addRow(LABELS[field], row)
            self.inputs[field], self.origins[field] = widget, origin
        scroll.setWidget(body)
        layout.addWidget(scroll, 1)
        buttons = QHBoxLayout()
        self.save_button = QPushButton("Guardar")
        self.save_button.setProperty("variant", "primary")
        self.save_button.clicked.connect(self._save_manual)
        self.fetch_button = QPushButton("Traer del proveedor…")
        self.fetch_button.clicked.connect(self._fetch)
        buttons.addWidget(self.save_button)
        buttons.addWidget(self.fetch_button)
        buttons.addStretch(1)
        layout.addLayout(buttons)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.refresh_providers()

    # -- what is shown -----------------------------------------------------
    def refresh_providers(self):
        current = self.provider_combo.currentText()
        self.provider_combo.blockSignals(True)
        self.provider_combo.clear()
        for name, config in sorted(self.controller.providers().items()):
            self.provider_combo.addItem(provider_icon(name, config if isinstance(config, dict) and "endpoint" in config else None, 16), name)
        if current:
            self.provider_combo.setCurrentText(current)
        self.provider_combo.blockSignals(False)
        if not self._edited():
            self._load()

    def show_model(self, provider: str, model: str) -> None:
        """Follow the model chosen in the chat, unless something here is still unsaved."""
        if not provider or not model or (provider, model) == self._shown or self._edited():
            return
        index = self.provider_combo.findText(provider)
        if index < 0:
            return
        self.provider_combo.blockSignals(True)
        self.provider_combo.setCurrentIndex(index)
        self.provider_combo.blockSignals(False)
        self.model_edit.setText(model)
        self._load()

    def refresh_model(self, provider: str, model: str) -> None:
        """Something else changed this model's sheet (the effort of the message box)."""
        if (provider, model) == self._shown and not self._edited():
            self._load()

    def _offer_efforts(self, provider, model, value) -> str:
        """Fill the effort with what the provider publishes. Returns what to say about its origin."""
        widget = self.inputs["reasoning_effort"]
        known = known_efforts(provider, model)
        widget.blockSignals(True)
        # With no published levels it can be written by hand, as the provider's documentation spells it.
        widget.setEditable(known.state in {"silent", "unknown"})
        widget.clear()
        widget.addItem("Automático", None)
        for level in known.levels:
            widget.addItem(level.label if level.label.lower() == level.id.lower() else f"{level.label} ({level.id})", level.id)
        if value and widget.findData(value) < 0 and known.state != "none":
            widget.addItem(level_label(value) if known.state == "levels" else value, value)
        widget.setCurrentIndex(max(0, widget.findData(value)))
        widget.setEnabled(known.state != "none")
        widget.blockSignals(False)
        return {"levels": "según el proveedor", "none": "no se elige", "silent": "el proveedor no lo dice"}.get(known.state, "sin consultar")

    def _effort_typed(self, _text) -> None:
        self.status.setText("")

    def _read_effort(self):
        widget = self.inputs["reasoning_effort"]
        if not widget.isEditable():
            return widget.currentData()
        text = widget.currentText().strip()
        index = widget.findText(text)
        return widget.itemData(index) if index >= 0 else text or None

    def _provider_changed(self, *_):
        self.model_edit.clear()  # another provider's model means nothing here
        self._load()

    def _selection(self):
        provider = self.provider_combo.currentText()
        model = self.model_edit.text().strip()
        if not model and provider:
            model = self.controller.providers().get(provider, {}).get("model", "")
            self.model_edit.setText(model)
        return provider, model

    def _read(self, field):
        if field == "reasoning_effort":
            return self._read_effort()
        widget = self.inputs[field]
        return widget.currentData() if field in CHOICES else widget.text().strip()

    def _edited(self) -> bool:
        return bool(self._saved) and any(self._read(field) != self._saved[field] for field in FIELDS)

    def _load(self, *_):
        provider, model = self._selection()
        self._shown = (provider, model)
        profile = self.store.get(provider, model) if provider and model else {}
        known = lookup(provider, model) if provider and model else {}
        self.model_edit.setCursorPosition(0)
        for field in FIELDS:
            cell = profile.get(field) if isinstance(profile.get(field), dict) else {}
            value, widget = cell.get("value"), self.inputs[field]
            hint = known.get(KNOWN.get(field, ""))
            said = ""
            if field == "reasoning_effort":
                said = self._offer_efforts(provider, model, value)
            elif field in CHOICES:
                widget.setCurrentIndex(max(0, widget.findData(value)))
            else:
                widget.setText("" if value is None else str(value))
                widget.setPlaceholderText(f"{hint:,}" if hint is not None else "sin dato")
            origin = ORIGINS.get(cell.get("origin", ""), said or ("según el proveedor" if hint is not None else "sin definir"))
            self.origins[field].setText(origin)
            self.origins[field].setToolTip(" · ".join(part for part in (cell.get("updated_at", "")[:10], cell.get("source_url", "")) if part))
        self._saved = {field: self._read(field) for field in FIELDS}

    # -- changes -------------------------------------------------------------
    def _save_manual(self):
        provider, model = self._selection()
        if not provider or not model:
            self.status.setText("Elige proveedor y modelo.")
            return
        changed = [field for field in FIELDS if self._read(field) != self._saved.get(field)]
        try:
            for field in changed:
                value = self._read(field)
                if value in (None, ""):
                    self.store.clear_field(provider, model, field)
                    continue
                if field == "reasoning_effort" and not valid_level(value):
                    raise ValueError("Esfuerzo de razonamiento: escribe una sola palabra, como la pide el proveedor.")
                if field not in CHOICES:
                    text = value.replace(",", "") if field != "temperature" else value.replace(",", ".")
                    try:
                        value = int(text) if field in {"context_window", "max_tokens"} else float(text)
                    except ValueError:
                        raise ValueError(f"{LABELS[field]}: escribe un número.") from None
                self.store.set_field(provider, model, field, value, origin="manual")
        except (OSError, ValueError) as exc:
            self.status.setText(str(exc))
            return  # What was typed stays, to be corrected.
        self._load()
        if changed:
            self.saved.emit(provider, model)
        self.status.setText(f"Ficha guardada: {provider} · {model}." if changed else "No hay cambios que guardar.")

    def _fetch(self):
        provider, model = self._selection()
        if not provider or not model:
            self.status.setText("Elige proveedor y modelo.")
            return
        try:
            config = self.controller.provider_registry.get_config(provider, model)
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        self.fetch_button.setEnabled(False)
        self.status.setText("Preguntando al proveedor…")
        broker = self.controller.secret_broker
        ask(self, lambda: asyncio.run(fetch_provider_values(config, broker.get(provider))),
            lambda proposal, error: self._fetched(provider, model, proposal, error))

    def _fetched(self, provider, model, proposal, error):
        self.fetch_button.setEnabled(True)
        if error:
            # The type is enough: a transport's text may carry the address and its headers.
            self.status.setText(f"No se pudo consultar al proveedor ({type(error).__name__}).")
            return
        if not proposal:
            self.status.setText("El proveedor no publica datos de este modelo.")
            return
        lines = [f"{LABELS[field]}: {cell['value']}" for field, cell in proposal.items()]
        answer = QMessageBox.question(self, "Valores del proveedor",
                                      f"¿Usar estos valores de {provider} para {model}?\n\n" + "\n".join(lines))
        if answer != QMessageBox.StandardButton.Yes:
            self.status.setText("No se cambió nada.")
            return
        self.store.apply_proposal(provider, model, proposal, approved=True)
        if (provider, model) == self._shown:
            self._load()
        self.status.setText("Valores del proveedor guardados.")
