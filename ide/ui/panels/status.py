"""Status panel: visual dashboard cards + raw JSON inspector.

Displays host state (runtime layers, active mode, workspace, policies,
and resident memory) in clean, structured cards alongside a raw JSON view.
"""

from __future__ import annotations

import json

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QFrame, QGridLayout, QHBoxLayout, QLabel,
                                QPlainTextEdit, QPushButton, QScrollArea,
                                QTabWidget, QVBoxLayout, QWidget)

from .. import theme
from ..widgets import button_row


class StatusPanel(QWidget):
    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.controller = controller

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        # Header with help
        top_row = QHBoxLayout()
        top_row.addStretch(1)

        self.refresh_btn = QPushButton("Actualizar")
        self.refresh_btn.setToolTip("Actualizar estado del host")
        self.refresh_btn.clicked.connect(self.refresh)
        top_row.addWidget(self.refresh_btn)

        self.help_button = QPushButton("?")
        self.help_button.setObjectName("helpButton")
        self.help_button.setToolTip(
            "Status: Presenta un resumen visual del estado interno del host de IsyVM:\n"
            "Modo actual (PLAN/CODER), capas de ejecución activas (Layer A/B/C), reglas de contención\n"
            "y estado del servicio residente, junto con la vista JSON completa para inspección técnica."
        )
        top_row.addWidget(self.help_button)
        layout.addLayout(top_row)

        self.tabs = QTabWidget()

        # Tab 1: Visual Dashboard
        dash_scroll = QScrollArea()
        dash_scroll.setWidgetResizable(True)
        dash_scroll.setFrameShape(QFrame.Shape.NoFrame)

        dash_content = QWidget()
        self.dash_layout = QVBoxLayout(dash_content)
        self.dash_layout.setContentsMargins(6, 6, 6, 6)
        self.dash_layout.setSpacing(12)

        self.cards_grid = QGridLayout()
        self.cards_grid.setSpacing(10)
        self.dash_layout.addLayout(self.cards_grid)
        self.dash_layout.addStretch(1)

        dash_scroll.setWidget(dash_content)
        self.tabs.addTab(dash_scroll, "Resumen")

        # Tab 2: Raw JSON View (maintains full compatibility for tests/scripts)
        raw_widget = QWidget()
        raw_layout = QVBoxLayout(raw_widget)
        raw_layout.setContentsMargins(4, 4, 4, 4)
        self.view = QPlainTextEdit()
        self.view.setReadOnly(True)
        theme.set_role(self.view, "mono")
        raw_layout.addWidget(self.view, stretch=1)
        self.tabs.addTab(raw_widget, "JSON")

        layout.addWidget(self.tabs, stretch=1)
        self.refresh()

    def _create_card(self, title: str, value: str, subtitle: str = "", status_color: str = "", *, rich: bool = False) -> QFrame:
        card = QFrame()
        card.setObjectName("statusCard")
        l = QVBoxLayout(card)
        l.setContentsMargins(10, 8, 10, 8)
        l.setSpacing(4)

        t_lbl = QLabel(title)
        t_lbl.setObjectName("statusCardTitle")
        l.addWidget(t_lbl)

        v_lbl = QLabel(value)
        v_lbl.setTextFormat(Qt.TextFormat.RichText if rich else Qt.TextFormat.PlainText)
        v_lbl.setWordWrap(True)
        v_lbl.setObjectName("statusCardValue")
        if status_color:
            v_lbl.setStyleSheet(f"color: {status_color}; font-size: 14px; font-weight: 600;")
        l.addWidget(v_lbl)

        if subtitle:
            s_lbl = QLabel(subtitle)
            s_lbl.setTextFormat(Qt.TextFormat.PlainText)
            s_lbl.setWordWrap(True)
            theme.set_role(s_lbl, "muted")
            l.addWidget(s_lbl)

        return card

    def refresh(self) -> None:
        snap = self.controller.snapshot()
        self.view.setPlainText(json.dumps(snap, indent=2, ensure_ascii=False))

        # Clear existing cards
        while self.cards_grid.count():
            item = self.cards_grid.takeAt(0)
            widget = item.widget()
            if widget:
                widget.setParent(None)
                widget.deleteLater()

        mode = str(snap.get("mode", "coder")).lower()
        card_mode = self._create_card(
            "Modo del agente",
            "Plan" if mode == "plan" else "Coder",
            "Plan lee y analiza; Coder propone cambios con tu permiso. Cambia con Shift+Tab.",
            theme.TEXT,
        )
        self.cards_grid.addWidget(card_mode, 0, 0)

        # Runtime layers
        runtimes = snap.get("runtime", {})
        layer_names = {"layer_a": "Básico", "layer_b": "WebAssembly", "layer_c": "Máquina virtual",
                       "linux_isolated": "Linux aislado"}
        layers_str = " &nbsp; ".join(
            f"<span style='color:{theme.OK if v else theme.TEXT_FAINT}'>{'●' if v else '○'} "
            f"{layer_names.get(str(k).lower(), str(k))} {'activo' if v else 'no disponible'}</span>"
            for k, v in runtimes.items()
        )
        layer_notes = (
            "Dónde corre lo que ejecuta el agente. WebAssembly y máquina virtual no vienen en esta versión; "
            "en Linux, los comandos corren aislados y sin red. Esto muestra qué está disponible, "
            "no prueba el aislamiento del sistema."
        )
        card_layers = self._create_card(
            "Aislamiento de comandos",
            layers_str or "Básico activo",
            layer_notes,
            theme.TEXT,
            rich=True,
        )
        card_layers.setToolTip("Nombres técnicos: LAYER_A, LAYER_B (WASM), LAYER_C (VM) y LINUX_ISOLATED (bwrap)")
        self.cards_grid.addWidget(card_layers, 0, 1)

        # Workspace
        working_dir = str(snap.get("working_dir", ""))
        card_ws = self._create_card(
            "Proyecto activo",
            working_dir.split("/")[-1] or working_dir,
            working_dir,
            theme.TEXT,
        )
        self.cards_grid.addWidget(card_ws, 1, 0)

        # Policies count
        policies = snap.get("policy", [])
        allow_count = sum(1 for p in policies if p.get("allowed"))
        card_pol = self._create_card(
            "Políticas",
            f"{len(policies)} reglas activas",
            f"{allow_count} permitidas · {len(policies) - allow_count} restringidas",
            theme.TEXT,
        )
        self.cards_grid.addWidget(card_pol, 1, 1)

        # Providers
        providers = snap.get("providers", {})
        prov_count = len(providers) if isinstance(providers, dict) else 0
        card_prov = self._create_card(
            "Conexiones",
            ("1 conexión" if prov_count == 1 else f"{prov_count} conexiones"),
            "Añade o edita conexiones en Conexiones",
            theme.TEXT,
        )
        self.cards_grid.addWidget(card_prov, 2, 0)

        # Resident State
        resident_stat = snap.get("resident", {})
        comp_count = resident_stat.get("components", 0)
        res_note = (
            f"Conoce {comp_count} partes de este proyecto. Se guarda solo en tu equipo."
            if comp_count > 0
            else "Todavía no ha leído este proyecto. Se guarda solo en tu equipo."
        )
        card_res = self._create_card(
            "Memoria del proyecto",
            "Solo lectura",
            res_note,
            theme.TEXT,
        )
        scan_btn = QPushButton("Leer el proyecto ahora")
        scan_btn.setToolTip("Guarda en la memoria local un mapa de las partes del proyecto activo")
        scan_btn.clicked.connect(self._scan_resident)
        card_res.layout().addLayout(button_row(scan_btn, align="left"))
        self.cards_grid.addWidget(card_res, 2, 1)

    def _scan_resident(self) -> None:
        try:
            self.controller.resident_scan()
        except Exception:
            pass
        self.refresh()
