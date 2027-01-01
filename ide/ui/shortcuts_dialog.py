"""F1: atajos reales de la ventana, buscables y sin prometer teclas muertas."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QLabel, QLineEdit,
                               QPushButton, QScrollArea, QVBoxLayout, QWidget)
from . import theme
from .icons import icon

SHORTCUTS = (
    ("General", "F1", "Mostrar esta ayuda de atajos"),
    ("General", "Ctrl+K", "Paleta de comandos y archivos"),
    ("General", "Ctrl+P", "Abrir archivo rápido"),
    ("General", "Ctrl+Shift+F", "Buscar en transcripts de conversaciones"),
    ("General", "Ctrl+N", "Nueva conversación"),
    ("General", "Ctrl+O", "Abrir carpeta"),
    ("Vista", "Ctrl+1", "Vista Conversación"),
    ("Vista", "Ctrl+2", "Vista Código + chat"),
    ("Vista", "Ctrl+B", "Mostrar u ocultar archivos"),
    ("Vista", "Ctrl+`", "Mostrar u ocultar cajón inferior"),
    ("Vista", "Ctrl+Shift+B", "Abrir o cerrar el panel derecho"),
    ("Vista", "Ctrl+3 / 4 / 5", "Navegador, iPhone o Terminal a la derecha"),
    ("Composer", "/", "Comandos slash con autocompletado"),
    ("Composer", "@", "Adjuntar archivo del workspace"),
    ("Composer", "!", "Shell bash2 con aprobación y recibo"),
    ("Composer", "/checkpoints · /undo · /redo", "Timeline de checkpoints por turno (undo/redo con aprobación, nunca a ciegas)"),
    ("Composer", "Tab", "Completar sugerencia del composer"),
    ("Agente", "Ctrl+M / Shift+Tab", "Alternar Plan / Coder"),
    ("Agente", "Alt+. / Alt+,", "Subir o bajar esfuerzo"),
    ("Proveedores", "Ctrl+Shift+P", "Abrir Proveedores y modelos"),
)

class ShortcutsDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Atajos de ISyCode IDE")
        self.setAccessibleName("Atajos de teclado")
        self.resize(620, 560)
        layout = QVBoxLayout(self); layout.setContentsMargins(20,18,20,18); layout.setSpacing(12)
        title = QLabel("Atajos"); title.setObjectName("shortcutsTitle")
        title.setStyleSheet(f"font-size:22px;font-weight:700;color:{theme.TEXT};")
        layout.addWidget(title)
        hint = QLabel("F1 abre esta lista desde cualquier panel. Busca por tecla o acción.")
        hint.setWordWrap(True); hint.setStyleSheet(f"color:{theme.TEXT_DIM};")
        layout.addWidget(hint)
        self.search = QLineEdit(); self.search.setPlaceholderText("Buscar atajo…")
        self.search.setAccessibleName("Buscar atajo")
        self.search.addAction(icon("search"), QLineEdit.ActionPosition.LeadingPosition)
        self.search.setClearButtonEnabled(True); self.search.textChanged.connect(self._filter)
        layout.addWidget(self.search)
        scroll = QScrollArea(); scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = QWidget(); self.rows = QVBoxLayout(body); self.rows.setSpacing(6)
        self._widgets=[]
        last=None
        for group,key,action in SHORTCUTS:
            if group != last:
                label=QLabel(group.upper()); label.setStyleSheet(f"color:{theme.ACCENT};font-weight:700;margin-top:8px;")
                self.rows.addWidget(label); self._widgets.append((label,group.casefold()))
                last=group
            row=QWidget(); row.setObjectName("shortcutRow")
            row.setStyleSheet(f"QWidget#shortcutRow{{background:{theme.SURFACE_2};border:1px solid {theme.BORDER};border-radius:10px;}}")
            line=QHBoxLayout(row); line.setContentsMargins(12,8,12,8)
            keys=QLabel(key); keys.setMinimumWidth(150)
            keys.setStyleSheet(f"font-family:monospace;font-weight:700;color:{theme.TEXT};")
            text=QLabel(action); text.setWordWrap(True); text.setStyleSheet(f"color:{theme.TEXT_DIM};")
            line.addWidget(keys); line.addWidget(text,1)
            self.rows.addWidget(row); self._widgets.append((row,f"{group} {key} {action}".casefold()))
        self.empty=QLabel("Sin atajos que coincidan."); self.empty.hide(); self.rows.addWidget(self.empty)
        self.rows.addStretch(1); scroll.setWidget(body); layout.addWidget(scroll,1)
        close=QPushButton("Cerrar · Esc"); close.clicked.connect(self.accept); layout.addWidget(close)
        self.search.setFocus()
    def _filter(self,text):
        query=text.strip().casefold(); visible=0
        for widget,haystack in self._widgets:
            show=not query or query in haystack
            widget.setVisible(show); visible += bool(show and widget.objectName()=="shortcutRow")
        self.empty.setVisible(visible==0)
