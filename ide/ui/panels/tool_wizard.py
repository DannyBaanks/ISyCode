"""Draft-only chat. Saving and executing a tool are separate user actions."""
import asyncio
import json
from PySide6.QtCore import Qt, QThread
from PySide6.QtWidgets import (QComboBox, QDialog, QFormLayout, QHBoxLayout, QLabel,
                               QLineEdit, QInputDialog, QMessageBox, QPlainTextEdit, QPushButton, QVBoxLayout)
from .. import theme
from core.desktop_tools import parse_mcp

PROMPT = """Eres GUS, asistente de ISyCode para crear herramientas. Habla en el idioma del usuario.
Pregunta para qué necesita la herramienta y qué resultado espera si falta esa información.
Explica brevemente la propuesta y sus efectos. No ejecutes nada, no pidas secretos ni inventes
nombres MCP. Para MCP pide el servidor, herramienta y parámetros reales si no se conocen.
Son recetas fijas sin variables. Responde en JSON con message (texto) y draft (null si hay dudas,
o un objeto con name en snake_case sin prefijo local_, description, kind y command).
Para kind bash, command es una cadena Bash. Para kind mcp, command es un objeto JSON con
server, tool y arguments. Prefiere acciones de lectura y evita incluir credenciales."""


class Request(QThread):
    def __init__(self, operation, parent):
        super().__init__(parent)
        self.operation, self.result = operation, None

    async def perform(self):
        task = asyncio.create_task(self.operation())
        try:
            async with asyncio.timeout(90):
                while not task.done() and not self.isInterruptionRequested():
                    await asyncio.wait([task], timeout=.15)
                if task.done():
                    self.result = task.result()
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    def run(self):
        try:
            asyncio.run(self.perform())
        except (Exception, asyncio.CancelledError):
            self.result = None


