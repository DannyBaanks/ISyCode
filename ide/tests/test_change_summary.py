from PySide6.QtWidgets import QPushButton
from ui.app import AppController
from ui.main_window import MainWindow
from ui.panels.chat import ChangeSummary


def test_history_groups_decisions_and_opens_the_right_diff(qtbot, tmp_path):
    win = MainWindow(AppController(tmp_path))
    qtbot.addWidget(win)
    win.show()
    store = win.controller.proposals
    proposal = store.prepare("write", {"path": "uno.py", "content": "a = 1"})
    store.reject(proposal)
    win._replay_turn_events([
        {"type": "proposal_prepared", "proposal_id": proposal.id, "paths": ["uno.py"]},
        {"type": "proposal_decided", "proposal_id": proposal.id, "status": "rejected"},
        {"type": "proposal_decided", "proposal_id": "no-existe", "status": "applied"},
    ])
    card, = win.chat.findChildren(ChangeSummary)
    assert card.rows.isHidden() and "2 cambios" in card.toggle.text()
    card.toggle.click()
    buttons = card.rows.findChildren(QPushButton)
    assert len(buttons) == 2
    buttons[0].click()
    assert "a = 1" in win.changes_panel.details.toPlainText()
    buttons[1].click()
    assert "no está disponible" in win.changes_panel.details.toPlainText()
    assert win.changes_panel.tree.currentItem() is None
    win.close()
