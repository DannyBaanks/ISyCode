import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from core.conversations import ConversationStore
from ui.shell import ADVANCED_TITLES, NAVIGATION, PRIMARY_TITLES
from ui.shortcuts_dialog import SHORTCUTS, ShortcutsDialog

def test_primary_navigation_promotes_subagents_model_systems():
    assert {"Subagentes", "Modelo", "Sistemas"} <= set(PRIMARY_TITLES)
    assert not {"Subagentes", "Modelo", "Sistemas"} & set(ADVANCED_TITLES)
    assert {"Subagentes", "Modelo", "Sistemas"} <= {row[0] for row in NAVIGATION}

def test_transcript_search_finds_message_text_and_escapes_like(tmp_path):
    store=ConversationStore(tmp_path); session=store.create(title="Otra cosa")
    turn=store.begin(session,"busca aguja_unica en el pajar","f","m","openai")
    store.append_response(session,turn,"respuesta")
    hits=store.search_transcripts("AGUJA_UNICA")
    assert hits and hits[0]["session"]==session and "aguja_unica" in hits[0]["snippet"]
    assert store.search_transcripts("aguja%unica") == []

def test_f1_dialog_lists_real_shortcuts_and_filters():
    from PySide6.QtWidgets import QApplication
    app=QApplication.instance() or QApplication([])
    assert ("General","F1","Mostrar esta ayuda de atajos") in SHORTCUTS
    dialog=ShortcutsDialog(); dialog.show(); app.processEvents()
    dialog.search.setText("transcripts")
    visible=[w for w,h in dialog._widgets if w.isVisible() and w.objectName()=="shortcutRow"]
    assert len(visible)==1
