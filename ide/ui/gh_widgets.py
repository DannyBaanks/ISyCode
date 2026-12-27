"""Painted pieces of the GitHub view: rows, the lit village of the year and the diff reader."""

from __future__ import annotations

import html
import math
import re
from datetime import datetime, timezone

from PySide6.QtCore import QEvent, QPointF, QRect, QRectF, QSize, Qt, QUrl, Signal
from PySide6.QtGui import (QColor, QDesktopServices, QFont, QFontMetrics, QPainter, QPainterPath, QPen,
                           QSyntaxHighlighter, QTextCharFormat)
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPlainTextEdit,
                               QPushButton, QStyle, QStyledItemDelegate, QTextBrowser, QToolTip, QVBoxLayout, QWidget)

from . import theme
from .icons import icon
from .motion import FAST, ease, motion

ROW = Qt.ItemDataRole.UserRole          # what the row stands for
VIEW = Qt.ItemDataRole.UserRole + 1     # what the row shows

MERGED = "#b48cf2"
TONES = {"ok": theme.OK, "err": theme.ERR, "warn": theme.WARN, "run": theme.ACCENT, "none": theme.TEXT_DIM,
         "merged": MERGED, "info": theme.TEXT}
PILL_BG = {"ok": theme.DIFF_ADD_BG, "err": theme.DIFF_DEL_BG, "warn": "#2e2716", "run": theme.ACCENT_DIM,
           "none": theme.SURFACE_3, "merged": "#2a2338", "info": theme.SURFACE_3}
MONTHS = ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic")


def parse_date(value: str) -> datetime | None:
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)
    except (ValueError, TypeError, AttributeError):
        return None


def ago(value: str, now: datetime | None = None) -> str:
    moment = parse_date(value)
    if moment is None:
        return ""
    seconds = ((now or datetime.now(timezone.utc)) - moment).total_seconds()
    if seconds < 60:
        return "ahora"
    for limit, size, unit in ((3600, 60, "min"), (86400, 3600, "h"), (86400 * 30, 86400, "d")):
        if seconds < limit:
            return f"hace {int(seconds // size)} {unit}"
    moment = moment.astimezone()
    return f"{moment.day} {MONTHS[moment.month - 1]} {moment.year}"


def full_date(value: str) -> str:
    moment = parse_date(value)
    if moment is None:
        return "sin fecha"
    moment = moment.astimezone()
    return f"{moment.day} {MONTHS[moment.month - 1]} {moment.year}, {moment:%H:%M}"


def lasted(started: str, finished: str) -> str:
    begin, end = parse_date(started), parse_date(finished)
    if begin is None or end is None or end < begin:
        return ""
    seconds = int((end - begin).total_seconds())
    if seconds < 60:
        return f"{seconds} s"
    return f"{seconds // 60} min {seconds % 60} s" if seconds < 3600 else f"{seconds // 3600} h {seconds % 3600 // 60} min"


def clock(started: str, usual: int = 0) -> str:
    """Time of something that is running, and what it usually takes."""
    if parse_date(started) is None:
        return ""
    gone = lasted(started, datetime.now(timezone.utc).isoformat()) or "0 s"
    if not usual:
        return gone
    return f"{gone} de ~{usual} s" if usual < 60 else f"{gone} de ~{round(usual / 60)} min"


def pill(text: str = "", tone: str = "none") -> QLabel:
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    set_pill(label, text, tone)
    return label


def set_pill(label: QLabel, text: str, tone: str = "none") -> None:
    label.setText(text)
    label.setVisible(bool(text))
    label.setObjectName("ghPill")
    if label.property("tone") != tone:
        label.setProperty("tone", tone)
        theme.repolish(label)


def plain(text: str = "", role: str = "", *, wrap=True) -> QLabel:
    """Every text that comes from GitHub goes through a label that cannot read HTML."""
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(wrap)
    if role:
        label.setObjectName(role)
    return label


def button(text: str, symbol: str = "", action=None, *, variant: str = "", tip: str = "") -> QPushButton:
    made = QPushButton(" " + text if symbol and text else text)     # air between the icon and the words
    if symbol:
        made.setIcon(icon(symbol, theme.PRIMARY_FG if variant == "primary" else theme.TEXT_DIM, 18))
    if variant:
        made.setProperty("variant", variant)
    if tip:
        made.setToolTip(tip)
        if not text:
            made.setAccessibleName(tip)
    if action is not None:
        made.clicked.connect(lambda _checked=False: action())
    return made


