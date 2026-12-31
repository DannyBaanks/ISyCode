"""Panel Plan y cola: tareas del agente + prompts steer/queue visibles.

El agente propone el plan como borrador (raíz plan); aquí el humano lo
edita, reordena y aprueba. La cola es la misma persistente que consume el
worker: [->] steer entra en el siguiente paso del turno vivo, [>>] queue es
un prompt completo para el siguiente turno. Editar/reordenar/cancelar aquí
cambia lo que de verdad se aplicará. Iconos ASCII, sin emojis.
"""
from __future__ import annotations

import json

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (QComboBox, QFrame, QHBoxLayout, QInputDialog,
                               QLabel, QLineEdit, QPushButton, QScrollArea,
                               QSplitter, QVBoxLayout, QWidget)

from core.plan_queue import QUEUE_ICONS, TASK_ICONS, TASK_STATES
from ui import theme

_STATE_LABELS = {"pending": "[ ] pendiente", "in_progress": "[>] en curso",
                 "done": "[x] listo", "blocked": "[!] bloqueado",
                 "cancelled": "[-] cancelado"}
_PLAN_LABELS = {"empty": "[=] sin plan", "draft": "[?] borrador sin aprobar",
                "approved": "[x] aprobado", "rejected": "[-] rechazado"}


