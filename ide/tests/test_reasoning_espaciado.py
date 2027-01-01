import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtWidgets import QApplication
from ui.panels.chat import StreamingAssistantBubble

def test_reasoning_paragraphs_have_visible_separator_across_chunks():
    app = QApplication.instance() or QApplication([])
    bubble = StreamingAssistantBubble()
    bubble.resize(1366, 768)
    bubble.append_reasoning('Primer bloque ficticio.\n')
    bubble.append_reasoning('\nSegundo bloque ficticio.\n\n\n')
    bubble.append_reasoning('Tercer bloque ficticio.')
    text = bubble.reasoning_body.toPlainText()
    assert text == 'Primer bloque ficticio.\n\n---\n\nSegundo bloque ficticio.\n\n---\n\nTercer bloque ficticio.'
    # Cada párrafo respira: margen inferior de bloque, no solo el separador.
    doc = bubble.reasoning_body.document()
    margins = []
    block = doc.begin()
    while block.isValid():
        if block.text().strip() and block.text().strip() != '---':
            margins.append(block.blockFormat().bottomMargin())
        block = block.next()
    assert margins and all(m >= 8 for m in margins)
