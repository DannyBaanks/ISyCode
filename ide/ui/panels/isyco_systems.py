"""Paneles propios ISyCo: ishyp, Casos/Audit, Hive/isymem y GUS.

Mismo patron que Sistemas/Checkpoints: lectura real en hilo aparte, estado
honesto (disponible/presente/dormido/ausente/roto) y acciones acotadas que
solo se PREPARAN con aprobacion explicita y recibo hash-chain. Ningun panel
revive servicios, crea stores/casos ni destino/ramas GUS: eso requiere la
aprobacion separada de Danny fuera del panel.
"""
from __future__ import annotations

from PySide6.QtWidgets import (QApplication, QFrame, QHBoxLayout, QLabel,
                               QMessageBox, QPushButton, QScrollArea,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout,
                               QWidget)

from core.isyco_panels import (append_prepared_receipt, read_cases_audit,
                               read_gus, read_hive, read_ishyp)

from .. import theme
from ..background import ask

_TONES = {"disponible": "ok", "presente": "warn", "dormido": "warn",
          "ausente": "neutral", "roto": "err"}
_NOTE = ("Leer es libre. Las acciones de abajo solo se preparan: muestran el "
         "comando exacto, piden tu aprobacion y dejan recibo hash-chain de la "
         "preparacion; no se ejecuta nada desde aqui.")


class _SystemPanel(QWidget):
    key = ""
    title = ""
    subtitle = ""

    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.controller = controller
        self.snapshot = None
        self._probed = self._probing = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)
        top = QHBoxLayout()
        heading = QLabel(self.title)
        theme.set_role(heading, "sectionLabel")
        top.addWidget(heading)
        self.pill = QLabel("sin comprobar")
        theme.set_role(self.pill, "pill", "neutral")
        top.addWidget(self.pill)
        top.addStretch(1)
        self.refresh_button = QPushButton("Comprobar de nuevo")
        self.refresh_button.clicked.connect(self.refresh)
        top.addWidget(self.refresh_button)
        layout.addLayout(top)
        self.headline = QLabel(self.subtitle)
        self.headline.setWordWrap(True)
        layout.addWidget(self.headline)
        note = QLabel(_NOTE)
        note.setWordWrap(True)
        theme.set_role(note, "muted")
        layout.addWidget(note)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.body = QWidget()
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(0, 0, 0, 0)
        self.body_layout.setSpacing(8)
        scroll.setWidget(self.body)
        layout.addWidget(scroll, 1)
        self.tree = QTreeWidget()
        self.tree.setRootIsDecorated(False)
        layout.addWidget(self.tree, 1)
        self.actions_row = QHBoxLayout()
        layout.addLayout(self.actions_row)
        self.receipt_label = QLabel("")
        self.receipt_label.setWordWrap(True)
        theme.set_role(self.receipt_label, "muted")
        layout.addWidget(self.receipt_label)

    def _read(self):  # pragma: no cover - cada subclase lo define
        raise NotImplementedError

    def showEvent(self, event):  # noqa: N802 (Qt API)
        super().showEvent(event)
        if not self._probed:
            self.refresh()

    def refresh(self):
        """Lectura en otro hilo: un sistema colgado no congela la ventana."""
        if self._probing:
            return
        self._probed = self._probing = True
        self.refresh_button.setEnabled(False)
        self.refresh_button.setText("Comprobando…")
        ask(self, self._read, self._show)

    def _show(self, snapshot, error=None):
        self._probing = False
        self.refresh_button.setEnabled(True)
        self.refresh_button.setText("Comprobar de nuevo")
        if error is not None or snapshot is None:
            self.pill.setText("roto")
            theme.set_role(self.pill, "pill", "err")
            self.headline.setText(f"No se pudo leer {self.title}: "
                                  f"{type(error).__name__ if error else 'sin respuesta'}")
            return
        self.snapshot = snapshot
        self.pill.setText(snapshot.status)
        theme.set_role(self.pill, "pill", _TONES.get(snapshot.status, "neutral"))
        self.headline.setText(f"{snapshot.headline} · comprobado {snapshot.checked_at}")
        while self.body_layout.count():
            item = self.body_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        for line in snapshot.lines:
            card = QFrame()
            card.setObjectName("statusCard")
            inner = QVBoxLayout(card)
            inner.setContentsMargins(12, 8, 12, 8)
            label = QLabel(line)
            label.setWordWrap(True)
            inner.addWidget(label)
            self.body_layout.addWidget(card)
        self.body_layout.addStretch(1)
        self.tree.clear()
        self.tree.setHeaderLabels(list(snapshot.row_headers) or ["Detalle"])
        for row in snapshot.rows:
            self.tree.addTopLevelItem(QTreeWidgetItem([str(c) for c in row]))
        self.tree.setVisible(bool(snapshot.rows))
        while self.actions_row.count():
            item = self.actions_row.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        for action in snapshot.actions:
            button = QPushButton(action.label)
            button.setToolTip(action.why)
            button.clicked.connect(lambda _=False, a=action: self.prepare_action(a))
            self.actions_row.addWidget(button)
        self.actions_row.addStretch(1)

    def prepare_action(self, action):
        """Aprobacion explicita -> recibo de preparacion. Nunca ejecuta."""
        answer = QMessageBox.question(
            self, f"Preparar: {action.label}",
            f"{action.why}\n\nComando exacto (NO se ejecutara desde el panel):\n"
            f"{action.command}\n\nSi apruebas, queda un recibo hash-chain de "
            "esta preparacion y el comando se copia al portapapeles para que "
            "tu lo ejecutes cuando des la aprobacion separada.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel)
        if answer != QMessageBox.StandardButton.Yes:
            return None
        try:
            record = append_prepared_receipt(
                self.controller.working_dir, panel=self.key,
                action_id=action.id, command=action.command)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, self.title,
                                f"No se preparo nada: el recibo fallo ({exc}).")
            return None
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(action.command)
        self.receipt_label.setText(
            f"Preparado (no ejecutado) · recibo {record['hash'][:16]}… en "
            ".isycode-ide/panel-actions-receipts.jsonl · comando copiado.")
        return record


class IshypPanel(_SystemPanel):
    key, title = "ishyp", "ishyp"
    subtitle = "Workers y monitor de PRs: estado real de su DB y su daemon."

    def _read(self):
        return read_ishyp()


class CasesAuditPanel(_SystemPanel):
    key, title = "cases", "Casos/Audit"
    subtitle = "Casos durables del workspace y journal de auditoria con cadena verificada."

    def _read(self):
        return read_cases_audit(self.controller.working_dir)


class HivePanel(_SystemPanel):
    key, title = "hive", "Hive/isymem"
    subtitle = "Presencia de agentes en la hive y salud del holder de Muse."

    def _read(self):
        return read_hive()


class GusPanel(_SystemPanel):
    key, title = "gus", "GUS"
    subtitle = "Mantenedor declarado: destino, ramas gus/*, generaciones y seal."

    def _read(self):
        return read_gus(self.controller.working_dir)
