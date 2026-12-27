"""A CI job as the page of Actions shows it: its steps, and what each one printed when it is opened."""
from __future__ import annotations

import html

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QProgressBar, QScrollArea, QTextBrowser, QToolButton, QVBoxLayout, QWidget

from core.github_hub import seconds_between, tone_of
from . import theme
from .gh_widgets import clock, lasted, plain
from .icons import icon
from .tool_details import console_html, plain_console

_MARKS = {"##[error]": (theme.ERR, ""), "##[warning]": (theme.WARN, ""), "##[notice]": (theme.ACCENT, ""),
          "##[debug]": (theme.TEXT_FAINT, ""), "[command]": (theme.ACCENT, "$ ")}
ROW_HEIGHT = 34


def step_html(text: str) -> str:
    """Escaped text with the colours of the terminal and the marks of the runner."""
    rows, inside = [], False
    for row in text.split("\n"):
        if row.startswith("##[endgroup]"):
            inside = False
            continue
        if row.startswith("##[group]"):
            inside = True
            rows.append(f"<b>▸ {html.escape(plain_console(row[9:]))}</b>")
            continue
        mark = next((mark for mark in _MARKS if row.startswith(mark)), None)
        if mark:
            colour, before = _MARKS[mark]
            body = f'<span style="color:{colour}">{before}{html.escape(plain_console(row[len(mark):]))}</span>'
        else:
            body = console_html(row)
        rows.append("  " + body if inside else body)
    return "\n".join(rows)