# --- rows -------------------------------------------------------------------------------------
class RowDelegate(QStyledItemDelegate):
    """One row for every list. The data is a dict: ``symbol``/``color`` or ``dot``, ``title``, ``sub``,
    ``pills`` [(text, tone)], ``right`` and ``marks`` [(symbol, color)]."""

    HEIGHT = 58

    def sizeHint(self, _option, index) -> QSize:  # noqa: N802 (Qt API)
        data = index.data(VIEW) or {}
        return QSize(120, 34 if "header" in data else self.HEIGHT)

    def paint(self, painter: QPainter, option, index) -> None:
        data = index.data(VIEW) or {}
        area = option.rect
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        font = QFont(option.font)
        font.setPixelSize(theme.FONT_MD)
        small = QFont(font)
        small.setPixelSize(theme.FONT_XS)
        if "header" in data:
            small.setWeight(QFont.Weight.DemiBold)
            painter.setFont(small)
            painter.setPen(QColor(theme.TEXT_FAINT))
            painter.drawText(area.adjusted(12, 8, -12, 0), Qt.AlignmentFlag.AlignVCenter, data["header"])
            painter.restore()
            return
        body = QRectF(area).adjusted(2, 1, -2, -1)
        if option.state & QStyle.StateFlag.State_Selected:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(theme.SURFACE_3))
            painter.drawRoundedRect(body, 8, 8)
        elif option.state & QStyle.StateFlag.State_MouseOver:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(theme.SURFACE_2))
            painter.drawRoundedRect(body, 8, 8)
        left, right = area.left() + 12, area.right() - 12
        if data.get("symbol"):
            icon(data["symbol"], data.get("color", theme.TEXT_DIM), 20).paint(painter, left, area.center().y() - 9, 20, 20)
            left += 30
        elif data.get("dot"):
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(data["dot"]))
            painter.drawEllipse(QPointF(left + 5, area.center().y() - 9), 5, 5)
            left += 20
        metrics = QFontMetrics(small, option.widget) if option.widget is not None else QFontMetrics(small)
        middle = area.center().y()
        if data.get("right"):
            width = metrics.horizontalAdvance(data["right"])
            painter.setFont(small)
            painter.setPen(QColor(theme.TEXT_FAINT))
            painter.drawText(QRect(left, area.top(), right - left + 1, area.height()),
                             Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, data["right"])
            right -= width + 14
        for symbol, color in reversed(data.get("marks", ())):
            icon(symbol, color, 16).paint(painter, right - 16, middle - 8, 16, 16)
            right -= 22
        if data.get("bar"):
            # What is missing grows to the left and what is new to the right, on a scale where one is visible and a thousand fits.
            behind, ahead = data["bar"]
            axis = right - 66
            painter.setFont(small)
            painter.setPen(QPen(QColor(theme.BORDER), 1))
            painter.drawLine(QPointF(axis, middle - 9), QPointF(axis, middle + 10))
            for number, side, color in ((behind, -1, theme.TEXT_FAINT), (ahead, 1, theme.ACCENT)):
                size = min(1.0, math.log1p(number) / math.log1p(500)) * 34
                if number:
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(QColor(color))
                    painter.drawRoundedRect(QRectF(axis + 3 if side > 0 else axis - 3 - size, middle - 3, size, 7), 2, 2)
                painter.setPen(QColor(color if number else theme.TEXT_FAINT))
                gap = int(size) + 8
                spot = QRect(axis + gap, middle - 9, 40, 20) if side > 0 else QRect(axis - gap - 40, middle - 9, 40, 20)
                painter.drawText(spot, Qt.AlignmentFlag.AlignVCenter | (Qt.AlignmentFlag.AlignLeft if side > 0 else Qt.AlignmentFlag.AlignRight), str(number))
            right = axis - 78
        for text, tone in reversed(data.get("pills", ())):
            width = metrics.horizontalAdvance(text) + 18
            if right - width < left + 150:
                break
            box = QRectF(right - width, middle - 11, width, 22)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(PILL_BG.get(tone, theme.SURFACE_3)))
            painter.drawRoundedRect(box, 11, 11)
            painter.setFont(small)
            painter.setPen(QColor(TONES.get(tone, tone if tone.startswith("#") else theme.TEXT_DIM)))
            painter.drawText(box, Qt.AlignmentFlag.AlignCenter, text)
            right -= width + 6
        room = max(20, right - left)
        font.setWeight(QFont.Weight.Medium)
        painter.setFont(font)
        painter.setPen(QColor(theme.TEXT_FAINT if data.get("quiet") else theme.TEXT))
        has_sub = bool(data.get("sub"))
        painter.drawText(QRect(left, middle - (20 if has_sub else 10), room, 20), Qt.AlignmentFlag.AlignVCenter,
                         QFontMetrics(font).elidedText(data.get("title", ""), Qt.TextElideMode.ElideRight, room))
        if has_sub:
            painter.setFont(small)
            painter.setPen(QColor(theme.TEXT_DIM))
            painter.drawText(QRect(left, middle + 2, room, 18), Qt.AlignmentFlag.AlignVCenter,
                             metrics.elidedText(data["sub"], Qt.TextElideMode.ElideRight, room))
        painter.restore()


