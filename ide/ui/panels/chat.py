"""Chat panel: empty state, message bubbles, tool/approval cards and the composer.

All colours come from ui/theme.py (global QSS + DOCUMENT_CSS); widgets here
only declare objectName / dynamic properties.

Features:
- PromptComposer: auto-expanding (1-8 lines), Enter sends, Shift/Alt/Ctrl+Enter
  or Ctrl+J insert a newline, Up/Down walk the prompt history, Esc stops.
- ApprovalCard: human-in-the-loop prompt with a coloured diff; default is reject.
- Markdown rendering with auto-height bubbles (no inner scrollbars).
- Smart auto-scroll: follows the stream only while you are at the bottom.
"""

from __future__ import annotations

import base64
import difflib
import html
import re
import json
import time
from contextlib import contextmanager
from pathlib import Path

from markdown_it import MarkdownIt
from PySide6.QtCore import QBuffer, QIODevice, QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QDesktopServices, QFontMetrics, QGuiApplication, QImage, QKeySequence, QPainter, QPen, QShortcut, QTextBlockFormat, QTextCursor, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QScrollBar,
    QSizePolicy,
    QStackedWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from .. import theme
from ..cat import ComposerLife
from ..icons import icon, model_icon
from ..motion import motion
from ..scenery import FaroCover, ProjectBay
from ..tool_details import command_line, console_html, details_html
from ..tool_presentation import KIND_ORDER, classify_tool, compact_kinds, present_tool


_CODE_BLOCK = re.compile(r"<pre><code[^>]*>(.*?)</code></pre>", re.DOTALL)


def _code_copy_href(code: str) -> str:
    token = base64.urlsafe_b64encode(code.encode("utf-8")).decode("ascii")
    return f"isycode-copy:{token}"


def decode_code_copy_href(href: str) -> str | None:
    if not href.startswith("isycode-copy:"):
        return None
    try:
        return base64.urlsafe_b64decode(href.split(":", 1)[1].encode("ascii")).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return None


def _markdown_parser() -> MarkdownIt:
    """CommonMark plus what models write daily: tables, strikethrough, bare links, line breaks.

    Python-Markdown wants a blank line before every list and four spaces to nest one, and
    no model writes that way: the list came out as one running line.
    """
    parser = MarkdownIt("commonmark", {"html": True, "linkify": True, "breaks": True})
    parser.enable(["table", "strikethrough", "linkify"])
    # Only written-out addresses: "app.py" is a file, not a site in Paraguay.
    parser.linkify.set({"fuzzy_link": False, "fuzzy_email": False})
    # _on_anchor decides what opens; a model just cannot fake the copy button.
    parser.validateLink = lambda url: not url.strip().lower().startswith("isycode-copy:")
    return parser


_MARKDOWN = _markdown_parser()
_TASK_ITEM = re.compile(r"(<li>(?:\s*<p>)?)\[([ xX])\](?=\s)")


def _render_markdown(text: str) -> str:
    body = _TASK_ITEM.sub(lambda m: m.group(1) + ("☐" if m.group(2) == " " else "☑"), _MARKDOWN.render(text))
    def _with_copy(match: re.Match) -> str:
        code = html.unescape(match.group(1))
        return (f'<div class="codeHead"><a href="{_code_copy_href(code)}">Copiar código</a></div>'
                + match.group(0))
    return _CODE_BLOCK.sub(_with_copy, body)


def render_diff_html(text: str) -> str:
    """Colour a unified diff (or plain text) for the approval card."""
    rows = []
    for line in text.splitlines():
        esc = html.escape(line) or "&nbsp;"
        if line.startswith("+") and not line.startswith("+++"):
            rows.append(f'<div style="background:{theme.DIFF_ADD_BG};color:{theme.DIFF_ADD_FG};">{esc}</div>')
        elif line.startswith("-") and not line.startswith("---"):
            rows.append(f'<div style="background:{theme.DIFF_DEL_BG};color:{theme.DIFF_DEL_FG};">{esc}</div>')
        elif line.startswith("@@"):
            rows.append(f'<div style="color:{theme.DIFF_HDR_FG};">{esc}</div>')
        else:
            rows.append(f'<div style="color:{theme.DIFF_CTX_FG};">{esc}</div>')
    return f'<div style="font-family:{theme.MONO};white-space:pre;">{"".join(rows)}</div>'


def unified_diff(old: str, new: str, path: str) -> str:
    return "\n".join(difflib.unified_diff(
        old.splitlines(), new.splitlines(),
        fromfile=f"a/{path}", tofile=f"b/{path}", lineterm="", n=3))


def _shrinkable(label: QLabel) -> QLabel:
    """A wrapping label that never forces its card wider than the column.

    A QLabel's minimum width is its longest unbreakable line (a URL, a JSON
    row, a path). Inside the chat scroll area that minimum grows the whole
    transcript container past the viewport, and with the horizontal bar off
    the card is clipped at the right instead of wrapping. Ignored horizontal
    policy lets the layout hand it the column width; wordWrap does the rest.
    """
    label.setWordWrap(True)
    policy = QSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    # Without this the layout prices the label at one line and squashes the
    # card vertically when the transcript overflows the viewport.
    policy.setHeightForWidth(True)
    label.setSizePolicy(policy)
    return label


class _NameLabel(QLabel):
    """A plain title that shares its row: it asks for the width of its text and yields down to a few letters.

    ``_shrinkable`` asks for nothing, so beside a stretch or an expanding neighbour the
    layout gives it nothing: the text is there and nobody can see it. The hint of a wrapping
    QLabel is no better, it asks for the narrowest shape of the text.
    """

    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setWordWrap(True)
        self.setMinimumWidth(48)
        policy = QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def sizeHint(self) -> QSize:
        width = self.fontMetrics().horizontalAdvance(self.text()) + 2 * self.margin() + 4
        return QSize(width, self.heightForWidth(width))


