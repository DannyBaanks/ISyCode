"""Bring keys from other programs: pick the program, tick its providers, accept.

Only names cross this window. The values are copied after accepting, by core.key_import.
"""
from __future__ import annotations

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QVBoxLayout,
)

from core.key_import import connection_for, existing_connection, provider_names

from . import theme
from .icons import model_brand, provider_icon


class KeyImportDialog(QDialog):
    def __init__(self, sources, configured, has_key, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Traer claves de otros programas")
        self.resize(640, 460)
        self._sources = list(sources)
        self._configured, self._has_key = configured, has_key
        self._plans: dict[str, dict] = {}
        box = QVBoxLayout(self)
        box.setContentsMargins(20, 18, 20, 16)
        box.setSpacing(12)
        columns = QHBoxLayout()
        columns.setSpacing(14)
        self.programs, self.providers = QListWidget(), QListWidget()
        for title, listing, stretch in (("1. Programas en esta computadora", self.programs, 2),
                                        ("2. Proveedores que quieres traer", self.providers, 3)):
            column = QVBoxLayout()
            column.addWidget(QLabel(title))
            listing.setIconSize(QSize(18, 18))
            listing.setSpacing(1)
            column.addWidget(listing, 1)
            columns.addLayout(column, stretch)
        box.addLayout(columns, 1)
        note = QLabel("Solo ves nombres. Las claves se copian al llavero del sistema cuando aceptas y nunca se muestran. "
                      "Las sesiones con cuenta (OAuth) no son claves y no se copian.")
        note.setWordWrap(True)
        theme.set_role(note, "muted")
        box.addWidget(note)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.accept_button = buttons.addButton("Traer claves", QDialogButtonBox.ButtonRole.AcceptRole)
        self.accept_button.setProperty("variant", "primary")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        box.addWidget(buttons)
        for source in self._sources:
            count = len(provider_names(source))
            item = QListWidgetItem(f"{source.label} · {count or 'sin claves'}")
            item.setIcon(provider_icon(source.id if source.id != "isycode" else "ISyCode", size=18))
            self.programs.addItem(item)
        if not self._sources:
            self._hint(self.programs, "No encontré programas con claves.")
        self.programs.currentRowChanged.connect(self._fill)
        self.providers.itemChanged.connect(self._refresh_accept)
        self.programs.setCurrentRow(0)
        self._refresh_accept()

    @staticmethod
    def _hint(listing, text):
        hint = QListWidgetItem(text)
        hint.setFlags(Qt.ItemFlag.NoItemFlags)
        listing.addItem(hint)

    def source(self):
        row = self.programs.currentRow()
        return self._sources[row] if 0 <= row < len(self._sources) else None

    def _fill(self, _row):
        self.providers.clear()
        self._plans = {}
        source = self.source()
        if source is None:
            return
        for name in provider_names(source):
            plan = {"models": [], **connection_for(source, name)}
            existing = existing_connection(self._configured, name, plan.get("endpoint", ""))
            plan["name"] = existing or name
            self._plans[name] = plan
            state = ("ya tiene clave, se reemplaza" if self._has_key(plan["name"]) else "conexión sin clave" if existing
                     else "crea su conexión" if plan.get("endpoint") else "solo guarda la clave")
            entry = QListWidgetItem(f"{name} · {state}")
            entry.setIcon(provider_icon(model_brand(name) or name, size=18))
            entry.setData(Qt.ItemDataRole.UserRole, name)
            entry.setFlags(entry.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            entry.setCheckState(Qt.CheckState.Unchecked)
            self.providers.addItem(entry)
        if not self._plans:
            self._hint(self.providers, "Este programa no guarda claves API aquí.")
        self._refresh_accept()

    def plan(self) -> dict[str, dict]:
        """The ticked providers, each with the connection that will use its key."""
        items = (self.providers.item(row) for row in range(self.providers.count()))
        return {name: self._plans[name] for item in items
                if item.checkState() == Qt.CheckState.Checked
                and (name := item.data(Qt.ItemDataRole.UserRole)) in self._plans}

    def _refresh_accept(self, *_):
        self.accept_button.setEnabled(bool(self.plan()))


__all__ = ["KeyImportDialog"]