class StepRow(QFrame):
    """One step. Its text is laid out only when someone opens it."""

    def __init__(self, owner: "StepsView", key: str):
        super().__init__()
        self.owner, self.key = owner, key
        self.text = ""
        self.opened = False
        self.setObjectName("ciStep")
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)
        self.head = QToolButton()
        self.head.setObjectName("ciStepHead")
        self.head.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.head.setIconSize(QSize(18, 18))
        self.head.setMinimumHeight(ROW_HEIGHT)
        self.head.clicked.connect(self.toggle)
        row = QHBoxLayout()
        row.setContentsMargins(4, 0, 12, 0)
        row.addWidget(self.head, 1)
        self.time = QLabel()
        theme.set_role(self.time, "muted")
        row.addWidget(self.time)
        box.addLayout(row)
        self.running, self.started, self.name = False, "", ""
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(3)
        self.bar.setRange(0, 100)
        self.bar.setAccessibleName("Avance estimado con la última vez que pasó")
        self.bar.hide()
        box.addWidget(self.bar)
        self.body = QTextBrowser()
        self.body.setOpenLinks(False)
        self.body.setObjectName("ciStepLog")
        self.body.hide()
        box.addWidget(self.body)

    def show_step(self, step: dict, text: str) -> None:
        from .gh_views import CHECK_WORDS, state_symbol
        symbol, colour = state_symbol(step["state"])
        self.head.setIcon(icon(symbol, colour, 18))
        word = CHECK_WORDS.get(step["state"], step["state"].lower())
        self.head.setAccessibleName(f"{step['name']}: {word}")
        self.head.setToolTip(word.capitalize())
        self.running = step["state"] == "IN_PROGRESS"
        self.started, self.name = step["started"], step["name"]
        if not self.running:
            self.bar.hide()
            self.time.setText(lasted(step["started"], step["finished"]) if tone_of(step["state"]) != "run" else word)
        if text != self.text:
            self.text = text
            if self.opened:
                self._fill()
        self._mark()

    def tick(self, usual: int) -> None:
        if not self.running:
            return
        self.time.setText(clock(self.started, usual))
        # It waits near the end when it takes longer than usual: only GitHub says that it finished.
        self.bar.setValue(min(97, seconds_between(self.started) * 100 // usual) if usual else 0)
        self.bar.setVisible(usual >= 10)

    def _mark(self) -> None:
        self.head.setText(("▾  " if self.opened else "▸  " if self.text else "    ") + self.name)
        if self.head.property("silent") is not (not self.text):
            self.head.setProperty("silent", not self.text)
            theme.repolish(self.head)
        self.head.setCursor(Qt.CursorShape.PointingHandCursor if self.text else Qt.CursorShape.ArrowCursor)

    def toggle(self) -> None:
        if not self.text:
            return      # nothing to open yet
        self.set_open(not self.opened)
        self.owner.touched[self.key] = self.opened

    def set_open(self, opened: bool) -> None:
        opened = opened and bool(self.text)
        if opened != self.opened:
            self.opened = opened
            if opened:
                self._fill()
            self.body.setVisible(opened)
        self._mark()

    def _fill(self) -> None:
        self.body.setHtml(f'<pre style="margin:0; white-space:pre-wrap; font-family:{theme.MONO}; font-size:12px;">{step_html(self.text)}</pre>')
        lines = self.text.count("\n") + 1
        self.body.setFixedHeight(min(420, max(44, lines * 17 + 24)))
        # The end is where a failure explains itself. The height above counts only after the layout.
        QTimer.singleShot(0, self.body, self._to_end)

    def _to_end(self) -> None:
        bar = self.body.verticalScrollBar()
        bar.setValue(bar.maximum())
        self.owner.ensureWidgetVisible(self.body)


class StepsView(QScrollArea):
    """Keeps open what the person opened while the run moves on."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setObjectName("ciSteps")
        self.setAccessibleName("Pasos y salida del trabajo de CI")
        self.setStyleSheet(f"""
            QScrollArea#ciSteps {{ border: 1px solid {theme.BORDER_SOFT}; border-radius: 10px; background: {theme.SURFACE}; }}
            QWidget#ciStepsBody {{ background: transparent; }}
            QFrame#ciStep {{ border: none; }}
            QProgressBar {{ border: none; border-radius: 1px; background: {theme.BORDER_SOFT}; margin: 0 12px 0 34px; }}
            QProgressBar::chunk {{ border-radius: 1px; background: {theme.ACCENT}; }}
            QToolButton#ciStepHead {{ border: none; background: transparent; text-align: left; font-weight: 500; }}
            QToolButton#ciStepHead:hover {{ background: {theme.SURFACE_2}; border-radius: 6px; }}
            QToolButton#ciStepHead[silent="true"] {{ color: {theme.TEXT_DIM}; background: transparent; }}
            QTextBrowser#ciStepLog {{ background: {theme.BG}; border: none; border-radius: 6px; padding: 6px 10px; margin: 0 8px 6px 30px; }}
        """)
        body = QWidget()
        body.setObjectName("ciStepsBody")
        self.setWidget(body)
        self.box = QVBoxLayout(body)
        self.box.setContentsMargins(8, 10, 8, 10)
        self.box.setSpacing(1)
        self.title = plain("", "ghCardTitle")
        self.box.addWidget(self.title)
        self.note = plain("", "repoMetadata")
        self.box.addWidget(self.note)
        self.rows: list[StepRow] = []
        self.box.addStretch(1)
        self.job = None
        self.touched: dict[str, bool] = {}   # what the person opened or closed in this job

    def show_job(self, job: dict, texts: list[str] | None, note: str = "") -> None:
        """``texts`` has one entry for each step, or one for the whole log when GitHub names no steps."""
        if self.job != job["id"]:
            self.job, self.touched = job["id"], {}
            self.verticalScrollBar().setValue(0)
        self.title.setText(job["name"])
        self.note.setText(note)
        self.note.setVisible(bool(note))
        steps, texts, whole = list(job["steps"]), list(texts or []), False
        if len(texts) != len(steps):
            whole = len(texts) == 1
            texts = [""] * len(steps) + texts[:1] * whole
            if whole:
                steps.append({"name": "Registro completo", "state": job["state"], "started": "", "finished": "", "number": 0})
        while len(self.rows) > len(steps):
            row = self.rows.pop()
            self.box.removeWidget(row)
            row.deleteLater()
        while len(self.rows) < len(steps):
            row = StepRow(self, "")
            self.rows.append(row)
            self.box.insertWidget(self.box.count() - 1, row)
        for index, (row, step, text) in enumerate(zip(self.rows, steps, texts)):
            row.key = f"{step['number'] or index}:{step['name']}"
            row.show_step(step, text)
            # Like the page of Actions: what failed opens by itself, the rest waits for a click.
            row.set_open(self.touched.get(row.key, tone_of(step["state"]) == "err" or whole))
        self.show()

    def tick(self, timings: dict) -> None:
        usual = timings.get(self.title.text(), {})
        for row in self.rows:
            row.tick(usual.get(row.name, 0))

    def clear(self) -> None:
        self.job, self.touched = None, {}
        for row in self.rows:
            self.box.removeWidget(row)
            row.deleteLater()
        self.rows = []
        self.hide()

    def toPlainText(self) -> str:  # noqa: N802 (same name as the text views)
        parts = [self.title.text(), self.note.text() if not self.note.isHidden() else ""]
        parts += [row.name + ("\n" + row.body.toPlainText() if row.opened else "") for row in self.rows]
        return "\n".join(part for part in parts if part)