class RowList(QListWidget):
    """Rows that open with one click or with Enter. ``fit`` makes the list as tall as its rows."""

    opened = Signal(object)

    def __init__(self, name: str, *, fit=False, parent=None):
        super().__init__(parent)
        self.setObjectName("ghRows")
        self.setAccessibleName(name)
        self.setItemDelegate(RowDelegate(self))
        self.setMouseTracking(True)
        self.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setUniformItemSizes(False)
        self.fit = fit
        if fit:
            self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.itemClicked.connect(self._open)
        self.itemActivated.connect(self._enter)

    def _open(self, item) -> None:
        if item.data(ROW) is not None:
            self.opened.emit(item.data(ROW))

    def _enter(self, item) -> None:
        # A style that activates with one click already sent the click.
        if not self.style().styleHint(QStyle.StyleHint.SH_ItemView_ActivateItemOnSingleClick, None, self):
            self._open(item)

    def keyPressEvent(self, event) -> None:  # noqa: N802 (Qt API)
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.currentItem() is not None:
            self._open(self.currentItem())
            return
        super().keyPressEvent(event)

    def wheelEvent(self, event) -> None:  # noqa: N802 (Qt API)
        if self.fit:
            event.ignore()  # the page scrolls, not a list that is already whole
        else:
            super().wheelEvent(event)

    def set_rows(self, rows) -> None:
        """``rows`` is a list of (value, view). A view with ``header`` is a caption."""
        self.setUpdatesEnabled(False)
        self.clear()
        for value, view in rows:
            self.add_row(value, view)
        self.setUpdatesEnabled(True)
        self.refit()

    def add_row(self, value, view) -> QListWidgetItem:
        item = QListWidgetItem()
        self.show_view(item, view)
        item.setData(ROW, value)
        if value is None:
            item.setFlags(Qt.ItemFlag.ItemIsEnabled if "header" not in view else Qt.ItemFlag.NoItemFlags)
        self.addItem(item)
        return item

    @staticmethod
    def show_view(item, view) -> None:
        item.setData(VIEW, view)
        words = [view.get("header") or view.get("title", ""), view.get("sub", ""), *(text for text, _ in view.get("pills", ()))]
        item.setData(Qt.ItemDataRole.AccessibleTextRole, ". ".join(word for word in words if word))
        item.setToolTip(html.escape(view["tip"]).replace("\n", "<br>") if view.get("tip") else "")

    def refit(self) -> None:
        if self.fit:
            total = sum(self.sizeHintForRow(row) for row in range(self.count()) if not self.isRowHidden(row))
            self.setFixedHeight(total + 4)