class PlanColaPanel(QWidget):
    dispatch_requested = Signal(str)   # item_id de queue: enviar ahora
    queue_changed = Signal()
    plan_approved = Signal(str)        # title: the agent has to hear it

    def __init__(self, controller=None, parent=None):
        super().__init__(parent)
        self.controller = controller
        self.session_provider = lambda: None
        self.running_provider = lambda: False
        self._signature = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)
        title = QLabel("Plan y cola")
        theme.set_role(title, "cardTitle")
        layout.addWidget(title)
        hint = QLabel(
            "[=] El agente propone tareas con plan(proponer) y tú las editas/apruebas; "
            "solo actualiza estados con el plan aprobado. "
            "[->] steer entra en el siguiente paso sin detener el turno; "
            "[>>] queue espera como prompt completo del siguiente turno. "
            "Todo persiste por conversación.")
        hint.setWordWrap(True)
        theme.set_role(hint, "secondary")
        layout.addWidget(hint)
        self.session_label = QLabel("")
        self.session_label.setAccessibleName("Conversación del plan y la cola")
        layout.addWidget(self.session_label)
        split = QSplitter(Qt.Orientation.Horizontal)
        split.addWidget(self._build_plan())
        split.addWidget(self._build_queue())
        split.setStretchFactor(0, 1)
        split.setStretchFactor(1, 1)
        layout.addWidget(split, 1)
        self.notice = QLabel("")
        self.notice.setWordWrap(True)
        layout.addWidget(self.notice)
        self._timer = QTimer(self)
        self._timer.setInterval(800)
        self._timer.timeout.connect(self.refresh)
        self._timer.start()
        self.refresh(force=True)

    # -- construcción -----------------------------------------------------
    def _scroll_box(self):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        host = QWidget()
        box = QVBoxLayout(host)
        box.setContentsMargins(4, 4, 4, 4)
        box.setSpacing(6)
        box.addStretch(1)
        scroll.setWidget(host)
        return scroll, box

    def _build_plan(self):
        card = QFrame()
        box = QVBoxLayout(card)
        box.setContentsMargins(12, 12, 12, 12)
        box.setSpacing(8)
        label = QLabel("[=] PLAN / TAREAS DEL AGENTE")
        theme.set_role(label, "sectionLabel")
        box.addWidget(label)
        self.plan_title = QLabel("Sin plan")
        self.plan_title.setWordWrap(True)
        theme.set_role(self.plan_title, "cardTitle")
        box.addWidget(self.plan_title)
        self.plan_status = QLabel(_PLAN_LABELS["empty"])
        self.plan_status.setAccessibleName("Estado de aprobación del plan")
        box.addWidget(self.plan_status)
        row = QHBoxLayout()
        self.approve_button = QPushButton("[x] Aprobar plan")
        self.approve_button.setProperty("variant", "accent")
        self.approve_button.setAccessibleName("Aprobar el plan propuesto")
        self.approve_button.clicked.connect(self.approve_plan)
        row.addWidget(self.approve_button)
        self.reject_button = QPushButton("[-] Rechazar")
        self.reject_button.setProperty("variant", "ghost")
        self.reject_button.clicked.connect(self.reject_plan)
        row.addWidget(self.reject_button)
        row.addStretch(1)
        box.addLayout(row)
        scroll, self.tasks_box = self._scroll_box()
        box.addWidget(scroll, 1)
        add_row = QHBoxLayout()
        self.new_task = QLineEdit()
        self.new_task.setPlaceholderText("Nueva tarea…")
        self.new_task.setAccessibleName("Nueva tarea del plan")
        self.new_task.returnPressed.connect(self.add_task)
        add_row.addWidget(self.new_task, 1)
        add_button = QPushButton("[+] Añadir")
        add_button.clicked.connect(self.add_task)
        add_row.addWidget(add_button)
        box.addLayout(add_row)
        return card

    def _build_queue(self):
        card = QFrame()
        box = QVBoxLayout(card)
        box.setContentsMargins(12, 12, 12, 12)
        box.setSpacing(8)
        label = QLabel("[>>] COLA DE PROMPTS")
        theme.set_role(label, "sectionLabel")
        box.addWidget(label)
        self.queue_status = QLabel("")
        self.queue_status.setWordWrap(True)
        theme.set_role(self.queue_status, "secondary")
        box.addWidget(self.queue_status)
        scroll, self.queue_box = self._scroll_box()
        box.addWidget(scroll, 1)
        self.new_prompt = QLineEdit()
        self.new_prompt.setPlaceholderText("Prompt para encolar…")
        self.new_prompt.setAccessibleName("Prompt para encolar")
        self.new_prompt.returnPressed.connect(self.enqueue_prompt)
        box.addWidget(self.new_prompt)
        row = QHBoxLayout()
        self.kind_combo = QComboBox()
        self.kind_combo.addItem("[>>] queue · siguiente turno", "queue")
        self.kind_combo.addItem("[->] steer · siguiente paso", "steer")
        self.kind_combo.setAccessibleName("Tipo de encolado: queue o steer")
        row.addWidget(self.kind_combo, 1)
        enqueue_button = QPushButton("[+] Encolar")
        enqueue_button.setProperty("variant", "accent")
        enqueue_button.clicked.connect(self.enqueue_prompt)
        row.addWidget(enqueue_button)
        box.addLayout(row)
        return card

    # -- datos ------------------------------------------------------------
    @property
    def store(self):
        return getattr(self.controller, "plan_queue_store", None)

    def session(self):
        try:
            return self.session_provider()
        except Exception:
            return None

    def snapshot(self):
        session, store = self.session(), self.store
        if not session or store is None:
            return None
        try:
            return store.snapshot(session)
        except ValueError:
            return None

    def _guard(self):
        session, store = self.session(), self.store
        if not session or store is None:
            self.notice.setText("[!] Abre o crea una conversación guardada primero.")
            return None, None
        return session, store

    def _run(self, fn):
        session, store = self._guard()
        if store is None:
            return None
        try:
            result = fn(session, store)
        except ValueError as exc:
            self.notice.setText(f"[!] {exc}")
            return None
        self.notice.setText("")
        self.refresh(force=True)
        self.queue_changed.emit()
        return result

    # -- acciones plan ------------------------------------------------------
    def approve_plan(self):
        plan = self._run(lambda s, st: st.approve_plan(s))
        if plan is not None:
            self.plan_approved.emit(str(plan.get("title") or ""))
        return plan

    def reject_plan(self):
        return self._run(lambda s, st: st.reject_plan(s))

    def add_task(self):
        text = self.new_task.text().strip()
        if not text:
            return None
        result = self._run(lambda s, st: st.add_task(s, text))
        if result is not None:
            self.new_task.clear()
        return result

    def edit_task(self, task):
        text, ok = QInputDialog.getMultiLineText(
            self, "Editar tarea", "Tarea:", task["text"])
        if ok and text.strip():
            self._run(lambda s, st: st.update_task(s, task["id"], text=text))

    # -- acciones cola ------------------------------------------------------
    def enqueue_prompt(self):
        text = self.new_prompt.text().strip()
        if not text:
            return None
        kind = self.kind_combo.currentData()
        result = self._run(lambda s, st: st.enqueue(s, text, kind=kind))
        if result is not None:
            self.new_prompt.clear()
            self.notice.setText(
                f"{QUEUE_ICONS[kind]} Encolado como {kind}: "
                + ("entra en el siguiente paso del turno vivo." if kind == "steer"
                   else "se enviará al terminar el turno actual (o con Enviar ahora)."))
        return result

    def edit_queue_item(self, item):
        text, ok = QInputDialog.getMultiLineText(
            self, "Editar prompt encolado", f"{QUEUE_ICONS[item['kind']]} {item['kind']}:",
            item["text"])
        if ok and text.strip():
            self._run(lambda s, st: st.update_queue(s, item["id"], text=text))

    # -- render -------------------------------------------------------------
    def refresh(self, force=False):
        snap = self.snapshot()
        running = bool(self.running_provider()) if snap is not None else False
        signature = json.dumps([self.session(), snap, running], sort_keys=True, default=str)
        if not force and signature == self._signature:
            return
        if not force and self.focusWidget() in (self.new_task, self.new_prompt):
            return  # no robar el foco mientras escribe; el timer reintenta
        self._signature = signature
        if snap is None:
            self.session_label.setText("[!] Sin conversación guardada: envía un mensaje o abre una en Conversaciones.")
            self.plan_title.setText("Sin plan")
            self.plan_status.setText(_PLAN_LABELS["empty"])
            self.queue_status.setText("La cola vive por conversación.")
            self._clear(self.tasks_box); self._clear(self.queue_box)
            self.approve_button.setEnabled(False); self.reject_button.setEnabled(False)
            return
        self.session_label.setText(
            f"Conversación {str(self.session())[:8]}… · "
            + ("[>] turno corriendo" if running else "[=] sin turno corriendo"))
        plan = snap["plan"]
        self.plan_title.setText(plan.get("title") or "Sin plan")
        done = sum(1 for t in plan["tasks"] if t["status"] == "done")
        self.plan_status.setText(
            f"{_PLAN_LABELS.get(plan['status'], plan['status'])} · "
            f"{done}/{len(plan['tasks'])} listas"
            + (f" · propuesto por {plan['proposed_by']}" if plan.get("proposed_by") else ""))
        self.approve_button.setEnabled(bool(plan["tasks"]) and plan["status"] != "approved")
        self.reject_button.setEnabled(bool(plan["tasks"]) and plan["status"] != "rejected")
        self._clear(self.tasks_box)
        if not plan["tasks"]:
            self._insert(self.tasks_box, QLabel("[ ] Sin tareas. El agente propone con plan(proponer) o añade una aquí."))
        for index, task in enumerate(plan["tasks"]):
            self._insert(self.tasks_box, self._task_row(task, index, len(plan["tasks"])))
        pending = [q for q in snap["queue"] if q["status"] == "pending"]
        steers = sum(1 for q in pending if q["kind"] == "steer")
        queues = len(pending) - steers
        self.queue_status.setText(
            f"[->] {steers} steer · [>>] {queues} queue · "
            "steer entra en el siguiente paso; queue arranca el siguiente turno.")
        self._clear(self.queue_box)
        if not pending:
            self._insert(self.queue_box, QLabel("[>>] Cola vacía. Encola un prompt o usa /queue <texto>."))
        for index, item in enumerate(pending):
            self._insert(self.queue_box, self._queue_row(item, index, len(pending), running))

    @staticmethod
    def _clear(box):
        while box.count() > 1:
            child = box.takeAt(0)
            if child.widget() is not None:
                child.widget().deleteLater()

    @staticmethod
    def _insert(box, widget):
        box.insertWidget(box.count() - 1, widget)

    def _small(self, text, tip, fn):
        button = QPushButton(text)
        button.setProperty("variant", "ghost")
        button.setToolTip(tip)
        button.setAccessibleName(tip)
        button.clicked.connect(lambda _checked=False: fn())
        return button

    def _task_row(self, task, index, total):
        card = QFrame()
        box = QVBoxLayout(card)
        box.setContentsMargins(8, 6, 8, 6)
        box.setSpacing(4)
        head = QLabel(f"{TASK_ICONS.get(task['status'], '[ ]')} {index + 1}. {task['text']}")
        head.setWordWrap(True)
        box.addWidget(head)
        if task.get("note"):
            note = QLabel(f"    nota: {task['note']}")
            note.setWordWrap(True)
            theme.set_role(note, "secondary")
            box.addWidget(note)
        row = QHBoxLayout()
        combo = QComboBox()
        for state in TASK_STATES:
            combo.addItem(_STATE_LABELS[state], state)
        combo.setCurrentIndex(TASK_STATES.index(task["status"]))
        combo.setAccessibleName(f"Estado de la tarea {index + 1}")
        combo.currentIndexChanged.connect(
            lambda _i, c=combo, t=task: self._run(
                lambda s, st: st.update_task(s, t["id"], status=c.currentData())))
        row.addWidget(combo, 1)
        row.addWidget(self._small("[~] Editar", "Editar tarea", lambda: self.edit_task(task)))
        row.addWidget(self._small("[^]", "Subir tarea",
                                  lambda: self._run(lambda s, st: st.move_task(s, task["id"], -1))))
        row.addWidget(self._small("[v]", "Bajar tarea",
                                  lambda: self._run(lambda s, st: st.move_task(s, task["id"], 1))))
        row.addWidget(self._small("[x]", "Borrar tarea",
                                  lambda: self._run(lambda s, st: st.delete_task(s, task["id"]))))
        box.addLayout(row)
        return card

    def _queue_row(self, item, index, total, running):
        card = QFrame()
        box = QVBoxLayout(card)
        box.setContentsMargins(8, 6, 8, 6)
        box.setSpacing(4)
        head = QLabel(f"{QUEUE_ICONS[item['kind']]} {index + 1}. {item['kind']} · {item['text']}")
        head.setWordWrap(True)
        box.addWidget(head)
        row = QHBoxLayout()
        other = "queue" if item["kind"] == "steer" else "steer"
        row.addWidget(self._small(f"[{QUEUE_ICONS[other]}] a {other}",
                                  f"Convertir a {other}",
                                  lambda: self._run(lambda s, st: st.update_queue(s, item["id"], kind=other))))
        row.addWidget(self._small("[~] Editar", "Editar prompt encolado",
                                  lambda: self.edit_queue_item(item)))
        row.addWidget(self._small("[^]", "Subir en la cola",
                                  lambda: self._run(lambda s, st: st.move_queue(s, item["id"], -1))))
        row.addWidget(self._small("[v]", "Bajar en la cola",
                                  lambda: self._run(lambda s, st: st.move_queue(s, item["id"], 1))))
        if item["kind"] == "queue":
            send = self._small("[>] Enviar ahora", "Enviar este prompt ahora",
                               lambda: self.dispatch_requested.emit(item["id"]))
            send.setEnabled(not running)
            send.setToolTip("Enviar ahora" if not running else "Espera a que termine el turno; se enviará solo")
            row.addWidget(send)
        row.addWidget(self._small("[-] Cancelar", "Cancelar prompt encolado",
                                  lambda: self._run(lambda s, st: st.cancel_queue(s, item["id"]))))
        row.addStretch(1)
        box.addLayout(row)
        return card