class ToolWizard(QDialog):
    def __init__(self, controller, provider, model, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Añadir herramienta · ISyCode")
        self.resize(890, 510)
        self.store = controller.tool_settings.presets
        self.registry = controller.provider_registry
        self.provider, self.model = provider, model
        self.worker = None
        self.closing = False
        self.history = []
        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 18, 20, 18)
        columns = QHBoxLayout()
        columns.setSpacing(20)
        outer.addLayout(columns, 1)
        left, right = QVBoxLayout(), QVBoxLayout()
        columns.addLayout(left, 1)
        columns.addLayout(right, 1)
        for col, title in ((left, "Crear con GUS"), (right, "Tu herramienta")):
            heading = QLabel(title)
            heading.setObjectName("pageTitle")
            col.addWidget(heading)
        caption = QLabel(f"{provider} · {model}" if provider and model else "Selecciona un modelo en el chat para usar GUS.")
        caption.setTextFormat(Qt.TextFormat.PlainText)
        caption.setWordWrap(True)
        theme.set_role(caption, "muted")
        left.addWidget(caption)
        self.chat = QPlainTextEdit()
        self.chat.setReadOnly(True)
        self.chat.setPlainText("GUS\n¿Qué quieres hacer y para qué te serviría? Si ya usas un servidor MCP, dime cuál.\n\nPor ejemplo, «Quiero ver los últimos fallos de CI de mi proyecto con gh».")
        left.addWidget(self.chat, 1)
        self.use = QPushButton("Usar propuesta →")
        self.use.hide()
        self.use.clicked.connect(self.apply_draft)
        left.addWidget(self.use)
        row = QHBoxLayout()
        self.question = QLineEdit()
        self.question.setMaxLength(3000)
        self.question.setPlaceholderText("Describe tu idea sin incluir claves…")
        self.question.returnPressed.connect(self.ask)
        self.send = QPushButton("Enviar")
        self.send.clicked.connect(self.ask)
        self.send.setEnabled(bool(provider and model))
        row.addWidget(self.question, 1)
        row.addWidget(self.send)
        left.addLayout(row)
        form = QFormLayout()
        self.name = QLineEdit()
        self.name.setPlaceholderText("mi_herramienta")
        self.name.setMaxLength(48)
        self.desc = QLineEdit()
        self.desc.setPlaceholderText("Cuándo debe usarla el agente")
        self.desc.setMaxLength(300)
        self.kind = QComboBox()
        self.kind.addItem("Bash del sistema", "bash")
        self.kind.addItem("ISyMCP · llamada fija", "mcp")
        form.addRow("Nombre · local_", self.name)
        form.addRow("Descripción", self.desc)
        form.addRow("Ejecutar con", self.kind)
        right.addLayout(form)
        self.command = QPlainTextEdit()
        theme.set_role(self.command, "mono")
        self.kind.currentIndexChanged.connect(self.refresh_kind)
        right.addWidget(self.command, 1)
        self.search = QPushButton("Buscar en ISyMCP…")
        self.search.clicked.connect(self.discover)
        right.addWidget(self.search)
        self.inspect = QPushButton("Consultar esquema MCP")
        self.inspect.clicked.connect(self.describe)
        right.addWidget(self.inspect)
        self.refresh_kind()
        note = QLabel("Al guardar, la herramienta queda disponible en este proyecto sin ejecutarse. GUS solo recibe los mensajes del chat. Evita guardar claves en el comando.")
        note.setWordWrap(True)
        theme.set_role(note, "muted")
        right.addWidget(note)
        buttons = QHBoxLayout()
        outer.addLayout(buttons)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        buttons.addWidget(self.status, 1)
        cancel = QPushButton("Cancelar")
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        self.save = QPushButton("Guardar herramienta")
        self.save.setProperty("variant", "primary")
        self.save.clicked.connect(self.register)
        buttons.addWidget(self.save)
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)
        self.question.setFocus()

    def refresh_kind(self):
        mcp = self.kind.currentData() == "mcp"
        self.search.setVisible(mcp)
        self.inspect.setVisible(mcp)
        self.command.setPlaceholderText('{"server":"…","tool":"…","arguments":{}}' if mcp else "gh run list --limit 5")

    def start(self, operation, label, callback):
        if self.worker:
            return
        self.status.setText(label)
        self.worker = Request(operation, self)
        for widget in (self.send, self.search, self.inspect, self.save, self.question):
            widget.setEnabled(False)
        self.callback = callback
        self.worker.finished.connect(self.finished_request)
        self.worker.start()

    def finished_request(self):
        worker, self.worker = self.worker, None
        worker.deleteLater()
        if self.closing:
            super().reject()
            return
        for widget in (self.search, self.inspect, self.save, self.question):
            widget.setEnabled(True)
        self.send.setEnabled(bool(self.provider and self.model))
        self.status.clear()
        self.callback(worker.result)
        self.question.setFocus()

    def reject(self):
        if self.worker:
            self.closing = True
            self.worker.requestInterruption()
            self.status.setText("Cancelando…")
            return
        super().reject()

    def ask(self):
        question = self.question.text().strip()
        if self.worker or not question or not self.send.isEnabled():
            return
        self.question.clear()
        self.use.hide()
        self.chat.appendPlainText("\nTú\n" + question)
        self.history.append({"role": "user", "content": question})
        messages = [{"role": "system", "content": PROMPT}, *self.history[-11:]]

        async def generate():
            client = self.registry.get(self.provider, self.model)
            try:
                return (await client.complete(messages, tools=None)).content
            finally:
                await client.close()
        self.start(generate, "GUS está preparando la respuesta…", self.reply)

    def reply(self, text):
        if not text:
            self.status.setText("No llegó respuesta. Revisa la conexión o completa el formulario.")
            self.question.setText(self.history.pop()["content"])
            return
        self.history.append({"role": "assistant", "content": text[:10000]})
        try:
            payload = json.loads(text.strip().strip(chr(96)).removeprefix("json"))
            self.chat.appendPlainText("\nGUS\n" + str(payload["message"]))
            draft = payload.get("draft")
            if not draft:
                return
            if draft["kind"] not in ("bash", "mcp") or not all(isinstance(draft[k], str) for k in ("name", "description")):
                raise ValueError
            command = draft["command"]
            if draft["kind"] == "mcp" and isinstance(command, dict):
                command = json.dumps(command, ensure_ascii=False, indent=2)
            if not isinstance(command, str):
                raise ValueError
            self.draft = (draft["name"], draft["description"], draft["kind"], command)
            self.chat.appendPlainText("\n" + command)
            self.use.show()
        except (ValueError, TypeError, KeyError):
            self.chat.appendPlainText("\nGUS\n" + text[:10000])

    def apply_draft(self):
        name, description, kind, command = self.draft
        if any((self.command.toPlainText(), self.name.text(), self.desc.text())):
            if QMessageBox.question(self, "Reemplazar borrador", "¿Usar la propuesta en lugar de tus campos actuales?",
                                    QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel) != QMessageBox.Yes:
                return
        self.name.setText(name)
        self.desc.setText(description)
        self.kind.setCurrentIndex(self.kind.findData(kind))
        self.command.setPlainText(command)
        self.use.hide()

    def discover(self):
        from core.isymcp_hub_client import ISyMCPHubClient, load_local_mcp_servers
        names = ["Todos los servidores del Hub", *sorted(load_local_mcp_servers())]
        name, ok = QInputDialog.getItem(self, "Catálogo MCP", "Servidor local o nombre del servidor del Hub", names, 0, True)
        if not ok:
            return
        server = None if name == names[0] else name.strip() or None
        async def lookup():
            return await ISyMCPHubClient().discover(server=server, limit=25)
        self.start(lookup, "Consultando herramientas…", lambda result: self.show_tools(server, result))

    def show_tools(self, server, result):
        if not result or not result.get("ok"):
            self.status.setText("No se pudo consultar el catálogo. Revisa ISyMCP.")
            return
        text = str(result.get("text", ""))[:24000]
        try:
            data = json.loads(text)
        except ValueError:
            data = None
        tools = data.get("tools") if isinstance(data, dict) else None
        rows = [t for t in tools if isinstance(t, dict) and t.get("name")] if isinstance(tools, list) else []
        if not rows or not server:
            self.show_schema(result)
            return
        choices = [str(t["name"]) + "  ·  " + str(t.get("description", ""))[:90] for t in rows]
        choice, ok = QInputDialog.getItem(self, "Herramientas de " + server, "Insertar llamada en el editor", choices, 0, False)
        if not ok:
            return
        if self.command.toPlainText().strip() and QMessageBox.question(
            self, "Reemplazar comando", "¿Reemplazar el comando actual por esta llamada?",
            QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel) != QMessageBox.Yes:
            return
        tool = rows[choices.index(choice)]
        self.command.setPlainText(json.dumps({"server": server, "tool": tool["name"], "arguments": {}},
                                            indent=2, ensure_ascii=False))
        self.status.setText("Consulta el esquema para completar los argumentos.")

    def describe(self):
        try:
            spec = parse_mcp(self.command.toPlainText())
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        async def lookup():
            from core.isymcp_hub_client import ISyMCPHubClient
            return await ISyMCPHubClient().describe(spec["server"], spec["tool"])
        self.start(lookup, "Consultando ISyMCP…", self.show_schema)

    def show_schema(self, result):
        if not result or not result.get("ok"):
            self.status.setText("No se pudo consultar el esquema. Revisa el servidor y la herramienta.")
            return
        box = QMessageBox(self)
        box.setText("Respuesta de ISyMCP · abre los detalles para ver el contenido.")
        box.setDetailedText(str(result.get("text", ""))[:24000])
        box.exec()

    def register(self):
        if self.worker:
            return
        try:
            self.key = self.store.add(self.name.text().strip(), self.desc.text().strip(),
                                      self.kind.currentData(), self.command.toPlainText())
        except (ValueError, OSError) as exc:
            self.status.setText(str(exc))
            return
        self.accept()
