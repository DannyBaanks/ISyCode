"""Panel Plan y cola: acordeón por repo -> planes -> tareas + cola.

Compacto por defecto (sin ruido visual): cada repo que lanzó planes es una
caja "[+] <repo>"; al desplegarla lista sus planes y al seleccionar uno su
lista de tareas aparece en la caja de detalle debajo. La cola de la derecha
es la de la conversación del plan seleccionado: [->] steer entra en el
siguiente paso del turno vivo, [>>] queue es un prompt para el siguiente
turno. Editar/reordenar/cancelar cambia la misma cola persistente que
consume el worker. Iconos ASCII, sin emojis.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (QComboBox, QFrame, QHBoxLayout, QInputDialog,
                               QLabel, QLineEdit, QPushButton, QScrollArea,
                               QSizePolicy, QSplitter, QVBoxLayout, QWidget)

from core.plan_queue import QUEUE_ICONS, TASK_ICONS, TASK_STATES, PlanQueueStore
from ui import theme

_STATE_LABELS = {"pending": "[ ] pendiente", "in_progress": "[>] en curso",
                 "done": "[x] listo", "blocked": "[!] bloqueado",
                 "cancelled": "[-] cancelado"}
_PLAN_LABELS = {"empty": "[=] sin plan", "draft": "[?] borrador sin aprobar",
                "approved": "[x] aprobado", "rejected": "[-] rechazado"}
_QUEUE_LABELS = {"steer": "Siguiente paso", "queue": "Siguiente turno"}
_PLAN_ORDER = {"draft": 0, "approved": 1, "rejected": 2, "empty": 3}


def _short(text, limit=72):
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


class PlanColaPanel(QWidget):
    dispatch_requested = Signal(str)   # item_id de queue: enviar ahora
    queue_changed = Signal()
    plan_approved = Signal(str)        # title: the agent has to hear it

    def __init__(self, controller=None, parent=None):
        super().__init__(parent)
        self.controller = controller
        self.session_provider = lambda: None
        self.running_provider = lambda: False
        self.groups_provider = None    # () -> [{folder,label,repo,current,sessions}]
        self._signature = None
        self._expanded = set()         # folders desplegados
        self._selected = None          # (folder, session) del plan elegido
        self._detail_visible = False   # detalle solo tras seleccionar un plan
        self._groups_cache = (0.0, None)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)
        title = QLabel("Plan y cola")
        theme.set_role(title, "cardTitle")
        layout.addWidget(title)
        hint = QLabel(
            "Cada repo es una caja compacta: despliega [+] para ver sus planes y "
            "selecciona uno para ver y editar sus tareas debajo. La cola es de la "
            "conversación del plan seleccionado.")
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
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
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
        label = QLabel("[=] PLANES POR REPO")
        theme.set_role(label, "sectionLabel")
        box.addWidget(label)
        scroll, self.repos_box = self._scroll_box()
        box.addWidget(scroll, 1)
        self.plan_detail = self._build_detail()
        self.plan_detail.setVisible(False)
        box.addWidget(self.plan_detail, 2)
        return card

    def _build_detail(self):
        card = QFrame()
        card.setAccessibleName("Detalle del plan seleccionado")
        box = QVBoxLayout(card)
        box.setContentsMargins(10, 10, 10, 10)
        box.setSpacing(6)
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
        label = QLabel("[>>] MENSAJES EN COLA")
        theme.set_role(label, "sectionLabel")
        box.addWidget(label)
        self.queue_status = QLabel("")
        self.queue_status.setWordWrap(True)
        theme.set_role(self.queue_status, "secondary")
        box.addWidget(self.queue_status)
        scroll, self.queue_box = self._scroll_box()
        box.addWidget(scroll, 1)
        self.new_prompt = QLineEdit()
        self.new_prompt.setPlaceholderText("Mensaje para encolar…")
        self.new_prompt.setAccessibleName("Mensaje para encolar")
        self.new_prompt.returnPressed.connect(self.enqueue_prompt)
        box.addWidget(self.new_prompt)
        row = QHBoxLayout()
        self.kind_combo = QComboBox()
        self.kind_combo.addItem("[>>] Siguiente turno", "queue")
        self.kind_combo.addItem("[->] Siguiente paso", "steer")
        self.kind_combo.setAccessibleName("Cuándo enviar el mensaje")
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

    def _current_folder(self):
        working = getattr(self.controller, "working_dir", None)
        return str(Path(working).resolve()) if working else ""

    def _store_for(self, folder):
        if folder and folder == self._current_folder() and self.store is not None:
            return self.store
        return PlanQueueStore(folder) if folder else None

    def _groups(self, force=False):
        now = time.monotonic()
        cached_at, cached = self._groups_cache
        if not force and cached is not None and now - cached_at < 4.0:
            return cached
        groups = None
        if self.groups_provider is not None:
            try:
                groups = self.groups_provider()
            except Exception:
                groups = None
        if not groups:
            folder = self._current_folder()
            sessions = []
            conversations = getattr(self.controller, "conversations", None)
            if conversations is not None:
                try:
                    sessions = conversations.list()
                except Exception:
                    sessions = []
            groups = [{"folder": folder, "label": Path(folder).name or folder,
                       "repo": "", "current": True, "sessions": sessions}] if folder else []
        normalized = []
        seen = set()
        for group in groups:
            folder = str(group.get("folder") or "")
            if not folder or folder in seen:
                continue
            seen.add(folder)
            normalized.append({
                "folder": folder,
                "label": str(group.get("label") or Path(folder).name or folder),
                "repo": str(group.get("repo") or ""),
                "current": bool(group.get("current")) or folder == self._current_folder(),
                "sessions": list(group.get("sessions") or []),
            })
        self._groups_cache = (now, normalized)
        return normalized

    def _plans(self, force=False):
        """[{group, entries:[{session, conv_title, snap}]}] solo con plan o cola."""
        current_session = self.session()
        out = []
        for group in self._groups(force=force):
            store = self._store_for(group["folder"])
            try:
                snaps = store.all_snapshots() if store is not None else {}
            except ValueError:
                snaps = {}
            titles = {str(s.get("id")): str(s.get("title") or "")
                      for s in group["sessions"] if isinstance(s, dict)}
            entries = []
            for session_id, snap in snaps.items():
                plan = snap.get("plan") or {}
                pending = [q for q in snap.get("queue") or [] if q.get("status") == "pending"]
                if plan.get("tasks") or pending:
                    entries.append({"session": session_id, "snap": snap,
                                    "conv_title": titles.get(session_id, "")})
            if group["current"] and current_session and \
                    all(e["session"] != current_session for e in entries):
                snap = snaps.get(current_session) or {
                    "plan": {"title": "", "status": "empty", "tasks": [],
                             "proposed_by": "", "updated_at": 0}, "queue": []}
                entries.append({"session": current_session, "snap": snap,
                                "conv_title": titles.get(current_session, "")})
            entries.sort(key=lambda e: (
                _PLAN_ORDER.get((e["snap"].get("plan") or {}).get("status"), 9),
                -float((e["snap"].get("plan") or {}).get("updated_at") or 0)))
            out.append({"group": group, "entries": entries})
        return out

    def _selected_entry(self, plans):
        if self._selected is None:
            current = (self._current_folder(), self.session())
            self._selected = current if current[1] else None
        for item in plans:
            for entry in item["entries"]:
                if (item["group"]["folder"], entry["session"]) == self._selected:
                    return item["group"], entry
        # La selección desapareció: vuelve a la conversación actual si existe.
        current = (self._current_folder(), self.session())
        for item in plans:
            for entry in item["entries"]:
                if (item["group"]["folder"], entry["session"]) == current:
                    self._selected = current
                    return item["group"], entry
        self._selected = None
        return None, None

    def snapshot(self):
        group, entry = self._selected_entry(self._plans())
        return entry["snap"] if entry else None

    def _guard(self):
        group, entry = self._selected_entry(self._plans())
        if entry is None:
            self.notice.setText("[!] Abre o crea una conversación guardada primero.")
            return None, None
        return entry["session"], self._store_for(group["folder"])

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

    def _is_current_selection(self):
        return self._selected == (self._current_folder(), self.session())

    # -- acordeón ----------------------------------------------------------
    def toggle_repo(self, folder):
        if folder in self._expanded:
            self._expanded.discard(folder)
        else:
            self._expanded.add(folder)
        self.refresh(force=True)

    def select_plan(self, folder, session):
        self._selected = (folder, session)
        self._expanded.add(folder)
        self._detail_visible = True
        self.refresh(force=True)

    # -- acciones plan ------------------------------------------------------
    def approve_plan(self):
        plan = self._run(lambda s, st: st.approve_plan(s))
        if plan is not None:
            if self._is_current_selection():
                self.plan_approved.emit(str(plan.get("title") or ""))
            else:
                self.notice.setText(
                    "[x] Aprobado en su repo. El agente lo verá al abrir esa conversación.")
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
                f"{QUEUE_ICONS[kind]} Mensaje en cola. "
                + ("Se aplicará en el siguiente paso." if kind == "steer"
                   else "Se enviará al terminar el turno actual o al pulsar Enviar ahora."))
        return result

    def edit_queue_item(self, item):
        text, ok = QInputDialog.getMultiLineText(
            self, "Editar mensaje en cola", f"{QUEUE_ICONS[item['kind']]} {_QUEUE_LABELS[item['kind']]}:",
            item["text"])
        if ok and text.strip():
            self._run(lambda s, st: st.update_queue(s, item["id"], text=text))

    # -- render -------------------------------------------------------------
    def refresh(self, force=False):
        plans = self._plans(force=force)
        group, entry = self._selected_entry(plans)
        running = bool(self.running_provider()) if entry is not None and \
            self._is_current_selection() else False
        signature = json.dumps(
            [self.session(), self._selected, sorted(self._expanded),
             self._detail_visible, running,
             [[item["group"]["folder"], item["group"]["label"],
               [[e["session"], e["conv_title"], e["snap"]] for e in item["entries"]]]
              for item in plans]], sort_keys=True, default=str)
        if not force and signature == self._signature:
            return
        if not force and self.focusWidget() in (self.new_task, self.new_prompt):
            return  # no robar el foco mientras escribe; el timer reintenta
        self._signature = signature
        self._render_repos(plans)
        if entry is None:
            self.session_label.setText("[!] Sin conversación guardada: envía un mensaje o abre una en Conversaciones.")
            self.plan_title.setText("Sin plan")
            self.plan_status.setText(_PLAN_LABELS["empty"])
            self.queue_status.setText("La cola vive por conversación.")
            self._clear(self.tasks_box); self._clear(self.queue_box)
            self.approve_button.setEnabled(False); self.reject_button.setEnabled(False)
            self.plan_detail.setVisible(False)
            return
        snap = entry["snap"]
        conv = entry["conv_title"] or f"{str(entry['session'])[:8]}…"
        self.session_label.setText(
            f"{group['label']} · {_short(conv, 48)} · "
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
        self.plan_detail.setVisible(self._detail_visible)
        self._clear(self.tasks_box)
        if not plan["tasks"]:
            self._insert(self.tasks_box, QLabel("[ ] Sin tareas. El agente propone con plan(proponer) o añade una aquí."))
        for index, task in enumerate(plan["tasks"]):
            self._insert(self.tasks_box, self._task_row(task, index, len(plan["tasks"])))
        pending = [q for q in snap["queue"] if q["status"] == "pending"]
        steers = sum(1 for q in pending if q["kind"] == "steer")
        queues = len(pending) - steers
        self.queue_status.setText(
            f"Siguiente paso: {steers} · Siguiente turno: {queues}")
        self._clear(self.queue_box)
        if not pending:
            self._insert(self.queue_box, QLabel("[>>] Cola vacía. Añade un mensaje o usa /queue <texto>."))
        for index, item in enumerate(pending):
            self._insert(self.queue_box, self._queue_row(item, index, len(pending), running))

    def _render_repos(self, plans):
        self._clear(self.repos_box)
        visible = [item for item in plans if item["entries"] or item["group"]["current"]]
        if not visible:
            self._insert(self.repos_box, QLabel("[=] Ningún repo con planes todavía."))
            return
        for item in visible:
            self._insert(self.repos_box, self._repo_card(item))

    def _repo_card(self, item):
        group, entries = item["group"], item["entries"]
        folder = group["folder"]
        expanded = folder in self._expanded
        card = QFrame()
        box = QVBoxLayout(card)
        box.setContentsMargins(6, 6, 6, 6)
        box.setSpacing(4)
        drafts = sum(1 for e in entries
                     if (e["snap"].get("plan") or {}).get("status") == "draft")
        queued = sum(1 for e in entries for q in e["snap"].get("queue") or []
                     if q.get("status") == "pending")
        label = group["label"]
        if group["repo"] and group["repo"].split("/")[-1] != label:
            label = f"{label} ({group['repo']})"
        text = f"{'[-]' if expanded else '[+]'} {_short(label, 40)} · {len(entries)} " \
               f"{'plan' if len(entries) == 1 else 'planes'}"
        if drafts:
            text += f" · [!] {drafts} borrador"
        if queued:
            text += f" · [>>] {queued} en cola"
        if group["current"]:
            text += " · [=] actual"
        header = QPushButton(text)
        header.setProperty("repo_folder", folder)
        header.setProperty("variant", "ghost")
        header.setToolTip(folder)
        header.setAccessibleName(
            f"{'Contraer' if expanded else 'Desplegar'} planes de {group['label']}")
        header.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        header.clicked.connect(lambda _c=False, f=folder: self.toggle_repo(f))
        box.addWidget(header)
        if expanded:
            if not entries:
                empty = QLabel("    [=] Sin planes en este repo todavía.")
                theme.set_role(empty, "secondary")
                box.addWidget(empty)
            for entry in entries:
                box.addWidget(self._plan_button(group, entry))
        return card

    def _plan_button(self, group, entry):
        plan = entry["snap"].get("plan") or {}
        tasks = plan.get("tasks") or []
        done = sum(1 for t in tasks if t.get("status") == "done")
        selected = self._selected == (group["folder"], entry["session"])
        title = plan.get("title") or "Sin plan"
        conv = entry["conv_title"]
        text = f"    {'[v]' if selected and self._detail_visible else '[>]'} {_short(title, 44)} · " \
               f"{_PLAN_LABELS.get(plan.get('status'), plan.get('status'))} · {done}/{len(tasks)}"
        if conv and conv != title:
            text += f" · {_short(conv, 28)}"
        button = QPushButton(text)
        button.setProperty("plan_session", entry["session"])
        button.setProperty("plan_folder", group["folder"])
        button.setProperty("variant", "accent" if selected and self._detail_visible else "ghost")
        button.setToolTip(f"{title} · {group['folder']}")
        button.setAccessibleName(f"Ver plan {title} de {group['label']}")
        button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        button.clicked.connect(
            lambda _c=False, f=group["folder"], s=entry["session"]: self.select_plan(f, s))
        return button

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
        atts = item.get("attachments") or []
        att_text = (" · [adjunto: " + ", ".join(a.get("name", "archivo") for a in atts) + "]") if atts else ""
        head = QLabel(f"{QUEUE_ICONS[item['kind']]} {index + 1}. {_QUEUE_LABELS[item['kind']]} · {item['text']}{att_text}")
        head.setWordWrap(True)
        box.addWidget(head)
        row = QHBoxLayout()
        other = "queue" if item["kind"] == "steer" else "steer"
        row.addWidget(self._small(f"{QUEUE_ICONS[other]} {_QUEUE_LABELS[other]}",
                                  f"Enviar en el siguiente {'paso' if other == 'steer' else 'turno'}",
                                  lambda: self._run(lambda s, st: st.update_queue(s, item["id"], kind=other))))
        row.addWidget(self._small("[~] Editar", "Editar mensaje en cola",
                                  lambda: self.edit_queue_item(item)))
        row.addWidget(self._small("[^]", "Subir en la cola",
                                  lambda: self._run(lambda s, st: st.move_queue(s, item["id"], -1))))
        row.addWidget(self._small("[v]", "Bajar en la cola",
                                  lambda: self._run(lambda s, st: st.move_queue(s, item["id"], 1))))
        if item["kind"] == "queue":
            send = self._small("[>] Enviar ahora", "Enviar este mensaje ahora",
                               lambda: self.dispatch_requested.emit(item["id"]))
            current = self._is_current_selection()
            send.setEnabled(current and not running)
            send.setToolTip("Enviar ahora" if current and not running else
                            "Espera a que termine el turno; se enviará solo" if running else
                            "Abre esa conversación para enviarlo ahora")
            row.addWidget(send)
        row.addWidget(self._small("[-] Cancelar", "Cancelar mensaje en cola",
                                  lambda: self._run(lambda s, st: st.cancel_queue(s, item["id"]))))
        row.addStretch(1)
        box.addLayout(row)
        return card