# --- the year, as a village -----------------------------------------------------------------------
class YearLights(QWidget):
    """One window per day. The beam of the lighthouse lights them once, when the year arrives."""

    brief = True
    TIME = 1.5
    GAP = 3
    LIGHTS = ("#1a2130", "#4d3f22", "#8a6a2c", "#cf9b3c", "#ffd985")

    def __init__(self, parent=None):
        super().__init__(parent)
        self.weeks: list = []
        self.clock = 0.0
        self.playing = False
        self.setMouseTracking(True)
        self.setAccessibleName("Contribuciones del último año")
        self.setMinimumWidth(200)
        self.cell = 11
        self._size_up()

    def _size_up(self) -> None:
        """Bigger windows in a wide page; in a narrow one, fewer weeks instead of tiny windows."""
        self.cell = max(11, min(19, self.width() // 53 - self.GAP))
        self.setFixedHeight(7 * (self.cell + self.GAP) + 20)

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt API)
        super().resizeEvent(event)
        self._size_up()

    def set_weeks(self, weeks: list, *, play=True) -> None:
        self.weeks = weeks
        total = sum(day["count"] for week in weeks for day in week)
        self.setAccessibleDescription(f"{total} contribuciones en {len(weeks)} semanas")
        self.clock = 0.0
        self.playing = play and motion().moves() and self.isVisible()
        if self.playing:
            motion().start(self, FAST)
        self.update()

    def advance(self, dt: float) -> None:
        self.clock += dt
        if self.clock >= self.TIME:
            self.finish()
        self.update()

    def finish(self) -> None:
        self.playing = False
        motion().stop(self)

    def _shown(self) -> list:
        """The most recent weeks that fit: a narrow window shows fewer months, never smaller ones."""
        return self.weeks[-max(1, (self.width() + self.GAP) // (self.cell + self.GAP)):]

    def _day_at(self, point):
        step = self.cell + self.GAP
        column, row = int(point.x() // step), int((point.y() - 20) // step)
        weeks = self._shown()
        if point.y() >= 20 and 0 <= column < len(weeks):
            for day in weeks[column]:
                if self._row(day) == row:
                    return day
        return None

    @staticmethod
    def _row(day) -> int:
        try:
            return (datetime.fromisoformat(day["date"]).weekday() + 1) % 7
        except ValueError:
            return 0

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 (Qt API)
        day = self._day_at(event.position())
        if day is None:
            QToolTip.hideText()
            return
        moment = datetime.fromisoformat(day["date"])
        many = "Sin contribuciones" if not day["count"] else f"{day['count']} contribuci" + ("ón" if day["count"] == 1 else "ones")
        QToolTip.showText(event.globalPosition().toPoint(), f"{many} el {moment.day} {MONTHS[moment.month - 1]}", self)

    def paintEvent(self, _event) -> None:  # noqa: N802 (Qt API)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        step = self.cell + self.GAP
        weeks = self._shown()
        width = len(weeks) * step
        edge = width * 1.12 * ease(min(1.0, self.clock / (self.TIME * 0.8))) if self.playing else math.inf
        font = QFont(self.font())
        font.setPixelSize(11)
        p.setFont(font)
        month = None
        last_label = -99
        for column, week in enumerate(weeks):
            x = column * step
            if week:
                current = week[0]["date"][5:7]
                if current != month and column - last_label > 2 and x < width - 26:
                    if month is not None or column == 0:
                        p.setPen(QColor(theme.TEXT_FAINT))
                        p.drawText(QPointF(x, 11), MONTHS[int(current) - 1])
                        last_label = column
                    month = current
            for day in week:
                y = 20 + self._row(day) * step
                level = day["level"]
                color = QColor(self.LIGHTS[level])
                if self.playing and level:
                    lit = max(0.0, min(1.0, (edge - x) / 46))
                    if lit <= 0:
                        color = QColor(self.LIGHTS[0])
                    elif lit < 1:
                        color = color.lighter(100 + round(70 * (1 - lit)))
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(color)
                p.drawRoundedRect(QRectF(x, y, self.cell, self.cell), 2.5, 2.5)
        if self.playing and edge < width * 1.1:
            fade = 1 - max(0.0, (self.clock / self.TIME - 0.7) / 0.3)
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Plus)
            for half, alpha in ((34, 16), (18, 24), (6, 42)):
                beam = QPainterPath()
                beam.moveTo(edge - half * 0.4, 16)
                beam.lineTo(edge + half * 0.4, 16)
                beam.lineTo(edge + half, self.height())
                beam.lineTo(edge - half, self.height())
                beam.closeSubpath()
                p.fillPath(beam, QColor(255, 207, 107, round(alpha * fade)))
        p.end()


class LanguageBar(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.parts: list = []
        self.setFixedHeight(8)

    def set_parts(self, parts: list) -> None:
        self.parts = parts
        words = ", ".join(f"{name} {share:.0%}" for name, _, share in parts)
        self.setToolTip(words)
        self.setAccessibleName("Lenguajes: " + words)
        self.setVisible(bool(parts))
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802 (Qt API)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        shape = QPainterPath()
        shape.addRoundedRect(QRectF(self.rect()), 4, 4)
        p.setClipPath(shape)
        p.fillRect(self.rect(), QColor(theme.SURFACE_3))
        x = 0.0
        for _, color, share in self.parts:
            width = share * self.width()
            p.fillRect(QRectF(x, 0, max(1.0, width - 1.5), self.height()), QColor(color))
            x += width
        p.end()


class Spinner(QWidget):
    """A small lamp that turns while gh answers. Without movement it is a plain ring."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.angle = 0.0
        self.setFixedSize(18, 18)
        self.setAccessibleName("Consultando GitHub")
        self.hide()

    def start(self) -> None:
        self.show()
        if motion().moves():
            motion().start(self, FAST)

    def stop(self) -> None:
        motion().stop(self)
        self.hide()

    def advance(self, dt: float) -> None:
        self.angle = (self.angle + dt * 300) % 360
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802 (Qt API)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        area = QRectF(2.5, 2.5, 13, 13)
        p.setPen(QPen(QColor(theme.SURFACE_3), 2.4))
        p.drawEllipse(area)
        p.setPen(QPen(QColor("#ffcf6b"), 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawArc(area, round(-self.angle * 16), 96 * 16)
        p.end()


# --- text written by other people --------------------------------------------------------------------
def safe_link(url: QUrl) -> bool:
    return url.scheme() in {"https", "http"} and bool(url.host()) and not url.userInfo()


class Prose(QTextBrowser):
    """Markdown from GitHub. It loads no picture and no file, and a link shows where it goes."""

    def __init__(self, name: str, parent=None):
        super().__init__(parent)
        self.setObjectName("ghProse")
        self.setAccessibleName(name)
        self.setOpenLinks(False)
        self.document().setDefaultStyleSheet(theme.DOCUMENT_CSS)
        self.anchorClicked.connect(self._follow)
        self.highlighted.connect(self._hint)

    def loadResource(self, _kind, _name):  # noqa: N802 (Qt API)
        return None

    def _follow(self, url: QUrl) -> None:
        if safe_link(url):
            QDesktopServices.openUrl(url)

    def _hint(self, url: QUrl) -> None:
        self.viewport().setToolTip(html.escape(url.toString()) if safe_link(url) else "")

    def set_markdown(self, text: str) -> None:
        self.setHtml(render_markdown(text))


def render_markdown(text: str) -> str:
    """Escape first: whatever looks like HTML in the source is shown, never interpreted."""
    import markdown
    text = re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL)
    # Pictures become their description, so that opening a README does not call other servers.
    text = re.sub(r"!\[([^\]]*)\]\([^)]*\)", lambda m: f"[{m.group(1) or 'imagen'}]", text)
    text = re.sub(r"<img\b[^>]*?\balt=[\"']([^\"']*)[\"'][^>]*>", lambda m: f"[{m.group(1)}]" if m.group(1) else "", text, flags=re.IGNORECASE)
    text = re.sub(r"</?(?:p|div|br|h[1-6]|a|picture|source|img|details|summary|sub|sup|center|b|strong|i|em|kbd|table|tr|td|th|tbody|thead|ul|ol|li|hr|code|pre|span)\b[^>]*>",
                  "", text, flags=re.IGNORECASE)
    text = text.replace("&", "&amp;").replace("<", "&lt;")
    body = markdown.markdown(text, extensions=["fenced_code", "tables", "sane_lists"], output_format="html5")
    # Fenced code escapes on its own; undo the second pass inside it.
    return body.replace("&amp;amp;", "&amp;").replace("&amp;lt;", "&lt;")


# --- diffs ---------------------------------------------------------------------------------------------
def split_diff(diff: str) -> list[tuple[str, str]]:
    """[(path, text)] of a unified diff, in its own order."""
    files = []
    for part in re.split(r"(?m)^(?=diff --git )", diff):
        if not part.startswith("diff --git "):
            continue
        new = re.search(r"(?m)^\+\+\+ (?:b/)?(.*?)\t?$", part)
        old = re.search(r"(?m)^--- (?:a/)?(.*?)\t?$", part)
        moved = re.search(r"(?m)^rename to (.*)$", part)
        path = new.group(1) if new and new.group(1) != "/dev/null" else (old.group(1) if old else "")
        if not path:
            path = moved.group(1) if moved else re.sub(r"^diff --git a/.* b/", "", part.split("\n", 1)[0])
        files.append((path.strip('"'), part))
    return files


class DiffColors(QSyntaxHighlighter):
    def __init__(self, document):
        super().__init__(document)
        self.formats_ = {}
        for key, fg in (("+", theme.DIFF_ADD_FG), ("-", theme.DIFF_DEL_FG), ("@", theme.DIFF_HDR_FG), (" ", theme.DIFF_CTX_FG)):
            style = QTextCharFormat()
            style.setForeground(QColor(fg))
            self.formats_[key] = style

    def highlightBlock(self, text: str) -> None:  # noqa: N802 (Qt API)
        if text.startswith(("+++", "---", "diff ", "index ", "new file", "deleted file", "similarity", "rename ", "old mode", "new mode")):
            self.setFormat(0, len(text), self.formats_["@"])
        else:
            self.setFormat(0, len(text), self.formats_.get(text[:1], self.formats_[" "]))


class DiffView(QPlainTextEdit):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("monoView")
        self.setReadOnly(True)
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.setAccessibleName("Cambios del archivo")
        self._colors = DiffColors(self.document())

    MAX = 400_000

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt API)
        """The colour of a changed line crosses the whole view, not only its letters."""
        painter = QPainter(self.viewport())
        block = self.firstVisibleBlock()
        while block.isValid():
            area = self.blockBoundingGeometry(block).translated(self.contentOffset())
            if area.top() > event.rect().bottom():
                break
            text = block.text()
            if text[:1] in {"+", "-"} and not text.startswith(("+++", "---")):
                painter.fillRect(QRectF(0, area.top(), self.viewport().width(), area.height()),
                                 QColor(theme.DIFF_ADD_BG if text[0] == "+" else theme.DIFF_DEL_BG))
            block = block.next()
        painter.end()
        super().paintEvent(event)

    def show_diff(self, text: str) -> None:
        cut = len(text) > self.MAX
        self.setPlainText(text[:self.MAX] + ("\n\n… Archivo recortado: es demasiado grande para mostrarlo entero." if cut else ""))


class Card(QFrame):
    """A titled block of the page."""

    def __init__(self, title: str = "", parent=None):
        super().__init__(parent)
        self.setObjectName("ghCard")
        self.box = QVBoxLayout(self)
        self.box.setContentsMargins(16, 14, 16, 14)
        self.box.setSpacing(10)
        self.head = QHBoxLayout()
        self.head.setSpacing(8)
        self.title = plain(title, "ghCardTitle", wrap=False)
        self.head.addWidget(self.title)
        self.tally = pill()
        self.head.addWidget(self.tally)
        self.head.addStretch(1)
        self.box.addLayout(self.head)
        self.title.setVisible(bool(title))


class Flow(QWidget):
    """Buttons and pills that wrap to the next line instead of being cut."""

    def __init__(self, spacing: int = 8, parent=None):
        super().__init__(parent)
        self.spacing = spacing
        self.members: list[QWidget] = []

    def add(self, *widgets: QWidget) -> None:
        for widget in widgets:
            widget.setParent(self)
            widget.installEventFilter(self)
            self.members.append(widget)
        self._place()

    def eventFilter(self, _watched, event) -> bool:  # noqa: N802 (Qt API)
        if event.type() in (QEvent.Type.ShowToParent, QEvent.Type.HideToParent):
            self._place()
        return False

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt API)
        super().resizeEvent(event)
        self._place()

    def event(self, event) -> bool:
        if event.type() == QEvent.Type.LayoutRequest:   # a member changed its text
            self._place()
        return super().event(event)

    def _rows(self, width: int):
        rows, row, used = [], [], 0
        for widget in self.members:
            if widget.isHidden():
                continue
            size = widget.sizeHint()
            if row and used + size.width() > width:
                rows.append(row)
                row, used = [], 0
            row.append((widget, size))
            used += size.width() + self.spacing
        if row:
            rows.append(row)
        return rows

    def _place(self) -> None:
        y = 0
        for row in self._rows(self.width()):
            tall = max(size.height() for _, size in row)
            x = 0
            for widget, size in row:
                wide = min(size.width(), max(40, self.width()))
                widget.setGeometry(x, y + (tall - size.height()) // 2, wide, size.height())
                x += wide + self.spacing
            y += tall + self.spacing
        height = max(0, y - self.spacing)
        if height != self.minimumHeight() or height != self.maximumHeight():
            self.setFixedHeight(height)

    def sizeHint(self) -> QSize:  # noqa: N802 (Qt API)
        return QSize(sum(widget.sizeHint().width() + self.spacing for widget in self.members if not widget.isHidden()), self.height())

    def minimumSizeHint(self) -> QSize:  # noqa: N802 (Qt API)
        return QSize(80, 0)
