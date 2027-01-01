import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtWidgets import QApplication
from ui.panels.chat import StreamingAssistantBubble

def test_reasoning_keeps_writing_past_32kb_with_rolling_window():
    app = QApplication.instance() or QApplication([])
    bubble = StreamingAssistantBubble()
    bubble.resize(1366, 768)
    bubble.append_reasoning('INICIO_VIEJO ' + ('relleno ficticio.\n\n' * 2500))
    bubble.append_reasoning('MARCADOR_RECIENTE sigue escribiendo.')
    text = bubble.reasoning_body.toPlainText()
    assert 'MARCADOR_RECIENTE' in text
    assert 'INICIO_VIEJO' not in text
    assert 'Inicio truncado' in text
    assert len(bubble._reasoning_buffer) <= 32_000 and len(text) < 50_000
    assert '---' in text
