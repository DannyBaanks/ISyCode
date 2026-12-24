"""Rich token counter for the status bar: context ring, totals, live tok/s.

The IDE has no console width limit, so this shows off a little: a context
ring against the model's window, conversation total, live speed while a
turn runs, and a click-open breakdown per model. Honesty rules match the
TUI: reported = exact, ~ = local estimate, ≥ = some requests reported no
usage, cost only when the snapshot knows a price.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from core.token_usage import UsageBook, UsageBucket, compact_tokens, estimated_cost_usd

from . import theme


def _bucket_line(label: str, bucket: UsageBucket) -> str:
    mark = "≥" if bucket.unknown_requests else ""
    parts = [f"{label}: {mark}{bucket.total:,} tok",
             f"entrada {bucket.input_tokens:,}", f"salida {bucket.output_tokens:,}"]
    if bucket.reasoning_tokens:
        parts.append(f"razonamiento {bucket.reasoning_tokens:,}")
    cache = bucket.cache_read_tokens + bucket.cache_creation_tokens
    if cache:
        parts.append(f"caché {cache:,} (leída {bucket.cache_read_tokens:,}, "
                     f"creada {bucket.cache_creation_tokens:,})")
    parts.append(f"{bucket.requests} peticiones")
    if bucket.unknown_requests:
        parts.append(f"{bucket.unknown_requests} sin usage reportado")
    return " · ".join(parts)


class TokenMeter(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.book = UsageBook()
        self._context_used: int | None = None
        self._context_estimated = True
        self._context_limit: int | None = None
        self._live_rate: float | None = None
        self._live_estimated = True
        self.setObjectName("tokenMeter")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        row = QHBoxLayout(self)
        row.setContentsMargins(4, 0, 4, 0)
        row.setSpacing(6)
        self.label = QLabel("~0 tokens")
        theme.set_role(self.label, "muted")
        row.addSpacing(22)  # room for the ring painted on the left
        row.addWidget(self.label)
        self.refresh()

    def text(self) -> str:
        return self.label.text()

    # -- state -------------------------------------------------------------
    def set_context(self, used: int | None, limit: int | None, estimated: bool) -> None:
        self._context_used = used
        self._context_limit = limit
        self._context_estimated = estimated
        self.refresh()

    def set_live_rate(self, rate: float | None, estimated: bool = True) -> None:
        self._live_rate = rate
        self._live_estimated = estimated
        self.refresh()

    def percent(self) -> int | None:
        if self._context_used is None or not self._context_limit:
            return None
        return min(100, round(self._context_used * 100 / self._context_limit))

    def summary_text(self) -> str:
        conv = self.book.conversation
        parts = []
        percent = self.percent()
        if self._context_used is not None:
            mark = "~" if self._context_estimated else ""
            if self._context_limit:
                parts.append(f"ctx {mark}{compact_tokens(self._context_used)}/"
                             f"{compact_tokens(self._context_limit)} {percent}%")
            else:
                parts.append(f"ctx {mark}{compact_tokens(self._context_used)} · ventana ?")
        if conv.requests:
            mark = "≥" if conv.unknown_requests else ""
            parts.append(f"Σ {mark}{compact_tokens(conv.total)} tok")
            parts.append(f"↓{compact_tokens(conv.input_tokens)} ↑{compact_tokens(conv.output_tokens)}")
        if self._live_rate is not None:
            mark = "~" if self._live_estimated else ""
            parts.append(f"{mark}{self._live_rate:,.0f} tok/s")
        return " · ".join(parts) if parts else "~0 tokens"

    def breakdown_text(self) -> str:
        lines = [_bucket_line("Conversación", self.book.conversation),
                 _bucket_line("Turno actual", self.book.turn)]
        for (provider, model), bucket in sorted(self.book.by_model.items()):
            line = _bucket_line(f"{provider} · {model}", bucket)
            cost = estimated_cost_usd(provider, model, bucket)
            line += (f" · costo estimado ${cost:,.4f} (snapshot models.dev)"
                     if cost is not None else " · costo desconocido (sin precio en el snapshot)")
            lines.append(line)
        if self._context_used is not None:
            source = "estimado local (~, caracteres/4)" if self._context_estimated else "reportado por el proveedor"
            limit = f"{self._context_limit:,}" if self._context_limit else "desconocida"
            lines.append(f"Contexto: {self._context_used:,} / {limit} tokens ({source})")
        if self.book.conversation.unknown_requests:
            lines.append("⚠ Algunos turnos no reportaron usage: los totales son una cota inferior (≥), no el consumo exacto.")
        return "\n".join(lines)

    def refresh(self) -> None:
        self.label.setText(self.summary_text())
        self.setToolTip(self.breakdown_text() + "\nClic para el desglose completo.")
        self.update()

    # -- painting / interaction --------------------------------------------
    def paintEvent(self, event) -> None:  # noqa: N802 (Qt API)
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        size = min(18, self.height() - 4)
        rect_x, rect_y = 2, (self.height() - size) // 2
        painter.setPen(QPen(QColor(theme.BORDER), 2.4))
        painter.drawEllipse(rect_x, rect_y, size, size)
        percent = self.percent()
        if percent:
            color = theme.ERR if percent >= 90 else theme.ACCENT
            painter.setPen(QPen(QColor(color), 2.4))
            painter.drawArc(rect_x, rect_y, size, size, 90 * 16,
                            -int(360 * 16 * percent / 100))
        painter.end()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 (Qt API)
        super().mouseReleaseEvent(event)
        if event.button() == Qt.MouseButton.LeftButton:
            dialog = QDialog(self.window())
            dialog.setWindowTitle("Tokens de la conversación")
            layout = QVBoxLayout(dialog)
            body = QLabel(self.breakdown_text())
            body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            layout.addWidget(body)
            dialog.exec()