class AutoTextBrowser(QTextBrowser):
    """Read-only rich text that grows to fit its content (no inner scroll)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setOpenLinks(False)  # _on_anchor decides: a model writes these links
        self.setReadOnly(True)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.document().setDefaultStyleSheet(theme.DOCUMENT_CSS)
        self.document().setDocumentMargin(2)
        self.document().contentsChanged.connect(self._fit)
        self.anchorClicked.connect(self._on_anchor)
        self._drag_chat = None

    def mousePressEvent(self, event) -> None:
        super().mousePressEvent(event)
        if event.button() == Qt.MouseButton.LeftButton and not self.textCursor().hasSelection():
            # The document is full height. Only the enclosing chat can scroll.
            parent = self.parentWidget()
            while parent is not None and not isinstance(parent, ChatPanel):
                parent = parent.parentWidget()
            if parent is not None:
                parent._begin_selection(self, event.globalPosition().toPoint())

    def mouseMoveEvent(self, event) -> None:
        super().mouseMoveEvent(event)
        if self._drag_chat is not None:
            self._drag_chat._selection_point = event.globalPosition().toPoint()

    def mouseReleaseEvent(self, event) -> None:
        if self._drag_chat is not None and event.button() == Qt.MouseButton.LeftButton:
            self._drag_chat._end_selection()
        super().mouseReleaseEvent(event)

    def hideEvent(self, event) -> None:
        if self._drag_chat is not None:
            self._drag_chat._end_selection()
        super().hideEvent(event)

    def _on_anchor(self, url) -> None:
        code = decode_code_copy_href(url.toString())
        if code is not None:
            QGuiApplication.clipboard().setText(code)
        elif url.scheme().lower() in {"https", "http", "mailto"}:
            QDesktopServices.openUrl(url)

    def setMarkdownHtml(self, body: str) -> None:
        # setHtml resets the cursor on each streaming refresh, even the final
        # one. Save offsets (including direction) before replacing the document.
        cursor = self.textCursor()
        anchor, position = cursor.anchor(), cursor.position()
        self.setHtml(body)
        self._fit()
        if anchor != position or self._drag_chat is not None:
            end = self.document().characterCount() - 1
            cursor = self.textCursor()
            cursor.setPosition(min(anchor, end))
            cursor.setPosition(min(position, end), QTextCursor.MoveMode.KeepAnchor)
            self.setTextCursor(cursor)

    def _fit(self) -> None:
        self.document().setTextWidth(max(50, self.viewport().width()))
        height = int(self.document().size().height()) + self.frameWidth() * 2 + 4
        if self.height() != height:
            self.setFixedHeight(height)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit()


class PromptComposer(QPlainTextEdit):
    """Auto-expanding multi-line composer with history, keyboard shortcuts, and image/file paste."""

    submit_requested = Signal(str)
    escape_pressed = Signal()
    image_pasted = Signal(bytes, str)
    files_dropped = Signal(list)
    focus_changed = Signal(bool)
    returnPressed = submit_requested  # backward-compatible alias

    MIN_H = 38
    MAX_H = 180

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("promptComposer")
        self.setAcceptDrops(True)
        self._history: list[str] = []
        self._history_index = -1
        self._current_draft = ""
        self.last_typed = float("-inf")
        self.setPlaceholderText("Pregunta · / comandos · @archivo · !shell · pega una foto…")
        self.setTabChangesFocus(True)
        # Autocompletado de gramática: MainWindow inyecta el proveedor
        # (registro único de comandos + archivos del workspace).
        self._suggestion_provider = None
        self._suggestions: list[dict] = []
        self._suggestion_popup = QListWidget(self.window())
        self._suggestion_popup.setObjectName("composerSuggestions")
        self._suggestion_popup.setWindowFlags(Qt.WindowType.ToolTip)
        self._suggestion_popup.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._suggestion_popup.setMouseTracking(True)
        self._suggestion_popup.hide()
        self._suggestion_popup.itemClicked.connect(
            lambda item: self._accept_suggestion(self._suggestion_popup.row(item)))
        self.textChanged.connect(self._adjust_height)
        self.textChanged.connect(self._refresh_suggestions)
        self.cursorPositionChanged.connect(self._refresh_suggestions)
        self.setFixedHeight(self.MIN_H)

    def focusInEvent(self, event) -> None:  # noqa: N802 (Qt API)
        super().focusInEvent(event)
        self.focus_changed.emit(True)

    def focusOutEvent(self, event) -> None:  # noqa: N802 (Qt API)
        self._hide_suggestions()
        super().focusOutEvent(event)
        self.focus_changed.emit(False)

    def canInsertFromMimeData(self, source) -> bool:
        if source.hasImage() or source.hasUrls():
            return True
        return super().canInsertFromMimeData(source)

    def insertFromMimeData(self, source) -> None:
        if source.hasUrls():
            paths = [u.toLocalFile() for u in source.urls() if u.isLocalFile() and u.toLocalFile()]
            if paths:
                self.files_dropped.emit(paths)
                return
        if source.hasImage():
            img = source.imageData()
            if isinstance(img, QImage) and not img.isNull():
                buf = QBuffer()
                buf.open(QIODevice.OpenModeFlag.WriteOnly)
                img.save(buf, "PNG")
                raw = bytes(buf.data())
                if raw:
                    self.image_pasted.emit(raw, f"captura_{int(time.time())}.png")
                    return
        super().insertFromMimeData(source)

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasUrls() or event.mimeData().hasImage():
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dropEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            paths = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile() and u.toLocalFile()]
            if paths:
                self.files_dropped.emit(paths)
                event.acceptProposedAction()
                return
        super().dropEvent(event)

    def _adjust_height(self) -> None:
        lines = max(1, self.document().lineCount())
        line_h = self.fontMetrics().lineSpacing()
        target = max(self.MIN_H, min(self.MAX_H, int(lines * line_h + 20)))
        if self.height() != target:
            self.setFixedHeight(target)

    # --- autocompletado / @ ! -------------------------------------------
    def set_suggestion_provider(self, provider) -> None:
        self._suggestion_provider = provider

    def suggestions_visible(self) -> bool:
        return self._suggestion_popup.isVisible()

    def _refresh_suggestions(self) -> None:
        if self._suggestion_provider is None or not self.hasFocus():
            self._hide_suggestions(); return
        try:
            rows = self._suggestion_provider(
                self.toPlainText(), self.textCursor().position()) or []
        except Exception:
            rows = []
        self._suggestions = list(rows)[:12]
        if not self._suggestions:
            self._hide_suggestions(); return
        popup = self._suggestion_popup
        popup.clear()
        for row in self._suggestions:
            detail = row.get("detail", "")
            label = row.get("label", "") + (f"  ·  {detail}" if detail else "")
            item = QListWidgetItem(label)
            item.setToolTip(detail or label)
            popup.addItem(item)
        popup.setCurrentRow(0)
        width = max(320, min(640, self.width()))
        height = min(320, 8 + 30 * len(self._suggestions))
        popup.setFixedSize(width, height)
        anchor = self.mapToGlobal(QPoint(0, 0))
        popup.move(anchor.x(), max(0, anchor.y() - height - 6))
        popup.show(); popup.raise_()

    def _hide_suggestions(self) -> None:
        self._suggestions = []
        self._suggestion_popup.hide()

    def _move_suggestion(self, delta: int) -> bool:
        if not self.suggestions_visible() or not self._suggestions:
            return False
        row = self._suggestion_popup.currentRow()
        row = max(0, min(len(self._suggestions) - 1, row + delta))
        self._suggestion_popup.setCurrentRow(row)
        return True

    def _accept_suggestion(self, index: int | None = None) -> bool:
        if not self.suggestions_visible() or not self._suggestions:
            return False
        if index is None:
            index = self._suggestion_popup.currentRow()
        if not 0 <= index < len(self._suggestions):
            return False
        row = self._suggestions[index]
        start, end = int(row.get("start", 0)), int(row.get("end", 0))
        insert = str(row.get("insert", ""))
        cursor = self.textCursor()
        cursor.setPosition(max(0, min(start, len(self.toPlainText()))))
        cursor.setPosition(max(0, min(end, len(self.toPlainText()))),
                           QTextCursor.MoveMode.KeepAnchor)
        cursor.insertText(insert)
        self.setTextCursor(cursor)
        self._hide_suggestions()
        self.setFocus()
        return True

    def keyPressEvent(self, event) -> None:
        key = event.key()
        mods = event.modifiers()
        if self.suggestions_visible():
            if key == Qt.Key.Key_Down and self._move_suggestion(1):
                event.accept(); return
            if key == Qt.Key.Key_Up and self._move_suggestion(-1):
                event.accept(); return
            if key in (Qt.Key.Key_Tab, Qt.Key.Key_Return, Qt.Key.Key_Enter):
                # Enter solo completa si el token aún no es exacto; si ya es
                # el comando completo, Enter envía (como la TUI).
                row = self._suggestions[self._suggestion_popup.currentRow()]                     if self._suggestions else {}
                exact = self.toPlainText().strip() == str(row.get("insert", "")).strip()
                if key == Qt.Key.Key_Tab or not exact:
                    if self._accept_suggestion():
                        event.accept(); return
            if key == Qt.Key.Key_Escape:
                self._hide_suggestions(); event.accept(); return
        if event.text().isprintable() and event.text():
            self.last_typed = time.monotonic()
        newline_mods = (Qt.KeyboardModifier.ShiftModifier | Qt.KeyboardModifier.AltModifier
                        | Qt.KeyboardModifier.ControlModifier)

        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if mods & newline_mods:
                self.insertPlainText("\n")
                event.accept()
                return
            text = self.toPlainText().strip()
            if text:
                self._record_history(text)
                self.submit_requested.emit(text)
            event.accept()
            return
        if key == Qt.Key.Key_J and mods & Qt.KeyboardModifier.ControlModifier:
            self.insertPlainText("\n")
            event.accept()
            return
        if key == Qt.Key.Key_Escape:
            self.escape_pressed.emit()
            event.accept()
            return

        cursor = self.textCursor()
        if key == Qt.Key.Key_Up and (cursor.blockNumber() == 0 or not self.toPlainText()):
            if self._navigate_history(-1):
                event.accept()
                return
        elif key == Qt.Key.Key_Down and (
                cursor.blockNumber() == self.document().blockCount() - 1 or not self.toPlainText()):
            if self._navigate_history(1):
                event.accept()
                return
        super().keyPressEvent(event)

    def _record_history(self, prompt: str) -> None:
        if not self._history or self._history[-1] != prompt:
            self._history.append(prompt)
        self._history_index = -1
        self._current_draft = ""

    def _navigate_history(self, delta: int) -> bool:
        if not self._history:
            return False
        if self._history_index == -1:
            if delta > 0:
                return False
            self._current_draft = self.toPlainText()
            self._history_index = len(self._history) - 1
        else:
            new_idx = self._history_index + delta
            if new_idx >= len(self._history):
                self._history_index = -1
                self.setPlainText(self._current_draft)
                self.moveCursor(QTextCursor.MoveOperation.End)
                return True
            if new_idx < 0:
                return False
            self._history_index = new_idx
        self.setPlainText(self._history[self._history_index])
        self.moveCursor(QTextCursor.MoveOperation.End)
        return True

    def text(self) -> str:
        return self.toPlainText()


def _diff_counts(diff: str) -> tuple[int, int]:
    """Lines added and removed in a unified diff, headers excluded."""
    added = removed = 0
    for line in (diff or "").splitlines():
        if line.startswith("+") and not line.startswith("+++"):
            added += 1
        elif line.startswith("-") and not line.startswith("---"):
            removed += 1
    return added, removed


#: Actions that do not edit a file say what they are instead of "Editar archivo +0 −0".
_APPROVAL_TITLES = {"gus_model": "GUS · ¿Quién hace esta tarea?", "browser": "Navegador del agente", "iphone": "iPhone del agente", "subagent": "Subagente",
                    "mcp": "Herramienta de ISyMCP", "memory_disclosure": "Compartir memoria", "plan": "Cambiar el plan"}


class ApprovalCard(QFrame):
    """Card shown when an agent action needs operator permission."""

    decision_made = Signal(object)
    typed = Signal(str)  # someone started writing while the card had the keyboard

    #: After taking the keyboard from the composer, Y and N wait this long: a letter
    #: already on its way to a message must not decide anything.
    KEYS_AFTER_MS = 700

    def __init__(self, approval_id: str, tool_name: str, arguments: dict, diff: str,
                 parent=None, origin: str = ""):
        super().__init__(parent)
        self.setObjectName("approvalCard")
        self.approval_id = approval_id
        self.tool_name = tool_name
        self.arguments = arguments
        self.diff = diff
        # Qué conversación pide esto: con turnos en paralelo la tarjeta
        # puede aparecer viendo otra conversación; debe decir de quién es.
        self.origin = origin
        self._decided = False
        self._keys_ready = True
        self._compact_mode = False
        self._approval_shortcuts = []
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._build()

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self._layout = layout
        command = self.arguments.get("approval_kind") == "command"
        action = _APPROVAL_TITLES.get(self.arguments.get("approval_kind"))
        self._approval_shortcuts = [QShortcut(QKeySequence(key), self) for key in ("Y", "N", "Esc")]
        for shortcut in self._approval_shortcuts:
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._approval_shortcuts[0].activated.connect(lambda: self._choose(True))
        self._approval_shortcuts[1].activated.connect(lambda: self._choose(False))
        self._approval_shortcuts[2].activated.connect(lambda: self._choose(False))

        paths = self.arguments.get("paths", [])
        file_target = str(self.arguments.get("path") or ", ".join(Path(p).name for p in paths) or "archivo")
        cwd = str(self.arguments.get("cwd", ".") or ".")

        # Header: what, how much and where on the left; the decision on the right.
        head = QWidget(self)
        header = QHBoxLayout(head)
        header.setContentsMargins(14, 10, 10, 10)
        header.setSpacing(8)
        self._header_row = header
        added0, removed0 = _diff_counts(self.diff) if not command else (0, 0)
        if command or action:
            title_text = "Ejecutar comando" if command else action
        elif self.tool_name in {"write", "edit"} or self.arguments.get("approval_kind") in {None, "files"}:
            # WRITE nuevo / EDIT solo agrega / DIFF reemplaza o borra.
            if "before_sha256" in self.arguments and self.arguments.get("before_sha256") is None:
                title_text = f"[|=+] WRITE · Crear {Path(file_target).name if not paths else file_target}"
            elif removed0:
                title_text = f"[|=~] DIFF · Editar {Path(file_target).name if not paths else file_target}"
            elif added0:
                title_text = f"[|=>] EDIT · Agregar a {Path(file_target).name if not paths else file_target}"
            else:
                kind, icon = classify_tool(self.tool_name, self.arguments)
                name = Path(file_target).name if not paths else file_target
                title_text = f"{icon} {kind} · {name}" if kind != "OTHER" else f"Editar {name}"
        else:
            title_text = f"Editar {Path(file_target).name if not paths else file_target}"
        title = _NameLabel(title_text)
        title.setObjectName("approvalTitle")
        title.setToolTip(cwd if command else action or file_target)
        self._title_label = title
        header.addWidget(title)
        added, removed = _diff_counts(self.diff) if not command else (0, 0)
        # With a parent from the start: showing a loose label opens it as a tiny window that
        # takes the keyboard away from the IDE for an instant.
        self.stats_label = QLabel(
            f"<span style='color:{theme.OK}'>+{added}</span>&nbsp;&nbsp;<span style='color:{theme.ERR}'>−{removed}</span>", head)
        self.stats_label.setObjectName("approvalStats")
        self.stats_label.setTextFormat(Qt.TextFormat.RichText)
        self.stats_label.setVisible(not command and not action and bool(self.diff))
        header.addWidget(self.stats_label)
        where = "en la carpeta del proyecto" if cwd in {".", ""} else f"en {cwd}"
        self._target_text = where if command else ""
        self.target_label = QLabel(self._target_text, head)
        self.target_label.setObjectName("approvalTarget")
        self.target_label.setTextFormat(Qt.TextFormat.PlainText)
        self.target_label.setVisible(command)
        self.target_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.target_label.setMinimumWidth(40)
        header.addWidget(self.target_label, 1)
        header.addStretch(1)
        self.status_badge = QLabel("Esperando tu aprobación")
        self.status_badge.setToolTip("Y aprueba · N o Esc rechaza")
        self.status_badge.setObjectName("approvalBadge")
        self.status_badge.setVisible(False)
        header.addWidget(self.status_badge)

        self._actions = QWidget(self)
        row = QHBoxLayout(self._actions)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        self._action_row = row
        self.review_button = None
        if not command:
            self.review_button = QPushButton("Ver completo")
            self.review_button.setProperty("variant", "ghost")
            self.review_button.setToolTip("Abrir el texto completo en una ventana de lectura")
            self.review_button.clicked.connect(self._review_diff)
            row.addWidget(self.review_button)
        self.reject_button = QPushButton("Rechazar")
        self.reject_button.setProperty("variant", "danger")
        self.reject_button.setToolTip("Rechazar · N o Esc")
        self.reject_button.setDefault(True)
        self.reject_button.clicked.connect(lambda: self._choose(False))
        self.always_button = None
        if command and not self.arguments.get("ask_every_time"):
            self.always_button = QPushButton("Permitir siempre")
            self.always_button.setToolTip(
                "Permite este mismo comando en este proyecto sin volver a preguntar. Puedes quitarlo en Ajustes.")
            self.always_button.clicked.connect(lambda: self._choose("always"))
        self.approve_button = QPushButton("Permitir" if command else "Aprobar")
        self.approve_button.setProperty("variant", "primary")
        self.approve_button.setToolTip(("Permitir una vez" if command else "Aprobar esta acción" if action else "Aprobar este cambio") + " · Y")
        self.approve_button.clicked.connect(lambda: self._choose(True))
        row.addWidget(self.reject_button)
        if self.always_button is not None:
            row.addWidget(self.always_button)
        row.addWidget(self.approve_button)
        self._actions.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._wide_need = max(560, title.sizeHint().width() + self._actions.sizeHint().width() + 160)
        header.addWidget(self._actions)
        layout.addWidget(head)
        self.origin_label = QLabel(f"Conversación: {self.origin}" if self.origin else "", self)
        self.origin_label.setObjectName("approvalOrigin")
        self.origin_label.setTextFormat(Qt.TextFormat.PlainText)
        self.origin_label.setContentsMargins(14, 0, 14, 6)
        _shrinkable(self.origin_label)
        theme.set_role(self.origin_label, "muted")
        self.origin_label.setVisible(bool(self.origin))
        layout.addWidget(self.origin_label)

        detail = self.diff or json.dumps(self.arguments, indent=2, ensure_ascii=False)
        if command:
            argv = self.arguments.get("argv", self.arguments.get("command", ""))
            shown = " ".join(str(a) for a in argv) if isinstance(argv, list) else str(argv or detail)
            detail = "$ " + shown
        self.detail_view = QTextBrowser()
        self.detail_view.setObjectName("approvalDiff")
        self.detail_view.setHtml(render_diff_html(detail))
        lines = detail.count("\n") + 1
        self.detail_view.setFixedHeight(min(260, max(40, lines * 18 + 16)))
        layout.addWidget(self.detail_view)
        if self.arguments.get("approval_kind") == "gus_model":
            from ..gus_tasks import ModelChoice
            self.detail_view.setPlainText(detail)
            self.detail_view.setFixedHeight(94)
            self.model_choice = ModelChoice(self.arguments["gus_choices"], self.approve_button)
            layout.addWidget(self.model_choice)

        # Technical identity stays one click away instead of on the card.
        base = self.arguments.get("executable_sha256") if command else self.arguments.get("before_sha256")
        argv = self.arguments.get("argv", self.arguments.get("command", ""))
        profile = self.arguments.get("profile", self.arguments.get("sandbox_profile", "predeterminado"))
        technical = QWidget(self)
        technical_layout = QVBoxLayout(technical)
        technical_layout.setContentsMargins(14, 0, 14, 8)
        path_label = QLabel(("Carpeta: " + cwd) if command else f"Herramienta: {self.tool_name}" if action
                            else ("Archivo: " + file_target))
        path_label.setTextFormat(Qt.TextFormat.PlainText)
        _shrinkable(path_label)
        theme.set_role(path_label, "muted")
        self._path_label = path_label
        technical_layout.addWidget(path_label)
        base_label = QLineEdit(f"SHA-256 {'del ejecutable' if command else 'de la base'}: {base or ('varias bases en el diff' if paths else 'archivo nuevo')}")
        base_label.setReadOnly(True)
        theme.set_role(base_label, "mono")
        if action:
            base_label.hide()   # never show() here: without a parent yet it would open a window of its own
        technical_layout.addWidget(base_label)
        if command:
            argv_label = QLabel("Argumentos: " + (json.dumps(argv, ensure_ascii=False) if isinstance(argv, (list, dict)) else str(argv)))
            _shrinkable(argv_label)
            theme.set_role(argv_label, "muted")
            technical_layout.addWidget(argv_label)
            profile_label = QLabel("Perfil del aislamiento: " + str(profile))
            theme.set_role(profile_label, "muted")
            technical_layout.addWidget(profile_label)
        technical.setVisible(False)
        details = QPushButton("Detalles ▸")
        self._base_details = details
        details.setProperty("variant", "ghost")
        details.setAccessibleName("Detalles técnicos")
        details.setToolTip("Mostrar carpeta, SHA-256, argumentos y perfil")
        details.clicked.connect(lambda: self._toggle_technical_details(technical, details))
        footer = QHBoxLayout()
        footer.setContentsMargins(8, 2, 8, 4)
        footer.addWidget(details)
        footer.addStretch(1)
        self._footer_row = footer
        layout.addLayout(footer)
        # In narrow columns the decision gets its own row under the diff.
        self._narrow_row = QHBoxLayout()
        self._narrow_row.setContentsMargins(8, 0, 8, 8)
        self._narrow_row.addStretch(1)
        layout.addLayout(self._narrow_row)
        layout.addWidget(technical)

    def _toggle_technical_details(self, widget, button) -> None:
        visible = not widget.isVisible()
        widget.setVisible(visible)
        button.setText("Detalles ▾" if visible else "Detalles ▸")

    def _toggle_more_actions(self) -> None:
        visible = not self.always_button.isVisible()
        self.always_button.setVisible(visible)
        self.more_actions_button.setText("Más opciones ▾" if visible else "Más opciones ▸")

    def take_keyboard(self) -> None:
        """Y, N and Esc answer here without a click. Any other letter goes back to the composer."""
        self._keys_ready = False
        for shortcut in self._approval_shortcuts[:2]:
            shortcut.setEnabled(False)
        QTimer.singleShot(self.KEYS_AFTER_MS, self, self._ready_keys)
        self.reject_button.setFocus()

    def _ready_keys(self) -> None:
        self._keys_ready = True
        for shortcut in self._approval_shortcuts[:2]:
            shortcut.setEnabled(not self._decided)

    def keyPressEvent(self, event) -> None:
        focus = QApplication.focusWidget()
        if isinstance(focus, (QPlainTextEdit, QLineEdit)):
            super().keyPressEvent(event)
            return
        plain = event.modifiers() in (Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.ShiftModifier)
        text = event.text()
        if plain and not self._decided and text.strip() and text.isprintable():
            if text.lower() not in {"y", "n"}:
                self.typed.emit(text)
                event.accept()
                return
            if not self._keys_ready:
                event.accept()
                return
        if event.modifiers() == Qt.KeyboardModifier.NoModifier and not self._decided:
            key = event.key()
            if key == Qt.Key.Key_Y:
                self._choose(True)
                event.accept()
                return
            if key in (Qt.Key.Key_N, Qt.Key.Key_Escape):
                self._choose(False)
                event.accept()
                return
        super().keyPressEvent(event)

    def _review_diff(self):
        from PySide6.QtWidgets import QDialog
        dialog = QDialog(self)
        dialog.setWindowTitle("Revisar cambios propuestos")
        dialog.resize(900, 620)
        box = QVBoxLayout(dialog)
        description = QLabel("Esta vista es de lectura. Aprobar y rechazar siguen en la tarjeta original.")
        description.setWordWrap(True)
        box.addWidget(description)
        view = QTextBrowser()
        view.setObjectName("approvalDiff")
        view.setHtml(render_diff_html(self.diff))
        box.addWidget(view, 1)
        close = QPushButton("Volver a la conversación")
        close.clicked.connect(dialog.close)
        box.addWidget(close)
        dialog.show()

    def set_compact(self, compact):
        self._compact_mode = compact
        # Room for the title plus the buttons (measured once, full labels); otherwise they go under the diff.
        narrow = compact or self.width() < self._wide_need
        state = narrow
        if getattr(self, "_applied_compact_state", None) == state:
            return
        self._applied_compact_state = state
        focused = next((button for button in self._actions.findChildren(QPushButton) if button.hasFocus()), None)
        # Narrow columns: the decision moves under the diff so no button is clipped.
        if narrow:
            self._header_row.removeWidget(self._actions)
            self._narrow_row.addWidget(self._actions)
        else:
            self._narrow_row.removeWidget(self._actions)
            self._header_row.addWidget(self._actions)
        if self.review_button is not None:
            self.review_button.setVisible(not narrow and not self._decided)
        if self.always_button is not None:
            self.always_button.setText("Siempre" if narrow else "Permitir siempre")
        self._actions.setVisible(not self._decided)
        if focused is not None:  # changing rows changes its parent, and Qt drops the focus
            focused.setFocus()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.set_compact(self._compact_mode)
        if self._target_text:
            metrics = self.target_label.fontMetrics()
            elided = metrics.elidedText(self._target_text, Qt.TextElideMode.ElideRight, max(20, self.target_label.width()))
            if elided != self.target_label.text():
                self.target_label.setText(elided)

    def _choose(self, approved: bool | str) -> None:
        if self._decided:
            return
        if hasattr(self, "model_choice") and approved:
            if approved is True:
                approved = self.model_choice.value()
            if not approved or approved not in self.model_choice.pairs:
                return
        self._decided = True
        # Where the diff was, so its lines can leave from there.
        self.last_place = QRect(self.detail_view.mapTo(self.window(), QPoint(0, 0)), self.detail_view.size())
        for shortcut in self._approval_shortcuts:
            shortcut.setEnabled(False)
        self.approve_button.setEnabled(False)
        self.reject_button.setEnabled(False)
        if self.always_button is not None:
            self.always_button.setEnabled(False)
        self.status_badge.setText("Permitido en este proyecto" if approved == "always" else "Aprobado" if approved else "Rechazado")
        self.status_badge.setVisible(True)
        self.setProperty("decision", "approved" if approved else "rejected")
        self._collapse_decided(approved=bool(approved))
        theme.repolish(self)
        for child in self.findChildren(QLabel):
            theme.repolish(child)
        self.decision_made.emit(approved)

    def _collapse_decided(self, *, approved: bool = False) -> None:
        """Hide approved cards (the ToolCard already records execution) and compact rejected/expired ones."""
        self._decided_expanded = False
        if hasattr(self, "model_choice"):
            self.model_choice.hide()
        self.detail_view.hide()
        self.approve_button.hide()
        self.reject_button.hide()
        if self.always_button is not None:
            self.always_button.hide()
        if self.review_button is not None:
            self.review_button.hide()
        if hasattr(self, "_path_label"):
            self._path_label.hide()
        self._base_details.hide()
        self._actions.hide()
        if approved:
            self.hide()
            return
        if hasattr(self, "_title_label"):
            self._title_label.setText("Propuesta rechazada")
        if not hasattr(self, "_toggle_details_btn"):
            btn = QPushButton("Detalles ▸", self)
            btn.setProperty("variant", "ghost")
            def _toggle():
                self._decided_expanded = not self._decided_expanded
                self.detail_view.setVisible(self._decided_expanded)
                btn.setText("Ocultar ▾" if self._decided_expanded else "Detalles ▸")
            btn.clicked.connect(_toggle)
            self._header_row.addWidget(btn)
            self._toggle_details_btn = btn

    def expire(self) -> None:
        if self._decided:
            return
        self._decided = True
        self.approve_button.setEnabled(False)
        self.reject_button.setEnabled(False)
        if self.always_button is not None:
            self.always_button.setEnabled(False)
        self.status_badge.setText("El turno terminó sin aplicarla")
        self.status_badge.setVisible(True)
        self._collapse_decided()


CONSOLE_LINES = 6   # of the output, on the card itself


class ToolCard(QFrame):
    """Compact tool-call card with expandable details."""

    kind_changed = Signal()

    def __init__(self, tool_name: str, arguments: dict, parent=None):
        super().__init__(parent)
        self.setObjectName("toolCard")
        self.setProperty("state", "running")
        self._expanded = False
        self._tool_name = tool_name
        self._arguments = arguments
        self._result: str | None = None
        self._success = True
        self.kind, self.kind_icon = classify_tool(tool_name, arguments)
        # The card takes the reading column's width, never the longest line's.
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self._build()

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 10, 8)
        layout.setSpacing(6)
        self.setStyleSheet(f"""
            QFrame#toolCard {{ background: {theme.SURFACE}; border: 1px solid {theme.BORDER_SOFT};
                               border-radius: 12px; }}
            QFrame#toolCard:hover {{ border-color: {theme.BORDER}; }}
            QLabel#actionTitle {{ font-weight: 600; font-size: 13px; }}
            QLabel#actionContext {{ color: {theme.TEXT_DIM}; font-size: 12px; }}
        """)
        top = QHBoxLayout()
        top.setSpacing(10)
        glyph = QLabel()
        kind = ("mcp" if "mcp" in self._tool_name else "terminal" if self._tool_name in {"run_command", "bash", "host_bash"} or self._tool_name.startswith("local_")
                else "search" if self._tool_name in {"grep", "glob"} else "tools")
        glyph.setPixmap(icon(kind, color=theme.ACCENT).pixmap(18, 18))
        top.addWidget(glyph)
        self.header_label = QLabel()
        self.header_label.setTextFormat(Qt.TextFormat.PlainText)
        self.header_label.setObjectName("actionTitle")
        _shrinkable(self.header_label)
        self.header_label.setToolTip(self._tool_name)
        top.addWidget(self.header_label, 1)
        self.status_label = QLabel()
        self.status_label.setTextFormat(Qt.TextFormat.PlainText)
        # At most 22 characters: it keeps its full width and the title gives way.
        self.status_label.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Preferred)
        top.addWidget(self.status_label)
        self.expand_button = QPushButton("Ver diff ▸" if self.kind in {"WRITE", "EDIT", "DIFF"} else "Detalles ▸")
        self.expand_button.setProperty("variant", "ghost")
        self.expand_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.expand_button.clicked.connect(self._toggle_expand)
        top.addWidget(self.expand_button)
        layout.addLayout(top)
        self.args_label = QLabel()
        self.args_label.setTextFormat(Qt.TextFormat.PlainText)
        self.args_label.setObjectName("actionContext")
        self.args_label.setContentsMargins(28, 0, 0, 2)
        _shrinkable(self.args_label)
        self.args_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.args_label)
        self._present(present_tool(self._tool_name, self._arguments), "idle")

        # The end of what a command printed, as a terminal leaves it. The whole output is in Detalles.
        self.console = QLabel()
        self.console.setTextFormat(Qt.TextFormat.RichText)
        self.console.setObjectName("consolePreview")
        self.console.setStyleSheet(f"QLabel#consolePreview {{ background: {theme.BG}; border-radius: 6px; padding: 8px 10px;"
                                   f" font-family: {theme.MONO}; font-size: 12px; }}")
        _shrinkable(self.console)
        self.console.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.console.hide()
        layout.addWidget(self.console)

        self.details = QWidget()
        box = QVBoxLayout(self.details)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(4)
        self.detail_area = QTextBrowser()
        self.detail_area.setOpenLinks(False)
        self.detail_area.setObjectName("toolDetails")
        self.detail_area.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.detail_area.setMinimumHeight(220)
        self.detail_area.setMaximumHeight(420)
        box.addWidget(self.detail_area)
        self.raw_button = QPushButton("Ver JSON")
        self.raw_button.setProperty("variant", "ghost")
        self.raw_button.setCheckable(True)
        self.raw_button.setToolTip("Los datos originales, tal como los guarda el IDE")
        self.raw_button.toggled.connect(self._show_details)
        box.addWidget(self.raw_button, 0, Qt.AlignmentFlag.AlignRight)
        self.details.setVisible(False)
        self._event: dict = {}
        self._show_details()
        layout.addWidget(self.details)

    def _present(self, view, tone):
        title = view["title"]
        context = view["summary"].removeprefix(title + " · ")
        for suffix in (" · ejecutando…", " · completado"):
            context = context.removesuffix(suffix)
        if context in ("ejecutando…", "completado", "salida disponible en Detalles", view["status"].lstrip("✗ ")):
            context = ""
        if self._tool_name == "isycode_mcp_discover":
            title = "Buscar herramientas MCP"
            server = self._arguments.get("server") or "Todos los servidores"
            query = self._arguments.get("query")
            context = " ".join(str(server).split())[:80]
            if query:
                context += "  ·  " + " ".join(str(query).split())[:120]
        elif self._tool_name == "isycode_mcp_servers":
            title = "Comprobar ISyMCP Hub"
        self.header_label.setText(title)
        status = view["status"]
        if tone == "err":
            reason = status.removeprefix("✗ ")
            status = "✗ Falló"
            if reason and reason != "falló · consulta Detalles" and reason not in context:
                context = " · ".join(filter(None, (context, reason)))
            context = context.removesuffix(" · falló · consulta Detalles")
        elif len(status) > 22:
            status = "✓ Completada"
        self.status_label.setText(status)
        self.status_label.setToolTip(view["status"])
        theme.set_role(self.status_label, "pill", tone)
        self.args_label.setText(context)
        self.args_label.setVisible(bool(context))

    def _toggle_expand(self) -> None:
        self._expanded = not self._expanded
        self.details.setVisible(self._expanded)
        self.console.setVisible(bool(self.console.text()) and not self._expanded)
        self.expand_button.setText("Ocultar ▾" if self._expanded else "Ver diff ▸" if self.kind in {"WRITE", "EDIT", "DIFF"} else "Detalles ▸")

    def set_result(self, success: bool, stdout: str = "", stderr: str = "", evidence: dict | None = None, *, cancelled: bool = False, error_code: str = "", returncode=None, presentation: dict | None = None, stdout_truncated=False, stderr_truncated=False) -> None:
        self._success = success
        self._result = stdout or stderr
        self.setProperty("state", "cancelled" if cancelled else "ok" if success else "fail")
        kind, icon = classify_tool(self._tool_name, self._arguments, evidence)
        if kind != self.kind:
            self.kind, self.kind_icon = kind, icon
            self.kind_changed.emit()
            presentation = None
        view = presentation or present_tool(self._tool_name, self._arguments, {
            "evidence": evidence,
            "success": success, "stdout": stdout, "stderr": stderr,
            "error_code": "CANCELLED" if cancelled else error_code, "returncode": returncode})
        self._present(view, "warn" if cancelled else "ok" if success else "err")
        self._event = {"success": success, "returncode": returncode, "error_code": error_code, "stdout": stdout, "stderr": stderr,
                       "stdout_truncated": stdout_truncated, "stderr_truncated": stderr_truncated, "evidence": evidence or {}}
        self._show_details()
        self._show_console()

    def _show_details(self, _checked=False) -> None:
        raw = self.raw_button.isChecked()
        self.raw_button.setText("Ver ordenado" if raw else "Ver JSON")
        if raw:
            self.detail_area.setPlainText(json.dumps({"tool": self._tool_name, "arguments": self._arguments, **self._event},
                                                     indent=2, ensure_ascii=False, default=str))
        else:
            self.detail_area.setHtml(details_html(self._tool_name, self._arguments, done=bool(self._event), **self._event))

    def _show_console(self) -> None:
        if not command_line(self._tool_name, self._arguments) and not self._tool_name.startswith("local_"):
            return
        lines = [line for text in (self._event["stdout"], self._event["stderr"]) if text.strip()
                 for line in text.strip("\n").split("\n")]
        shown = lines[-CONSOLE_LINES:]
        content = console_html("\n".join(line if len(line) <= 400 else line[:400] + "…" for line in shown))
        if len(lines) > len(shown):
            content = f'<span style="color:{theme.TEXT_FAINT}">… {len(lines) - len(shown)} líneas más en Detalles</span>\n' + content
        self.console.setText(f'<pre style="margin:0; white-space:pre-wrap;">{content}</pre>' if shown else "")
        self.console.setVisible(bool(shown) and not self._expanded)


class MessageActionsBar(QWidget):
    """Hover actions for one message: copy, share, retry, branch, more.

    Copy/share/export are handled here from the text provider; retry and
    branch are signals the panel wires to the conversation history.
    """

    retry_requested = Signal()
    branch_requested = Signal()

    def __init__(self, text_provider, parent=None):
        super().__init__(parent)
        self._text_provider = text_provider
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(2)
        self._buttons: dict[str, QPushButton] = {}
        for key, label, tip in (
            ("copy", "Copiar", "Copiar el mensaje en Markdown"),
            ("share", "Compartir", "Copiar el mensaje listo para pegar en otro lado"),
            ("retry", "Reintentar", "Reenviar este mensaje en esta misma conversación, debajo del fallo"),
            ("branch", "Ramificar", "Seguir desde aquí en una conversación nueva"),
        ):
            btn = QPushButton(label)
            btn.setProperty("variant", "ghost")
            btn.setObjectName("messageAction")
            btn.setToolTip(tip)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            row.addWidget(btn)
            self._buttons[key] = btn
        self._buttons["copy"].clicked.connect(lambda: self._copy("Copiado ✓"))
        self._buttons["share"].clicked.connect(lambda: self._copy("Listo para pegar ✓"))
        self._buttons["retry"].clicked.connect(self.retry_requested.emit)
        self._buttons["branch"].clicked.connect(self.branch_requested.emit)
        more = QPushButton("…")
        more.setProperty("variant", "ghost")
        more.setObjectName("messageAction")
        more.setToolTip("Más opciones")
        more.setCursor(Qt.CursorShape.PointingHandCursor)
        more.clicked.connect(self._show_menu)
        row.addWidget(more)
        self.more_button = more
        row.addStretch(1)
        self._feedback_timer = QTimer(self)
        self._feedback_timer.setSingleShot(True)
        self._feedback_timer.timeout.connect(self._reset_labels)

    def _reset_labels(self) -> None:
        self._buttons["copy"].setText("Copiar")
        self._buttons["share"].setText("Compartir")

    def _copy(self, feedback: str) -> None:
        text = self._text_provider() or ""
        QGuiApplication.clipboard().setText(text)
        key = "copy" if feedback.startswith("Copiado") else "share"
        self._buttons[key].setText(feedback)
        self._feedback_timer.start(1500)

    def _show_menu(self) -> None:
        menu = QMenu(self)
        menu.addAction("Copiar", lambda: self._copy("Copiado ✓"))
        menu.addAction("Compartir (copiar para pegar)", lambda: self._copy("Listo para pegar ✓"))
        menu.addAction("Exportar mensaje como .md…", self._export)
        menu.addSeparator()
        menu.addAction("Reintentar desde aquí", self.retry_requested.emit)
        menu.addAction("Seguir desde aquí en un chat nuevo", self.branch_requested.emit)
        menu.exec(self.more_button.mapToGlobal(self.more_button.rect().bottomLeft()))

    def _export(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Exportar mensaje", "mensaje.md", "Markdown (*.md)")
        if path:
            Path(path).write_text(self._text_provider() or "", encoding="utf-8")

    def set_history_actions_enabled(self, enabled: bool) -> None:
        self._buttons["retry"].setEnabled(enabled)
        self._buttons["branch"].setEnabled(enabled)


class NeonRecommendationBubble(QWidget):
    """One next-step suggestion: equal-size pill, neon marquee, full tooltip.

    When the text does not fit it scrolls sideways like a neon sign;
    hovering pauses it and shows the complete text in a rich tooltip.
    Clicking sends the suggestion as the next message.
    """

    chosen = Signal(str)

    def __init__(self, text: str, parent=None):
        super().__init__(parent)
        self._text = text
        self._offset = 0
        self._hover = False
        self.setObjectName("neonRecommendation")
        self.setFixedHeight(46)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(f'<div style="max-width:340px">{html.escape(text)}</div>')
        self.setAccessibleName(f"Recomendación: {text}")
        self._timer = QTimer(self)
        self._timer.setInterval(40)
        self._timer.timeout.connect(self._advance)

    @property
    def text(self) -> str:
        return self._text

    def _text_width(self) -> int:
        return QFontMetrics(self.font()).horizontalAdvance(self._text)

    def _overflows(self) -> bool:
        return self._text_width() > max(0, self.width() - 28)

    def _advance(self) -> None:
        span = self._text_width() + 48
        self._offset = (self._offset + 1) % max(1, span)
        self.update()

    def _sync_timer(self) -> None:
        if self._overflows() and not self._hover:
            if not self._timer.isActive():
                self._timer.start()
        else:
            self._timer.stop()
            if not self._overflows():
                self._offset = 0

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt API)
        super().resizeEvent(event)
        self._sync_timer()

    def enterEvent(self, event) -> None:  # noqa: N802 (Qt API)
        super().enterEvent(event)
        self._hover = True
        self._sync_timer()
        self.update()

    def leaveEvent(self, event) -> None:  # noqa: N802 (Qt API)
        super().leaveEvent(event)
        self._hover = False
        self._sync_timer()
        self.update()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 (Qt API)
        super().mouseReleaseEvent(event)
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.chosen.emit(self._text)

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt API)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self.rect().adjusted(1, 1, -1, -1)
        accent = QColor(theme.ACCENT)
        painter.setPen(QPen(accent, 1.4 if self._hover else 1.0))
        painter.setBrush(QColor(theme.SURFACE_2))
        painter.drawRoundedRect(rect, 14, 14)
        painter.setPen(accent if self._hover else QColor(theme.TEXT))
        painter.setClipRect(rect.adjusted(10, 0, -10, 0))
        metrics = QFontMetrics(self.font())
        y = rect.center().y() + metrics.ascent() // 2 - 1
        if self._overflows():
            x = rect.left() + 14 - self._offset
            painter.drawText(x, y, self._text)
            painter.drawText(x + self._text_width() + 48, y, self._text)
        else:
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, self._text)
        painter.end()


class RecommendationRow(QWidget):
    """The three neon bubbles under a finished assistant message."""

    chosen = Signal(str)

    def __init__(self, recommendations: list[str], parent=None):
        super().__init__(parent)
        self.setObjectName("recommendationRow")
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 2, 0, 2)
        row.setSpacing(10)
        self.bubbles: list[NeonRecommendationBubble] = []
        for text in recommendations:
            bubble = NeonRecommendationBubble(text, self)
            bubble.chosen.connect(self.chosen.emit)
            row.addWidget(bubble, 1)  # equal stretch: same size for all three
            self.bubbles.append(bubble)


class MessageBubble(QFrame):
    """A finished message bubble (user or assistant), optionally with attachment previews."""

    retry_requested = Signal()
    branch_requested = Signal()

    def __init__(self, text: str, is_user: bool, parent=None, attachments: list[str] | None = None):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self._is_user = is_user
        self._text = text
        self._attachments = list(attachments or [])
        self._build(text)

    @property
    def text(self) -> str:
        return self._text

    def enterEvent(self, event) -> None:  # noqa: N802 (Qt API)
        super().enterEvent(event)
        self.actions.setVisible(True)

    def leaveEvent(self, event) -> None:  # noqa: N802 (Qt API)
        super().leaveEvent(event)
        self.actions.setVisible(False)

    def _build(self, text: str) -> None:
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 2, 0, 2)
        column = QVBoxLayout()
        column.setSpacing(3)
        author = QLabel("Tú" if self._is_user else "ISyCode")
        author.setObjectName("bubbleAuthorUser" if self._is_user else "bubbleAuthor")
        # Like Claude or ChatGPT: the side and the shape say who wrote it.
        author.setVisible(False)
        body = AutoTextBrowser()
        if self._is_user:
            body.setObjectName("userBubble")
            body.setMarkdownHtml(html.escape(text).replace("\n", "<br>"))
            author.setAlignment(Qt.AlignmentFlag.AlignLeft)
            column.addWidget(author)
            if self._attachments:
                strip = QHBoxLayout()
                strip.setSpacing(6)
                from core.attachment_router import classify_extension
                for raw_path in self._attachments[:8]:
                    p = Path(raw_path)
                    chip = QFrame()
                    theme.set_role(chip, "attachmentChip")
                    chip_box = QHBoxLayout(chip)
                    chip_box.setContentsMargins(6, 4, 8, 4)
                    chip_box.setSpacing(6)
                    if classify_extension(p.suffix) == "image" and p.is_file():
                        thumb = QLabel()
                        pm = QPixmap(str(p))
                        if not pm.isNull():
                            thumb.setPixmap(pm.scaled(40, 40, Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation))
                            thumb.setFixedSize(40, 40)
                            chip_box.addWidget(thumb)
                    lbl = QLabel(f"{p.name}")
                    theme.set_role(lbl, "muted")
                    lbl.setToolTip(str(p))
                    chip_box.addWidget(lbl)
                    strip.addWidget(chip)
                strip.addStretch(1)
                column.addLayout(strip)
            column.addWidget(body)
            self.actions = MessageActionsBar(lambda: self._text, self)
            self.actions.retry_requested.connect(self.retry_requested.emit)
            self.actions.branch_requested.connect(self.branch_requested.emit)
            policy = self.actions.sizePolicy()
            policy.setRetainSizeWhenHidden(True)
            self.actions.setSizePolicy(policy)
            self.actions.setVisible(False)
            column.addWidget(self.actions)
            outer.addStretch(1)
            outer.addLayout(column, 4)
        else:
            body.setObjectName("assistantBody")
            body.setMarkdownHtml(_render_markdown(text))
            column.addWidget(author)
            column.addWidget(body)
            self.actions = MessageActionsBar(lambda: self._text, self)
            self.actions.retry_requested.connect(self.retry_requested.emit)
            self.actions.branch_requested.connect(self.branch_requested.emit)
            policy = self.actions.sizePolicy()
            policy.setRetainSizeWhenHidden(True)
            self.actions.setSizePolicy(policy)
            self.actions.setVisible(False)
            column.addWidget(self.actions)
            # Assistant text spans the same centred column as the composer.
            outer.addLayout(column, 1)


def _reasoning_display_text(raw: str) -> str:
    """Paragraphs of reasoning breathe: blank-line breaks become a subtle ASCII rule."""
    paragraphs = [part.strip() for part in re.split(r"\n[ \t]*\n+", raw.replace("\r\n", "\n")) if part.strip()]
    return "\n\n---\n\n".join(paragraphs)


class StreamingAssistantBubble(QFrame):
    """Assistant bubble that renders streaming markdown and hosts tool cards."""

    retry_requested = Signal()
    branch_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self._buffer = ""
        self._visible_text = ""
        self.recommendations: list[str] = []
        self.finished = False
        self._reasoning_buffer = ""
        self._reasoning_dropped = False
        self._tool_cards: list[ToolCard] = []
        self._tool_filter: str | None = None
        self._tools_user_opened = False
        self._build()
        self._render_timer = QTimer(self)
        self._render_timer.setSingleShot(True)
        self._render_timer.setInterval(50)
        self._render_timer.timeout.connect(self.flush_text)

    def _build(self) -> None:
        self.main_layout = QVBoxLayout(self)
        self.main_layout.setContentsMargins(0, 2, 0, 2)
        self.main_layout.setSpacing(6)

        bubble = QFrame()
        bubble.setObjectName("assistantBubble")
        inner = QVBoxLayout(bubble)
        inner.setContentsMargins(0, 4, 0, 4)
        inner.setSpacing(6)

        header = QHBoxLayout()
        avatar = QLabel()
        avatar.setPixmap(QPixmap(str(Path(__file__).parent.parent / "assets" / "isycode_64x64.png")).scaled(
            20, 20, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
        avatar.setFixedSize(22, 22)
        header.addWidget(avatar)
        self.header_label = QLabel("ISyCode")
        self.header_label.setObjectName("bubbleAuthor")
        header.addWidget(self.header_label)
        header.addStretch(1)
        self.copy_btn = QPushButton("Copiar")
        self.copy_btn.setProperty("variant", "ghost")
        self.copy_btn.setToolTip("Copiar la respuesta en Markdown")
        self.copy_btn.clicked.connect(self._copy_response)
        self._copy_timer = QTimer(self)
        self._copy_timer.setSingleShot(True)
        self._copy_timer.timeout.connect(lambda: self.copy_btn.setText("Copiar"))
        header.addWidget(self.copy_btn)
        # The copy action appears on hover, like in Claude or ChatGPT; it keeps its place.
        policy = self.copy_btn.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        self.copy_btn.setSizePolicy(policy)
        self.copy_btn.setVisible(False)
        inner.addLayout(header)

        self.reasoning_toggle = QPushButton("▸ Razonamiento del modelo · recibiendo…")
        self.reasoning_toggle.setCheckable(True)
        self.reasoning_toggle.setProperty("variant", "ghost")
        self.reasoning_toggle.setToolTip("Lo que el modelo devolvió como razonamiento, aparte de la respuesta. No autoriza acciones ni prueba resultados.")
        self.reasoning_toggle.setVisible(False)
        self.reasoning_toggle.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        inner.addWidget(self.reasoning_toggle)
        self.reasoning_body = QPlainTextEdit()
        self.reasoning_body.setReadOnly(True)
        self.reasoning_body.setMaximumHeight(220)
        self.reasoning_body.setMinimumHeight(120)
        self.reasoning_body.setAccessibleName("Razonamiento devuelto por el modelo")
        self.reasoning_body.setVisible(False)
        self.reasoning_toggle.toggled.connect(self.reasoning_body.setVisible)
        inner.addWidget(self.reasoning_body)

        self.content_browser = AutoTextBrowser()
        self.content_browser.setObjectName("assistantBody")
        inner.addWidget(self.content_browser)
        self.actions = MessageActionsBar(lambda: self.visible_text(), self)
        self.actions.retry_requested.connect(self.retry_requested.emit)
        self.actions.branch_requested.connect(self.branch_requested.emit)
        policy = self.actions.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        self.actions.setSizePolicy(policy)
        self.actions.setVisible(False)
        inner.addWidget(self.actions)
        self.main_layout.addWidget(bubble)

        self.tools_row = QWidget(self)
        tools_row_layout = QHBoxLayout(self.tools_row)
        tools_row_layout.setContentsMargins(0, 0, 0, 0)
        tools_row_layout.setSpacing(4)
        self.tools_toggle = QPushButton("▸ Herramientas")
        self.tools_toggle.setCheckable(True)
        self.tools_toggle.setChecked(False)
        self.tools_toggle.setProperty("variant", "ghost")
        theme.set_role(self.tools_toggle, "disclosure")
        self.tools_toggle.setToolTip("Mostrar u ocultar todas las llamadas")
        tools_row_layout.addWidget(self.tools_toggle)
        self.tool_filter_buttons: dict[str, QPushButton] = {}
        for kind in KIND_ORDER:
            button = QPushButton(kind)
            button.setCheckable(True)
            button.setProperty("variant", "ghost")
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setToolTip(f"Mostrar solo llamadas {kind}; clic otra vez para compactar")
            button.clicked.connect(lambda _checked=False, k=kind: self._filter_tools(k))
            button.setVisible(False)
            self.tool_filter_buttons[kind] = button
            tools_row_layout.addWidget(button)
        tools_row_layout.addStretch(1)
        self.tools_row.setVisible(False)
        self.main_layout.addWidget(self.tools_row)

        self.tools_box = QWidget(self)
        self.tools_container = QVBoxLayout(self.tools_box)
        # Tool cards align with the composer edges, not indented past them.
        self.tools_container.setContentsMargins(0, 0, 0, 0)
        self.tools_container.setSpacing(4)
        self.tools_toggle.toggled.connect(self._on_tools_toggled)
        self.tools_box.setVisible(False)
        self.main_layout.addWidget(self.tools_box)

    def enterEvent(self, event) -> None:  # noqa: N802 (Qt API)
        super().enterEvent(event)
        if self._buffer:
            self.copy_btn.setVisible(True)
            self.actions.setVisible(True)

    def leaveEvent(self, event) -> None:  # noqa: N802 (Qt API)
        super().leaveEvent(event)
        if not self._copy_timer.isActive():
            self.copy_btn.setVisible(False)
        self.actions.setVisible(False)

    def _on_tools_toggled(self, expanded: bool) -> None:
        self._tools_user_opened = expanded
        self._tool_filter = None
        self._apply_tool_filter()
        self._refresh_tools_toggle_label()

    def _filter_tools(self, kind: str) -> None:
        # Click WRITE -> only WRITE cards; click it again -> back to one line.
        self._tool_filter = None if self._tool_filter == kind else kind
        self._tools_user_opened = self._tool_filter is not None
        self.tools_toggle.blockSignals(True)
        self.tools_toggle.setChecked(self._tools_user_opened)
        self.tools_toggle.blockSignals(False)
        self._apply_tool_filter()
        self._refresh_tools_toggle_label()

    def _apply_tool_filter(self) -> None:
        show = self._tools_user_opened or len(self._tool_cards) < 2
        self.tools_box.setVisible(show)
        for card in self._tool_cards:
            card.setVisible(self._tool_filter is None or card.kind == self._tool_filter)
        for kind, button in self.tool_filter_buttons.items():
            button.setChecked(kind == self._tool_filter)

    def _refresh_tools_toggle_label(self) -> None:
        n = len(self._tool_cards)
        if n == 0:
            self.tools_toggle.setVisible(False)
            return
        ok = sum(1 for c in self._tool_cards if c._success and c._result is not None)
        fail = sum(1 for c in self._tool_cards if not c._success and c._result is not None)
        arrow = "▾" if self.tools_box.isVisible() else "▸"
        compact = compact_kinds((c.kind, c.kind_icon) for c in self._tool_cards)
        summary = f"{arrow} {n} paso{'s' if n != 1 else ''} de herramientas"
        if ok or fail:
            parts = []
            if ok:
                parts.append(f"{ok} ok")
            if fail:
                parts.append(f"{fail} falló" if fail == 1 else f"{fail} fallaron")
            summary += " (" + " · ".join(parts) + ")"
        self.tools_toggle.setText(summary)
        self.tools_toggle.setToolTip(compact)
        self.tools_row.setVisible(n >= 2)
        counts = {}
        for card in self._tool_cards:
            counts[card.kind] = counts.get(card.kind, 0) + 1
        for kind, button in self.tool_filter_buttons.items():
            button.setVisible(kind in counts)
            if kind in counts:
                icon = next(c.kind_icon for c in self._tool_cards if c.kind == kind)
                button.setText(f"{counts[kind]} {icon} {kind}")

    def collapse_tools(self) -> None:
        if len(self._tool_cards) >= 2:
            self._tool_filter = None
            self._tools_user_opened = False
            self.tools_toggle.blockSignals(True)
            self.tools_toggle.setChecked(False)
            self.tools_toggle.blockSignals(False)
            self._apply_tool_filter()
            self._refresh_tools_toggle_label()

    def append_chunk(self, chunk: str) -> None:
        first = not self._buffer
        self._buffer += chunk
        if first:
            self.flush_text()
        elif not self._render_timer.isActive():
            self._render_timer.start()

    def visible_text(self) -> str:
        from core.recommendations import split_recommendations
        return split_recommendations(self._buffer)[0]

    def flush_text(self) -> None:
        self._render_timer.stop()
        self.content_browser.setMarkdownHtml(_render_markdown(self.visible_text()))

    def finish(self) -> list[str]:
        """Close the segment: strip the recommendations marker, return them."""
        from core.recommendations import split_recommendations
        self._visible_text, self.recommendations = split_recommendations(self._buffer)
        self.finished = True
        self.flush_text()
        return self.recommendations

    def append_reasoning(self, text: str) -> None:
        self.reasoning_toggle.setVisible(True)
        self._reasoning_buffer += text
        # Ventana rodante: al pasar ~32 KB se suelta el inicio y se sigue
        # escribiendo la cola reciente, con aviso claro de truncado.
        limit = 32_000
        if len(self._reasoning_buffer) > limit:
            tail = self._reasoning_buffer[-limit:]
            cut = tail.find("\n\n")
            if 0 <= cut < 2_000:
                tail = tail[cut + 2:]
            self._reasoning_buffer = tail
            self._reasoning_dropped = True
        # Re-render from the raw buffer so paragraph breaks that arrive
        # split across streaming chunks still separate.
        bar = self.reasoning_body.verticalScrollBar()
        at_bottom = bar.value() >= bar.maximum() - 4
        shown = _reasoning_display_text(self._reasoning_buffer)
        if self._reasoning_dropped:
            shown = ("[Inicio truncado: se muestran los ultimos ~32 KB "
                     "del razonamiento y sigue llegando.]\n\n---\n\n" + shown)
        self.reasoning_body.setPlainText(shown)
        fmt = QTextBlockFormat()
        fmt.setBottomMargin(8)
        fmt.setLineHeight(130, QTextBlockFormat.LineHeightTypes.ProportionalHeight.value)
        cursor = self.reasoning_body.textCursor()
        cursor.select(QTextCursor.SelectionType.Document)
        cursor.mergeBlockFormat(fmt)
        cursor.movePosition(QTextCursor.MoveOperation.End)
        self.reasoning_body.setTextCursor(cursor)
        if at_bottom:
            bar.setValue(bar.maximum())

    def finish_reasoning(self, status="turno cerrado · puede ser parcial") -> None:
        if self._reasoning_buffer:
            self.reasoning_toggle.setText("▸ Razonamiento del modelo · " + status)

    def _copy_response(self) -> None:
        QGuiApplication.clipboard().setText(self.visible_text())
        self.copy_btn.setVisible(True)
        self.copy_btn.setText("Copiado ✓")
        self._copy_timer.start(1500)

    def _tool_kind_changed(self):
        if self._tool_filter and not any(c.kind == self._tool_filter for c in self._tool_cards):
            self._tool_filter = None
        self._apply_tool_filter()
        self._refresh_tools_toggle_label()

    def add_tool_card(self, tool_name: str, arguments: dict) -> ToolCard:
        card = ToolCard(tool_name, arguments, self)
        self.tools_container.addWidget(card)
        self._tool_cards.append(card)
        card.kind_changed.connect(self._tool_kind_changed)
        self._apply_tool_filter()
        self._refresh_tools_toggle_label()
        return card

    def get_last_tool_card(self) -> ToolCard | None:
        return self._tool_cards[-1] if self._tool_cards else None


class EmptyState(QWidget):
    """Shown while the conversation is empty: one question, the composer and a few suggestions."""

    provider_setup_requested = Signal()
    open_project_requested = Signal()
    suggestion_chosen = Signal(str)
    SHORTCUTS_FULL = "Enter envía · Shift+Enter nueva línea · Ctrl+K comandos · Ctrl+N nueva conversación"
    SHORTCUTS_COMPACT = "Enter envía · Shift+Enter nueva línea · Ctrl+K comandos"
    SUGGESTIONS = (
        ("Explícame este proyecto", "Explícame cómo está organizado este proyecto y qué hace cada parte."),
        ("Busca errores", "Revisa el código de este proyecto y dime qué errores o riesgos ves."),
        ("Escribe pruebas", "Propón pruebas para la parte más importante de este proyecto."),
        ("Revisa mis cambios", "Revisa mis cambios de Git sin confirmar y dime qué mejorarías."),
    )

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("emptyState")
        self.setMouseTracking(True)
        self.cover = FaroCover(self)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 18)
        layout.setSpacing(10)
        layout.addStretch(1)
        self.title = QLabel("¿En qué trabajamos hoy?")
        self.title.setObjectName("emptyTitle")
        self.title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.title.setWordWrap(True)
        layout.addWidget(self.title)
        self.subtitle = QLabel("ISyCode propone los cambios y tú decides cuáles se aplican.")
        self.subtitle.setObjectName("emptySubtitle")
        self.subtitle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.subtitle.setWordWrap(True)
        layout.addWidget(self.subtitle)
        setup = QHBoxLayout()
        setup.setSpacing(8)
        setup.addStretch(1)
        self.open_project_button = QPushButton("Abrir proyecto")
        self.open_project_button.clicked.connect(self.open_project_requested.emit)
        setup.addWidget(self.open_project_button)
        self.configure_button = QPushButton("Conectar un modelo")
        self.configure_button.setProperty("variant", "primary")
        self.configure_button.setToolTip("Configura una API, una suscripción o un modelo local")
        self.configure_button.clicked.connect(self.provider_setup_requested.emit)
        setup.addWidget(self.configure_button)
        setup.addStretch(1)
        layout.addLayout(setup)
        layout.addSpacing(6)

        # Lives under the composer while the conversation is empty (ChatPanel places it).
        self.footer = QWidget()
        self.footer.setObjectName("emptyState")
        footer = QVBoxLayout(self.footer)
        footer.setContentsMargins(24, 4, 24, 24)
        footer.setSpacing(12)
        chips = QHBoxLayout()
        chips.setSpacing(8)
        chips.addStretch(1)
        self.suggestion_buttons = []
        for label, prompt in self.SUGGESTIONS:
            chip = QPushButton(label)
            chip.setObjectName("suggestionChip")
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.setToolTip(prompt)
            chip.clicked.connect(lambda _=False, text=prompt: self.suggestion_chosen.emit(text))
            chips.addWidget(chip)
            self.suggestion_buttons.append(chip)
        self.ideas = QPushButton("Ideas")
        menu = QMenu(self.ideas)
        for label, prompt in self.SUGGESTIONS:
            menu.addAction(label, lambda checked=False, text=prompt: self.suggestion_chosen.emit(text))
        self.ideas.setMenu(menu)
        self.ideas.hide()
        chips.addWidget(self.ideas)
        chips.addStretch(1)
        footer.addLayout(chips)
        keys = QLabel(self.SHORTCUTS_FULL)
        keys.setObjectName("emptyKeys")
        keys.setWordWrap(True)
        keys.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.keys = keys
        footer.addWidget(keys)
        footer.addStretch(1)

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt API)
        super().resizeEvent(event)
        self.cover.setGeometry(0, 0, self.width(), max(0, self.title.y() - 6))
        self.cover.lower()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 (Qt API)
        self.cover.stir()
        super().mouseMoveEvent(event)

    def set_project_name(self, name: str) -> None:
        self.title.setText(f"¿En qué trabajamos hoy en {name}?" if name else "¿En qué trabajamos hoy?")

    def set_setup_needed(self, *, provider: bool, project: bool) -> None:
        """Only show the setup buttons that still have something to do."""
        self.configure_button.setVisible(provider)
        self.open_project_button.setVisible(project)
        self.configure_button.setProperty("variant", "primary" if provider else "")


class _ChatScrollBar(QScrollBar):
    """Vertical scrollbar that notifies ChatPanel even if setValue(0) lands before layout settles."""

    def __init__(self, on_external_set, parent=None):
        super().__init__(Qt.Orientation.Vertical, parent)
        self._on_external_set = on_external_set

    def setValue(self, value: int) -> None:
        self._on_external_set(value)
        super().setValue(value)


class ChangeSummary(QFrame):
    """One summary per saved turn, including rejected and cancelled changes."""

    def __init__(self, decisions, inspect):
        super().__init__()
        self.setObjectName("ghCard")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 6, 12, 6)
        header = QHBoxLayout()
        layout.addLayout(header)
        total = len(decisions)
        applied = sum(state == "aplicado" for _, state, _ in decisions)
        text = "1 cambio" if total == 1 else f"{total} cambios"
        if total == applied:
            text += " aplicado" if total == 1 else " aplicados"
        elif total == 1:
            text += " " + decisions[0][1]
        else:
            text += f" · {applied} " + ("aplicado" if applied == 1 else "aplicados")
        self.toggle = QPushButton(text)
        self.toggle.setIcon(icon("ok", theme.OK) if total == applied else icon("changes"))
        self.toggle.setCheckable(True)
        header.addWidget(self.toggle)
        names = list(dict.fromkeys(p for _, _, paths in decisions for p in paths if isinstance(p, str)))
        preview = QLabel()
        preview.setTextFormat(Qt.TextFormat.PlainText)
        preview.setObjectName("ghFact")
        preview.setText(" · ".join(Path(p).name for p in names[:2]) +
                        (f"  +{len(names) - 2}" if len(names) > 2 else ""))
        preview.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        header.addWidget(preview, 1)
        more = QPushButton("Detalles ▸")
        more.setFlat(True)
        more.clicked.connect(self.toggle.click)
        header.addWidget(more)
        self.rows = QWidget()
        self.rows.hide()
        layout.addWidget(self.rows)
        items = QVBoxLayout(self.rows)
        items.setContentsMargins(0, 2, 0, 4)

        def expand(opened):
            more.setText("Ocultar ▾" if opened else "Detalles ▸")
            if opened and not items.count():
                for identifier, state, paths in decisions:
                    row = QHBoxLayout()
                    label = QLabel()
                    label.setTextFormat(Qt.TextFormat.PlainText)
                    label.setText(state.capitalize() + "  ·  " + ("\n".join(map(str, paths)) or "Sin ruta registrada"))
                    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                    _shrinkable(label)
                    label.setWordWrap(True)
                    label.setToolTip(identifier)
                    row.addWidget(label, 1)
                    button = QPushButton("Ver cambio")
                    button.setToolTip(identifier)
                    button.clicked.connect(lambda _, key=identifier: inspect(key))
                    row.addWidget(button)
                    items.addLayout(row)
            self.rows.setVisible(opened)
        self.toggle.toggled.connect(expand)


class ChatPanel(QWidget):
    """Chat with empty state, smart auto-scroll, approvals and composer."""

    prompt_submitted = Signal(str)
    provider_setup_requested = Signal()
    open_project_requested = Signal()
    change_requested = Signal(str)
    # Index into message_records(): retry resends in this conversation; branch
    # new branch; branch forks the conversation up to and including it.
    message_retry_requested = Signal(int)
    message_branch_requested = Signal(int)
    transcript_cleared = Signal()
    #: Skip the reconnection wait (only offered when the provider allows it).
    retry_now_requested = Signal()
    grammar_requested = Signal()  # botón [/]: paleta/registro único

    def __init__(self, parent=None):
        super().__init__(parent)
        self._streaming_bubble: StreamingAssistantBubble | None = None
        self._active_approval_card: ApprovalCard | None = None
        self._composer_notices: dict[str, QFrame] = {}
        self._user_scrolled_up = False
        self._message_records: list[dict] = []
        self._replaying = False
        # Turns of a saved conversation not drawn yet: (their records, how to draw them), oldest first.
        self._earlier: list[tuple[list[dict], object]] = []
        self._earlier_button: QPushButton | None = None
        self._insert_at: int | None = None
        self._record_at: int | None = None
        self._from_bottom: int | None = None
        self._auto_scrolling = False
        self._selection_browser = None
        self._selection_timer = QTimer(self)
        self._selection_timer.setInterval(20)
        self._selection_timer.timeout.connect(self._scroll_selection)
        self._compact = False
        self._build()
        self._progress_phase = ""
        self._progress_tool = ""
        self._progress_note = ""
        self._progress_step = 0
        self._progress_max_steps = 0
        self._activity_at = self._phase_at = time.monotonic()
        self._progress_timer = QTimer(self)
        self._progress_timer.setInterval(1000)
        self._progress_timer.timeout.connect(self._render_progress)

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.bay_slot = QWidget()
        bay_row = QVBoxLayout(self.bay_slot)
        bay_row.setContentsMargins(24, 2, 24, 6)
        self.bay = ProjectBay()
        bay_row.addWidget(self.bay)
        self.bay_slot.hide()
        layout.addWidget(self.bay_slot)

        self.stack = QStackedWidget()
        self.empty_state = EmptyState()
        self.empty_state.provider_setup_requested.connect(self.provider_setup_requested.emit)
        self.empty_state.open_project_requested.connect(self._open_project_from_empty_state)
        self.stack.addWidget(self.empty_state)

        self.scroll = QScrollArea()
        self.scroll.setObjectName("chatScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setVerticalScrollBar(_ChatScrollBar(self._on_external_scroll_set, self.scroll))
        self.messages_container = QWidget()
        self.messages_container.setObjectName("chatScrollBody")
        self.messages_layout = QVBoxLayout(self.messages_container)
        self.messages_layout.setContentsMargins(28, 20, 28, 20)
        self.messages_layout.setSpacing(12)
        self.messages_layout.addStretch(1)
        self.scroll.setWidget(self.messages_container)
        # Scrollbar showing/hiding resizes the viewport without resizing us.
        self.scroll.viewport().installEventFilter(self)
        self.stack.addWidget(self.scroll)
        layout.addWidget(self.stack, stretch=1)

        vbar = self.scroll.verticalScrollBar()
        vbar.valueChanged.connect(self._on_scroll_changed)
        vbar.rangeChanged.connect(self._on_range_changed)

        self.scroll_bottom_btn = QPushButton("↓  Ir al final", self)
        self.scroll_bottom_btn.setObjectName("scrollBottom")
        self.scroll_bottom_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.scroll_bottom_btn.clicked.connect(self._scroll_to_bottom_forced)
        self.scroll_bottom_btn.setFixedSize(120, 28)
        layout.addWidget(self.scroll_bottom_btn, alignment=Qt.AlignmentFlag.AlignRight)
        self.scroll_bottom_btn.hide()

        composer = QFrame()
        self.composer = composer
        composer.setObjectName("composer")
        c_layout = QVBoxLayout(composer)
        c_layout.setContentsMargins(28, 10, 28, 12)
        c_layout.setSpacing(6)

        self.composer_notices_container = QWidget(composer)
        self.composer_notices_container.setObjectName("composerNotices")
        self._composer_notices_layout = QVBoxLayout(self.composer_notices_container)
        self._composer_notices_layout.setContentsMargins(0, 0, 0, 0)
        self._composer_notices_layout.setSpacing(4)
        self.composer_notices_container.hide()
        c_layout.addWidget(self.composer_notices_container)

        self._pending_attachments: list[dict] = []
        self._drafts: dict[tuple[str, str], tuple[str, list[dict], list[str]]] = {}
        self.attachments_strip = QFrame(composer)
        self.attachments_strip.setObjectName("attachmentsStrip")
        self._attachments_layout = QHBoxLayout(self.attachments_strip)
        self._attachments_layout.setContentsMargins(4, 2, 4, 4)
        self._attachments_layout.setSpacing(8)
        self._attachments_layout.addStretch(1)
        self.attachments_strip.hide()
        c_layout.addWidget(self.attachments_strip)

        status_row = QHBoxLayout()
        status_row.setContentsMargins(6, 0, 6, 0)
        self.status_label = QLabel("Listo")
        self.status_label.setObjectName("composerStatus")
        self.status_label.setWordWrap(False)
        self.status_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        status_row.addWidget(self.status_label, 1)
        c_layout.addLayout(status_row)

        # One rounded box for meter and composer alike: the token counter is
        # the strip at its top, the blue context line divides it from the
        # writing area, and tools and send sit below. No second border, no gap.
        self.composer_box = QFrame(composer)
        self.composer_box.setObjectName("composerBox")
        box = QVBoxLayout(self.composer_box)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)
        # MainWindow places the token counter here, inside the box.
        self.meter_slot = QVBoxLayout()
        self.meter_slot.setContentsMargins(0, 0, 0, 0)
        self.meter_slot.setSpacing(0)
        box.addLayout(self.meter_slot)
        writing = QVBoxLayout()
        writing.setContentsMargins(12, 6, 10, 8)
        writing.setSpacing(4)
        box.addLayout(writing)
        self.input = PromptComposer(self)
        self.input.submit_requested.connect(self._submit)
        self.input.textChanged.connect(self._update_stats)
        self.input.textChanged.connect(self.empty_state.cover.stir)
        self.input.image_pasted.connect(self.attach_image_bytes)
        self.input.files_dropped.connect(self.attach_files)
        self.input.focus_changed.connect(self._on_input_focus)
        writing.addWidget(self.input)
        self.mode_row = QHBoxLayout()
        self.mode_row.setSpacing(4)
        self.mode_row.addStretch(1)
        writing.addLayout(self.mode_row)
        self._split_controls = False
        tools_row = QHBoxLayout()
        tools_row.setSpacing(6)
        self.attach_button = QPushButton()
        self.attach_button.setObjectName("composerIconButton")
        self.attach_button.setIcon(icon("attach"))
        self.attach_button.setIconSize(QSize(16, 16))
        self.attach_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.attach_button.setAccessibleName("Adjuntar archivos o imágenes")
        self.attach_button.setAccessibleDescription("Selecciona archivos o imágenes para adjuntarlos a tu petición")
        self.attach_button.setToolTip("Adjuntar archivos o imágenes · también puedes pegar con Ctrl+V o arrastrar")
        self.attach_button.clicked.connect(self._pick_attachments_dialog)
        tools_row.addWidget(self.attach_button)
        self.grammar_button = QPushButton("[/]")
        self.grammar_button.setObjectName("composerIconButton")
        self.grammar_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.grammar_button.setAccessibleName("Comandos del composer")
        self.grammar_button.setToolTip("Comandos · / slash · @archivo · !shell · Ctrl+K paleta")
        self.grammar_button.clicked.connect(lambda _checked=False: self.grammar_requested.emit())
        tools_row.addWidget(self.grammar_button)
        # MainWindow places the mode and model selectors here.
        self.composer_controls = QHBoxLayout()
        self.composer_controls.setSpacing(2)
        tools_row.addLayout(self.composer_controls)
        tools_row.addStretch(1)
        self.stats_label = QLabel("")
        self.stats_label.setObjectName("composerStats")
        tools_row.addWidget(self.stats_label)
        self.stop_button = QPushButton("Detener")
        self.stop_button.setIcon(icon("stop", color=theme.TEXT))
        self.stop_button.setIconSize(QSize(14, 14))
        self.stop_button.setProperty("variant", "ghost")
        self.stop_button.setToolTip("Detener el turno · Esc")
        self.stop_button.setEnabled(False)
        self.stop_button.setVisible(False)
        tools_row.addWidget(self.stop_button)
        self.retry_now_button = QPushButton("Reintentar ya")
        self.retry_now_button.setProperty("variant", "ghost")
        self.retry_now_button.setToolTip("Saltar la espera de reconexión")
        self.retry_now_button.setVisible(False)
        # clicked(bool) must never reach a callback that expects its own args:
        # that is exactly how "Reintentar mismo modelo" died (prompt=False).
        self.retry_now_button.clicked.connect(lambda _checked=False: self.retry_now_requested.emit())
        tools_row.addWidget(self.retry_now_button)
        self.send_button = QPushButton()
        self.send_button.setObjectName("composerSend")
        self.send_button.setIcon(icon("send", color=theme.BG))
        self.send_button.setIconSize(QSize(16, 16))
        self.send_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.send_button.setAccessibleName("Enviar")
        self.send_button.setToolTip("Enviar · Enter")
        self.send_button.clicked.connect(self._submit)
        tools_row.addWidget(self.send_button)
        writing.addLayout(tools_row)
        c_layout.addWidget(self.composer_box)
        layout.addWidget(composer)
        layout.addWidget(self.empty_state.footer, stretch=1)
        self.empty_state.suggestion_chosen.connect(self._use_suggestion)
        self.live = False   # a real turn is running, as opposed to replaying a saved one
        self.life = ComposerLife(self.composer_box, self, self.status_label,
                                 (self.composer_notices_container, self.attachments_strip))
        motion().level_changed.connect(self._sync_empty_layout)
        self._sync_empty_layout()

        self._set_state("ready", "Listo")

    def _use_suggestion(self, text: str) -> None:
        self.input.setPlainText(text)
        cursor = self.input.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        self.input.setTextCursor(cursor)
        self.input.setFocus()

    def set_meter(self, meter) -> None:
        """MainWindow's token counter, inside the composer box; the cat's
        border wave reads its live speed and its flat figure zones."""
        self.meter_slot.addWidget(meter)
        self.life.meter = meter
        self._sync_empty_layout()

    def _on_input_focus(self, focused: bool) -> None:
        self.composer_box.setProperty("focused", focused)
        theme.repolish(self.composer_box)

    def _sync_empty_layout(self) -> None:
        """While empty, the question sits right above a centred composer and the suggestions below it."""
        empty = self.stack.currentWidget() is self.empty_state
        self.empty_state.footer.setVisible(empty)
        for index in range(self.meter_slot.count()):
            self.meter_slot.itemAt(index).widget().setVisible(not empty)
        # In a short or narrow window the conversation needs the room more.
        roomy = self.height() >= self.BAY_MIN_HEIGHT and self.width() >= 360
        self.bay_slot.setVisible(not empty and motion().shows() and roomy)
        self.stack.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
        # The cover needs more room above the question than the suggestions need below.
        self.layout().setStretchFactor(self.stack, 5 if empty and motion().shows() else 1)
        self.layout().setStretchFactor(self.empty_state.footer, 3 if motion().shows() else 1)

    def _open_project_from_empty_state(self) -> None:
        """Reuse MainWindow's existing workspace action when hosted there."""
        window = self.window()
        open_workspace = getattr(window, "_open_workspace", None)
        if callable(open_workspace):
            open_workspace()
        else:
            self.open_project_requested.emit()

    # --- layout helpers ---------------------------------------------------

    def set_compact(self, compact: bool) -> None:
        """Change spacing only; keep the same transcript, cards and input draft."""
        self._compact = compact
        for card in self.findChildren(ApprovalCard):
            card.set_compact(compact)
        self._apply_reading_width()
        for index in range(self.composer_controls.count()):
            widget = self.composer_controls.itemAt(index).widget()
            if widget is not None and widget.property("hideWhenCompact"):
                widget.setVisible(not compact)
            elif widget is not None and widget.property("iconWhenCompact"):
                widget.set_compact(compact)
        self.empty_state.keys.setText(EmptyState.SHORTCUTS_COMPACT if compact else EmptyState.SHORTCUTS_FULL)
        self.input.setPlaceholderText("Pide un cambio o haz una pregunta…")

    READING_WIDTH = 760
    BAY_MIN_HEIGHT = 520

    def _show_retry_now(self, on: bool) -> None:
        """One more button in the row: Plan/Coder move up so that none is cut."""
        if on == self.retry_now_button.isHidden():
            self.retry_now_button.setVisible(on)
            self._apply_reading_width()

    def _fit_controls(self, width):
        narrow = width < 745     # with "Detener" on, the row needs this; two rows also beside the right panel
        split = narrow or not self.retry_now_button.isHidden()
        if split != self._split_controls:
            source, dest = ((self.composer_controls, self.mode_row) if split
                            else (self.mode_row, self.composer_controls))
            if source.count() >= 2:
                # Keep keyboard focus, signals and the selected mode on the same widgets.
                for index in range(2):
                    dest.insertWidget(index, source.takeAt(0).widget())
                self._split_controls = split
        state = self.empty_state
        state.ideas.setVisible(narrow)
        for chip in state.suggestion_buttons:
            chip.setVisible(not narrow)
        self.stats_label.setVisible(not narrow and not self._compact)
        plan = self._composer_notices.get("plan_mode")
        if plan:
            plan.notice_label.setText("Plan · solo lectura" if narrow else plan.notice_label.toolTip())

    def _apply_reading_width(self) -> None:
        """Keep transcript and composer in one centered reading column."""
        base = 12 if self._compact else 24
        width = self.width()
        column = min(self.READING_WIDTH, max(0, width - 2 * base))
        inset = max(base, (width - column) // 2)
        # The transcript viewport is narrower than the panel by the scrollbar
        # when it shows; derive the right margin from the real viewport so
        # card and composer right edges land on the same line either way.
        viewport = self.scroll.viewport().width() if hasattr(self, "scroll") else width
        right = viewport - inset - column
        if right < 0:  # viewport not laid out yet; next resize/range fixes it
            right = inset
        margins = self.messages_layout.contentsMargins()
        if (margins.left(), margins.right()) != (inset, right):
            self.messages_layout.setContentsMargins(inset, 16, right, 16)
        if hasattr(self, "composer"):
            self._fit_controls(column)
            # Leave room above the composer for the animated cat during decisions.
            card = self._active_approval_card
            deciding = card is not None and not card._decided
            top = 56 if deciding and motion().shows() else 10
            self.composer.layout().setContentsMargins(inset, top, inset, 12)

    def eventFilter(self, watched, event) -> bool:
        if watched is self.scroll.viewport() and event.type() == event.Type.Resize:
            self._apply_reading_width()
        return super().eventFilter(watched, event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._apply_reading_width()
        # The viewport (and its scrollbar) settles after this event; re-derive
        # the right margin once layout has run so the column stays centred.
        QTimer.singleShot(0, self._apply_reading_width)
        self._sync_empty_layout()

    def _show_conversation(self) -> None:
        if self.stack.currentWidget() is not self.scroll:
            self.stack.setCurrentWidget(self.scroll)
            self._sync_empty_layout()

    def _insert(self, widget: QWidget) -> None:
        self._show_conversation()
        if self._insert_at is None:
            self.messages_layout.insertWidget(self.messages_layout.count() - 1, widget)
        else:
            self.messages_layout.insertWidget(self._insert_at, widget)
            self._insert_at += 1

    # --- saved conversations ------------------------------------------------

    #: Turns drawn when a conversation opens, and each time the reader reaches the top.
    TURNS_SHOWN = 12

    @contextmanager
    def replaying(self):
        """Draw saved messages: no focus, no turn status and no scenery, only the transcript."""
        before, self._replaying = self._replaying, True
        try:
            yield
        finally:
            self._replaying = before

    def show_saved_turns(self, turns: list[tuple[list[dict], object]]) -> None:
        """Draw the last turns now and keep the older ones for when they are read.

        Each turn brings its records, so retry and branch count every message of the
        conversation even while its first ones are not on screen.
        """
        cut = max(0, len(turns) - self.TURNS_SHOWN)
        self._earlier = list(turns[:cut])
        self._message_records = [dict(record) for records, _draw in self._earlier for record in records]
        self._sync_earlier_button()
        with self.replaying():
            for _records, draw in turns[cut:]:
                draw()

    def show_earlier(self) -> None:
        """Draw the previous turns above, without moving what is being read."""
        if not self._earlier or self._insert_at is not None:
            return
        cut = max(0, len(self._earlier) - self.TURNS_SHOWN)
        turns, self._earlier = self._earlier[cut:], self._earlier[:cut]
        first = sum(len(records) for records, _draw in self._earlier)
        del self._message_records[first:first + sum(len(records) for records, _draw in turns)]
        bar = self.scroll.verticalScrollBar()
        self._from_bottom = bar.maximum() - bar.value()
        self._user_scrolled_up = True
        self._sync_earlier_button()
        self._insert_at = 1 if self._earlier else 0
        self._record_at = first
        streaming, self._streaming_bubble = self._streaming_bubble, None
        try:
            with self.replaying():
                for _records, draw in turns:
                    draw()
        finally:
            self._streaming_bubble = streaming
            self._insert_at = self._record_at = None
        # The new messages measure themselves once laid out; until then the distance to the end holds.
        QTimer.singleShot(400, self, self._release_reading_place)

    def _release_reading_place(self) -> None:
        self._from_bottom = None

    def _sync_earlier_button(self) -> None:
        if not self._earlier:
            if self._earlier_button is not None:
                self.messages_layout.removeWidget(self._earlier_button)
                self._earlier_button.hide()
                self._earlier_button.deleteLater()
                self._earlier_button = None
            return
        if self._earlier_button is None:
            self._earlier_button = QPushButton()
            self._earlier_button.setProperty("variant", "ghost")
            self._earlier_button.setCursor(Qt.CursorShape.PointingHandCursor)
            self._earlier_button.clicked.connect(self.show_earlier)
            self.messages_layout.insertWidget(0, self._earlier_button)
        count = len(self._earlier)
        self._earlier_button.setText(f"Ver mensajes anteriores · {count} turno{'s' if count != 1 else ''} más")

    # --- scrolling ----------------------------------------------------------

    def _begin_selection(self, browser, point):
        self._end_selection()
        browser._drag_chat = self
        self._selection_browser = browser
        self._selection_point = point
        self._selection_timer.start()

    def _end_selection(self):
        self._selection_timer.stop()
        if self._selection_browser is not None:
            self._selection_browser._drag_chat = None
            self._selection_browser = None

    def _scroll_selection(self):
        browser = self._selection_browser
        if browser is None or not QGuiApplication.mouseButtons() & Qt.MouseButton.LeftButton:
            self._end_selection()
            return
        view = self.scroll.viewport()
        bar = self.scroll.verticalScrollBar()
        point = view.mapFromGlobal(self._selection_point)
        cursor = browser.textCursor()
        if cursor.hasSelection():
            # Ramp up as the pointer moves past the visible reading area.
            edge = 24
            y = point.y()
            distance = y - max(edge, min(y, view.height() - edge))
            if distance:
                direction = 1 if distance > 0 else -1
                top = browser.viewport().mapTo(view, QPoint()).y()
                bottom = top + browser.viewport().height()
                remaining = bottom - view.height() if direction > 0 else -top
                step = min(32, 2 + abs(distance) // 2, max(0, remaining))
                bar.setValue(bar.value() + direction * step)

    def _set_scroll_value(self, value: int) -> None:
        self._auto_scrolling = True
        try:
            self.scroll.verticalScrollBar().setValue(value)
        finally:
            self._auto_scrolling = False

    def _on_external_scroll_set(self, value: int) -> None:
        if self._auto_scrolling:
            return
        vbar = self.scroll.verticalScrollBar()
        if vbar.maximum() == 0 and value == 0 and self.messages_layout.count() > 1:
            self._user_scrolled_up = True

    def _follow_target(self, maximum: int) -> int:
        """Where following the conversation lands: its end, or the top of a decision taller than the view."""
        card = self._active_approval_card
        if card is not None and not card._decided and card.height() > self.scroll.viewport().height() - 16:
            return max(0, min(maximum, card.y() - 8))
        return maximum

    def _on_scroll_changed(self, value: int) -> None:
        bar = self.scroll.verticalScrollBar()
        away = self._follow_target(bar.maximum()) - value > 40
        self._user_scrolled_up = away
        self.scroll_bottom_btn.setVisible(away)
        if self._earlier and value == 0 and bar.maximum() > 0 and not self._auto_scrolling:
            QTimer.singleShot(0, self, self.show_earlier)
        # A wheel event moves the viewport even with a stationary pointer.
        browser = self._selection_browser
        if browser is not None:
            view = self.scroll.viewport()
            point = view.mapFromGlobal(self._selection_point)
            point.setY(max(0, min(point.y(), view.height() - 1)))
            local = browser.viewport().mapFrom(view, point)
            cursor = browser.textCursor()
            cursor.setPosition(browser.cursorForPosition(local).position(), QTextCursor.MoveMode.KeepAnchor)
            browser.setTextCursor(cursor)

    def _on_range_changed(self, _min: int, maximum: int) -> None:
        # Scrollbar appearing/disappearing changes the viewport width.
        self._apply_reading_width()
        if self._from_bottom is not None:  # older messages just arrived above
            self._set_scroll_value(max(0, maximum - self._from_bottom))
            return
        # Content grew: keep following unless the user scrolled away.
        if not self._user_scrolled_up and self._selection_browser is None:
            self._set_scroll_value(self._follow_target(maximum))
        else:
            away = maximum - self.scroll.verticalScrollBar().value() > 40
            self.scroll_bottom_btn.setVisible(away)

    def _scroll_to_bottom(self) -> None:
        if not self._user_scrolled_up and self._selection_browser is None:
            vbar = self.scroll.verticalScrollBar()
            self._set_scroll_value(self._follow_target(vbar.maximum()))

    def _scroll_to_bottom_forced(self) -> None:
        if self._insert_at is not None:
            return  # drawing above what is being read
        self._user_scrolled_up = False
        self._from_bottom = None
        self.scroll_bottom_btn.hide()
        vbar = self.scroll.verticalScrollBar()
        self._set_scroll_value(self._follow_target(vbar.maximum()))

    # --- composer -----------------------------------------------------------

    def _update_stats(self) -> None:
        chars = len(self.input.toPlainText())
        self.stats_label.setText(f"~{chars // 4} tokens" if chars >= 40 else "")

    def _pick_attachments_dialog(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            "Adjuntar fotos o archivos (todas las extensiones)",
            "",
            "Todos los archivos (*)",
        )
        if paths:
            self.attach_files(paths)

    def attach_files(self, paths: list[str]) -> None:
        for p in paths:
            if p and Path(p).is_file():
                self._pending_attachments.append({"kind": "file", "path": str(Path(p).resolve()), "name": Path(p).name})
        self._render_attachments_strip()

    def attach_image_bytes(self, raw_bytes: bytes, filename: str = "captura.png") -> None:
        if not raw_bytes:
            return
        self._pending_attachments.append({"kind": "bytes", "raw": raw_bytes, "name": filename})
        self._render_attachments_strip()

    def switch_draft(self, previous, current) -> None:
        """Keep unsent text, clipboard images and keyboard history with their chat."""
        if previous == current:
            return
        text = self.input.toPlainText()
        if text or self._pending_attachments or self.input._history:
            self._drafts[previous] = (text, self._pending_attachments, self.input._history)
        text, self._pending_attachments, self.input._history = self._drafts.pop(current, ("", [], []))
        self.input._history_index = -1
        self.input._current_draft = ""
        self.input.setPlainText(text)
        self.input.moveCursor(QTextCursor.MoveOperation.End)
        self._render_attachments_strip()

    def forget_draft(self, key) -> None:
        self._drafts.pop(key, None)

    def take_pending_attachments(self) -> list[dict]:
        items = list(self._pending_attachments)
        self._pending_attachments.clear()
        self._render_attachments_strip()
        return items

    def _remove_attachment_at(self, idx: int) -> None:
        if 0 <= idx < len(self._pending_attachments):
            self._pending_attachments.pop(idx)
            self._render_attachments_strip()

    def _render_attachments_strip(self) -> None:
        while self._attachments_layout.count() > 1:
            item = self._attachments_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        if not self._pending_attachments:
            self.attachments_strip.hide()
            return
        from core.attachment_router import classify_extension
        for idx, att in enumerate(self._pending_attachments):
            chip = QFrame(self.attachments_strip)
            theme.set_role(chip, "attachmentChip")
            row = QHBoxLayout(chip)
            row.setContentsMargins(6, 4, 6, 4)
            row.setSpacing(6)
            name = att.get("name", "archivo")
            ext = Path(name).suffix.lower()
            is_img = att.get("kind") == "bytes" or classify_extension(ext) == "image"
            if is_img:
                pm = QPixmap()
                if att.get("kind") == "bytes":
                    pm.loadFromData(att["raw"])
                else:
                    pm.load(att["path"])
                if not pm.isNull():
                    thumb = QLabel(chip)
                    thumb.setPixmap(pm.scaled(42, 42, Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation))
                    thumb.setFixedSize(42, 42)
                    thumb.setStyleSheet("border: none;")
                    row.addWidget(thumb)
            else:
                badge = QLabel((ext.lstrip(".") or "FILE").upper()[:6], chip)
                theme.set_role(badge, "pill", "info")
                row.addWidget(badge)
            lbl = QLabel(name[:24] + ("…" if len(name) > 24 else ""), chip)
            theme.set_role(lbl, "secondary")
            lbl.setToolTip(att.get("path", name))
            row.addWidget(lbl)
            rm = QPushButton("×", chip)
            rm.setFixedSize(18, 18)
            theme.set_role(rm, "removeButton")
            rm.clicked.connect(lambda _=False, i=idx: self._remove_attachment_at(i))
            row.addWidget(rm)
            self._attachments_layout.insertWidget(self._attachments_layout.count() - 1, chip)
        self.attachments_strip.show()

    def _submit(self) -> None:
        text = self.input.toPlainText().strip()
        if not text and not self._pending_attachments:
            return
        if not text and self._pending_attachments:
            text = "Revisa los archivos adjuntos."
        self.input.clear()
        self.input.last_typed = float("-inf")  # sent: nobody is writing any more
        self.prompt_submitted.emit(text)

    def _set_state(self, state: str, text: str) -> None:
        text = text.removeprefix("● ")
        self.status_label.setText(text)
        # Quiet when idle, like Claude or ChatGPT; it speaks up while working or on errors.
        self.status_label.setVisible(state != "ready")
        self.status_label.setProperty("state", state)
        theme.repolish(self.status_label)

    # --- composer notices ---------------------------------------------------

    def set_composer_notice(
        self,
        key: str,
        text: str,
        action_label: str | None = None,
        callback=None,
        dismissible: bool = False,
        on_dismiss=None,
    ) -> QFrame:
        """Show or update a persistent notice anchored right above the prompt composer."""
        if key in self._composer_notices:
            self.clear_composer_notice(key)
        notice = QFrame(self.composer_notices_container)
        notice.setObjectName("composerNotice")

        row = QHBoxLayout(notice)
        row.setContentsMargins(10, 6, 10, 6)
        row.setSpacing(8)
        label = QLabel(text, notice)
        label.setObjectName("composerNoticeText")
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)

        row.addWidget(label, stretch=1)
        notice.notice_label = label
        notice.action_button = None
        if action_label:
            btn = QPushButton(action_label, notice)
            if callable(callback):
                btn.clicked.connect(lambda _checked=False, cb=callback: cb())
            row.addWidget(btn)
            notice.action_button = btn
        notice.close_button = None
        if dismissible:
            close = QPushButton("[x]", notice)
            close.setAccessibleName("Cerrar aviso")
            close.setToolTip("Cerrar este aviso")
            def _dismiss(_checked=False, k=key, cb=on_dismiss):
                self.clear_composer_notice(k)
                if callable(cb):
                    cb()
            close.clicked.connect(_dismiss)
            row.addWidget(close)
            notice.close_button = close
        if key == "plan_mode":
            label.setToolTip(text)
            if self._split_controls:
                label.setText("Plan · solo lectura")
        self._composer_notices[key] = notice
        self._composer_notices_layout.addWidget(notice)
        self.composer_notices_container.show()
        return notice

    def clear_composer_notice(self, key: str) -> bool:
        """Remove a persistent composer notice by key."""
        notice = self._composer_notices.pop(key, None)
        if notice is None:
            return False
        self._composer_notices_layout.removeWidget(notice)
        notice.hide()
        notice.deleteLater()
        if not self._composer_notices:
            self.composer_notices_container.hide()
        return True

    # --- message records / actions -----------------------------------------

    def message_records(self) -> list[dict]:
        """Ordered [{role, content}] as shown; index = action target."""
        return [dict(item) for item in self._message_records]

    def _register_message(self, role: str, content: str, widget) -> int:
        record = {"role": role, "content": content}
        index = len(self._message_records) if self._record_at is None else self._record_at
        self._message_records.insert(index, record)
        if self._record_at is not None:
            self._record_at += 1
        # Its place is looked up when pressed: older messages can arrive above it.
        widget.retry_requested.connect(lambda r=record: self.message_retry_requested.emit(self._record_index(r)))
        widget.branch_requested.connect(lambda r=record: self.message_branch_requested.emit(self._record_index(r)))
        return index

    def _record_index(self, record: dict) -> int:
        return next((i for i, item in enumerate(self._message_records) if item is record), -1)

    def _choose_recommendation(self, text: str) -> None:
        # Clicking a neon bubble sends it as the next message; while a turn
        # is running it lands in the composer instead of being lost.
        if self.stop_button.isVisible():
            self._use_suggestion(text)
        else:
            self.prompt_submitted.emit(text)

    # --- approvals ----------------------------------------------------------

    def add_approval_card(self, approval_id: str, tool_name: str, arguments: dict,
                          diff: str, origin: str = "", *, take_keyboard: bool = True) -> ApprovalCard:
        card = ApprovalCard(approval_id, tool_name, arguments, diff, self, origin=origin)
        card.set_compact(self._compact)
        self._active_approval_card = card
        card.decision_made.connect(self._apply_reading_width)
        self._apply_reading_width()
        self._insert(card)
        self.set_agent_progress({"phase": "approval", "tool": tool_name})
        self._scroll_to_bottom_forced()
        card.typed.connect(self._type_in_composer)
        self._offer_keyboard(card, from_composer=take_keyboard)
        return card

    def _offer_keyboard(self, card: ApprovalCard, *, from_composer: bool) -> None:
        """The composer is where the cursor rests after sending: empty and quiet, it hands the
        keyboard to the question of its own turn. A message being written always keeps it."""
        if card._decided or self.input.toPlainText().strip():
            return
        focus = QApplication.focusWidget()
        if focus is not self.input:
            if not isinstance(focus, (QPlainTextEdit, QLineEdit)):
                card.reject_button.setFocus()
        elif from_composer:
            quiet = time.monotonic() - self.input.last_typed
            if quiet < 1.0:
                QTimer.singleShot(int(1000 * (1.0 - quiet)) + 20, card,
                                  lambda: self._offer_keyboard(card, from_composer=True))
                return
            card.decision_made.connect(self._keyboard_back)
            card.take_keyboard()

    def _type_in_composer(self, text: str) -> None:
        self.input.setFocus()
        self.input.insertPlainText(text)

    def _keyboard_back(self, _decision) -> None:
        """The answered card returns the keyboard it took, unless the person already moved on."""
        focus = QApplication.focusWidget()
        if focus is None or not isinstance(focus, (QPlainTextEdit, QLineEdit)):
            self.input.setFocus()

    def active_approval_card(self) -> ApprovalCard | None:
        return self._active_approval_card

    # --- public message API ---------------------------------------------------

    def add_user_message(self, text: str, attachments: list[str] | None = None) -> None:
        bubble = MessageBubble(text, is_user=True, attachments=attachments)
        self._register_message("user", text, bubble)
        self._insert(bubble)
        self._scroll_to_bottom_forced()

    def start_assistant_stream(self) -> None:
        self._streaming_bubble = StreamingAssistantBubble(self)
        self._insert(self._streaming_bubble)
        if not self._replaying:
            self.set_status_working()
        self._scroll_to_bottom()

    def append_chunk(self, chunk: str) -> None:
        if self._streaming_bubble is None or self._streaming_bubble._tool_cards:
            if self._streaming_bubble is not None:
                previous = self._streaming_bubble
                previous.finish()
                previous.finish_reasoning("paso previo")
                previous.collapse_tools()
                if previous.visible_text().strip():
                    self._register_message("assistant", previous.visible_text(), previous)
            self.start_assistant_stream()
        self._streaming_bubble.append_chunk(chunk)
        if self.live and not self._replaying:
            self.life.fed(len(chunk))
        self._scroll_to_bottom()

    def append_reasoning(self, text: str) -> None:
        if self._streaming_bubble is None:
            self.start_assistant_stream()
        self._streaming_bubble.append_reasoning(text)
        if self.live and not self._replaying:
            self.life.fed(len(text))
        self._scroll_to_bottom()

    def add_tool_call(self, tool_name: str, arguments: dict) -> ToolCard | None:
        if self._streaming_bubble is None:
            self.start_assistant_stream()
        card = self._streaming_bubble.add_tool_card(tool_name, arguments)
        self._scroll_to_bottom()
        return card

    def add_replayed_tool(self, segment: dict) -> None:
        """A saved tool call, as a compact card like the live one."""
        card = self.add_tool_call(segment.get("name", "herramienta"), segment.get("arguments") or {})
        if card is None:
            return
        success = segment.get("success")
        error_code = segment.get("error_code", "")
        card.set_result(bool(success) if success is not None else True, segment.get("result") or "",
                        segment.get("stderr") or "", segment.get("evidence") or {},
                        cancelled=error_code == "CANCELLED", error_code=error_code,
                        returncode=segment.get("returncode"))
        duration = segment.get("duration")
        if duration is not None:  # beside the result: inside it, the JSON of a listing stopped being JSON
            card.status_label.setToolTip(f"{card.status_label.toolTip()} · duró {duration:.1f} s")
        if success is None:
            card.status_label.setText("guardada · sin estado")

    def end_assistant_stream(self, reasoning_status="turno cerrado · puede ser parcial") -> None:
        if self._streaming_bubble is not None:
            bubble = self._streaming_bubble
            recommendations = bubble.finish()
            bubble.finish_reasoning(reasoning_status)
            bubble.collapse_tools()
            if bubble.visible_text().strip():
                self._register_message("assistant", bubble.visible_text(), bubble)
            if recommendations:
                row = RecommendationRow(recommendations, self)
                row.chosen.connect(self._choose_recommendation)
                self._insert(row)
        self._streaming_bubble = None
        if not self._replaying:
            self.set_status_ready()
        self._scroll_to_bottom()

    def add_change_summary(self, decisions) -> None:
        self._insert(ChangeSummary(decisions, self.change_requested.emit))
        self._scroll_to_bottom()

    def add_system_message(self, text: str) -> None:
        label = QLabel()
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setText(text)
        label.setObjectName("systemMessage")
        _shrinkable(label)
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._insert(label)
        self._scroll_to_bottom()

    def add_compact_capsule(self, title: str, body: str) -> QFrame:
        """The /compact capsule: what was folded, visible and expandable.

        Header and the first lines always show; the full deterministic
        summary is one tap away instead of flooding the transcript.
        """
        card = QFrame(self)
        card.setObjectName("approvalCard")
        card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        box = QVBoxLayout(card)
        box.setContentsMargins(14, 10, 14, 10)
        box.setSpacing(8)
        hdr = QLabel(title)
        hdr.setObjectName("approvalTitle")
        hdr.setTextFormat(Qt.TextFormat.PlainText)
        _shrinkable(hdr)
        box.addWidget(hdr)
        preview = body if len(body) <= 1200 else body[:1200].rstrip() + "…"
        label = QLabel(preview)
        label.setObjectName("compactCapsuleBody")
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        _shrinkable(label)
        label.setStyleSheet(f"color: {theme.TEXT_DIM}; font-size: 12px;")
        box.addWidget(label)
        card.capsule_body = label
        if preview != body:
            toggle = QPushButton("Ver cápsula completa")
            toggle.setProperty("variant", "primary")
            def flip(_checked=False, btn=toggle, lab=label, full=body, short=preview):
                expanded = lab.text() == full
                lab.setText(short if expanded else full)
                btn.setText("Ver cápsula completa" if expanded else "Ocultar cápsula")
            toggle.clicked.connect(flip)
            card.capsule_toggle = toggle
            box.addWidget(toggle)
        self._insert(card)
        self._scroll_to_bottom()
        return card

    def add_recovery_card(
        self,
        title: str,
        detail: str,
        actions: list[tuple[str, callable]] | None = None,
        model_switcher: tuple[list[str], str, callable] | None = None,
        provider_switcher: tuple[list[str], str, callable] | None = None,
    ) -> QFrame:
        """Actionable recovery card when a turn fails, cancels, or hits a workspace guard."""
        from PySide6.QtWidgets import QComboBox
        card = QFrame(self)
        card.setObjectName("approvalCard")
        card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        box = QVBoxLayout(card)
        box.setContentsMargins(14, 10, 14, 10)
        box.setSpacing(8)
        hdr = QLabel(title)
        hdr.setObjectName("approvalTitle")
        hdr.setTextFormat(Qt.TextFormat.PlainText)
        _shrinkable(hdr)
        box.addWidget(hdr)
        body = QLabel(detail)
        body.setTextFormat(Qt.TextFormat.PlainText)
        _shrinkable(body)
        body.setStyleSheet(f"color: {theme.TEXT_DIM}; font-size: 12px;")
        box.addWidget(body)
        if model_switcher is not None:
            models, current_model, on_retry_model = model_switcher
            sw_lbl = QLabel("Cambiar modelo del mismo provider y reintentar:")
            sw_lbl.setStyleSheet(f"color: {theme.TEXT_DIM}; font-size: 11px;")
            _shrinkable(sw_lbl)
            box.addWidget(sw_lbl)
            combo = QComboBox(card)
            combo.setEditable(True)
            combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
            combo.setMinimumWidth(140)
            ordered = [m for m in models if m != current_model]
            if current_model and current_model not in ordered:
                ordered.append(current_model)
            for m in ordered:
                combo.addItem(model_icon(m), m)
            if ordered:
                combo.setCurrentIndex(0)
            elif current_model:
                combo.setCurrentText(current_model)
            card.model_combo = combo
            box.addWidget(combo)
            sw_btn = QPushButton("Cambiar modelo y reintentar")
            sw_btn.setProperty("variant", "primary")
            sw_btn.clicked.connect(lambda _=False, c=combo, cb=on_retry_model: cb(c.currentText().strip()))
            card.switch_retry_button = sw_btn
            box.addWidget(sw_btn)
        if provider_switcher is not None:
            providers, current_provider, on_retry_provider = provider_switcher
            sw_lbl = QLabel("Cambiar de proveedor y reintentar (otro modelo del mismo proveedor no evita un límite de cuenta):")
            sw_lbl.setStyleSheet(f"color: {theme.TEXT_DIM}; font-size: 11px;")
            _shrinkable(sw_lbl)
            box.addWidget(sw_lbl)
            combo = QComboBox(card)
            combo.setMinimumWidth(140)
            for name in providers:
                if name != current_provider:
                    combo.addItem(name)
            card.provider_combo = combo
            box.addWidget(combo)
            sw_btn = QPushButton("Cambiar de proveedor y reintentar")
            sw_btn.setProperty("variant", "primary")
            sw_btn.setEnabled(combo.count() > 0)
            if combo.count() == 0:
                sw_btn.setToolTip("No hay otro proveedor configurado; configúralo en Conexiones")
            sw_btn.clicked.connect(lambda _checked=False, c=combo, cb=on_retry_provider: cb(c.currentText().strip()))
            card.provider_retry_button = sw_btn
            box.addWidget(sw_btn)
        if actions:
            row = QHBoxLayout()
            row.setSpacing(8)
            for idx, (label, callback) in enumerate(actions):
                btn = QPushButton(label)
                if idx == 0 and model_switcher is None and provider_switcher is None:
                    btn.setProperty("variant", "primary")
                # clicked(bool) would overwrite the callback's first argument
                # (the saved prompt became False and retry silently did nothing).
                btn.clicked.connect(lambda _checked=False, cb=callback: cb())
                card.__dict__.setdefault("action_buttons", []).append(btn)
                row.addWidget(btn)
            row.addStretch(1)
            box.addLayout(row)
        self._insert(card)
        self._scroll_to_bottom()
        return card

    def add_steer_queued(self, text: str) -> None:
        queue = getattr(self, "_steer_queue", None)
        if queue is None:
            queue = self._steer_queue = []
        queue.append(text)
        self._render_steer_queue()

    def mark_steer_applied(self, text: str) -> None:
        queue = getattr(self, "_steer_queue", [])
        if text in queue:
            queue.remove(text)
        self._render_steer_queue()
        self.add_user_message(text)

    def set_steer_queue(self, texts) -> None:
        """La cola persistente manda: el aviso refleja panel/worker, sin duplicar."""
        self._steer_queue = list(texts)
        self._render_steer_queue()

    def clear_steer_queue(self) -> None:
        self._steer_queue = []
        self._render_steer_queue()

    def _render_steer_queue(self) -> None:
        queue = getattr(self, "_steer_queue", [])
        if not queue:
            self.clear_composer_notice("steer")
            return
        lines = "\n".join(f"[->] Instrucción en cola: {item}" for item in queue)
        self.set_composer_notice("steer", lines + "\nEntra en el siguiente paso, sin detener el turno.")

    def set_status_working(self) -> None:
        if not self._progress_timer.isActive():
            self.set_agent_progress({"phase": "provider_wait", "step": 1})
        # Steer, like the TUI: the composer stays editable while it works;
        # sending queues an instruction for the next step, never cancels.
        self.send_button.setEnabled(True)
        self.send_button.setVisible(True)
        self.send_button.setToolTip("Enviar una instrucción para el siguiente paso")
        self.stop_button.setEnabled(True)
        self.stop_button.setVisible(True)
        self.input.setReadOnly(False)
        self.input.setPlaceholderText("Añade una instrucción para el siguiente paso…")

    def finish_turn(self, happy: bool = True) -> None:
        """The real turn ended; only then does the scenery celebrate or rest."""
        if self.live:
            self.live = False
            self.life.finish(happy)
            self.bay.show_state("done" if happy else "failed")

    def _keyboard_is_free(self) -> bool:
        """True when nobody is using the keyboard outside this chat (the editor, the terminal, a filter…)."""
        focus = self.window().focusWidget()
        return focus is None or focus is self.window() or self.isAncestorOf(focus)

    def set_status_ready(self) -> None:
        free = self._keyboard_is_free()  # hiding the stop button below already moves the focus
        self._progress_timer.stop()
        self._show_retry_now(False)
        self._progress_phase = ""
        self._set_state("ready", "Listo")
        self.send_button.setEnabled(True)
        self.send_button.setVisible(True)
        self.stop_button.setEnabled(False)
        self.stop_button.setVisible(False)
        self.stop_button.setText("Detener")
        self.input.setReadOnly(False)
        self.input.setPlaceholderText("Pide un cambio o haz una pregunta…")
        self.send_button.setToolTip("Enviar · Enter")
        if free:
            self.input.setFocus()

    def set_status_error(self, message: str) -> None:
        self._progress_timer.stop()
        self._show_retry_now(False)
        self._progress_phase = ""
        self._set_state("error", f"Error: {message}")
        self.send_button.setEnabled(True)
        self.send_button.setVisible(True)
        self.stop_button.setEnabled(False)
        self.stop_button.setVisible(False)
        self.input.setReadOnly(False)
        self.input.setPlaceholderText("Pide un cambio o haz una pregunta…")
        self.send_button.setToolTip("Enviar · Enter")

    def set_agent_progress(self, event: dict) -> None:
        phase = event.get("phase", "provider_wait")
        if self._progress_phase == "stopping" and phase != "stopping":
            return
        now = time.monotonic()
        tool = event.get("tool", "")
        if (phase, tool) != (self._progress_phase, self._progress_tool):
            self._phase_at = now
        self._activity_at = now
        self._progress_phase, self._progress_tool = phase, tool
        self._progress_step = event.get("step", self._progress_step)
        self._progress_max_steps = event.get("max_steps", self._progress_max_steps)
        # A chain note ("Respondió X vía la cadena") stays for the step;
        # retry/compact notes always replace it with their own clock text.
        if event.get("note") or phase in {"retrying", "compacting", "provider_wait"}:
            self._progress_note = event.get("note", "")
        self._retry_event = event if phase == "retrying" else {}
        self._show_retry_now(phase == "retrying" and bool(event.get("can_retry_now")))
        self._progress_timer.start()
        self._render_progress()
        if self.live:
            self.life.set_phase(phase, tool)
            if phase not in {"tool", "approval", "stopping"}:  # those come with the path they touch
                self.bay.show_state("thinking")

    def _render_progress(self) -> None:
        labels = {"provider_wait": "Esperando respuesta del modelo",
                  "project": "Preparando la vista del proyecto",
                  "provider_activity": self._progress_note or "Recibiendo actividad del modelo",
                  "tool_arguments": "Recibiendo una llamada de herramienta",
                  "text": "Recibiendo texto" + (f" · {self._progress_note}" if self._progress_note.startswith("Respondió ") else ""),
                  "reasoning": "Recibiendo razonamiento del modelo",
                  "finalizing": "Solicitando respuesta final · descubrimiento repetido",
                  "tool": f"Ejecutando {self._progress_tool}",
                  "approval": "Esperando tu aprobación",
                  "retrying": self._progress_note or "Reintentando",
                  "compacting": self._progress_note or "Acortando el contexto",
                  "stopping": "Deteniendo el agente"}
        phase = self._progress_phase
        now = time.monotonic()
        elapsed = int(now - self._phase_at)
        step = (
            f" · paso {self._progress_step}/{self._progress_max_steps}"
            if self._progress_max_steps
            else (f" · paso {self._progress_step}" if self._progress_step else "")
        )
        quiet = int(now - self._activity_at)
        waiting = f" · sin nuevos eventos {quiet}s" if quiet >= 15 and phase != "approval" else ""
        if phase == "retrying":  # its own countdown is the only clock that matters
            retry = getattr(self, "_retry_event", {})
            clock = ""
            if retry.get("attempt"):
                clock = (f" · reconexión {retry.get('elapsed', 0)}s de 180s"
                         f" · quedan {retry.get('remaining', 0)}s de intentos")
            self._set_state("working", labels[phase] + clock + step)
        else:
            self._set_state("working", f"{labels.get(phase, 'Preparando turno')} · {elapsed}s{step}{waiting}")
        self.status_label.setToolTip("Este estado refleja eventos recibidos del agente. La ausencia de texto no demuestra que el modelo esté pensando ni que haya terminado.")

    def set_status_stopping(self) -> None:
        self.set_agent_progress({"phase": "stopping"})
        self.stop_button.setEnabled(False)
        self.stop_button.setText("Deteniendo…")

    def clear_log(self) -> None:
        self._end_selection()
        while self.messages_layout.count() > 1:
            item = self.messages_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self._streaming_bubble = None
        self._active_approval_card = None
        self._earlier, self._earlier_button, self._from_bottom = [], None, None
        self._apply_reading_width()
        self._message_records = []
        self.transcript_cleared.emit()
        self.bay.rest()
        self.stack.setCurrentWidget(self.empty_state)
        self._sync_empty_layout()
