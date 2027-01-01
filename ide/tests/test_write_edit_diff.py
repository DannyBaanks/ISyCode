import pytest
from ui.tool_presentation import classify_tool, compact_tool_summary, present_tool

def test_write_edit_diff_separados():
    assert classify_tool('write', {'path':'nuevo.py','content':'x=1\n'}) == ('WRITE','[|=+]')
    assert classify_tool('edit', {'path':'a.py','old':'x=1\n','new':'x=1\ny=2\n'}) == ('EDIT','[|=>]')
    assert classify_tool('edit', {'path':'a.py','old':'a\nc\n','new':'a\nb\nc\n'}) == ('EDIT','[|=>]')
    assert classify_tool('edit', {'path':'a.py','old':'"probe_one",','new':'"probe_one", "verify_probe",'}) == ('EDIT','[|=>]')
    assert classify_tool('edit', {'path':'a.py','old':'x=1','new':'x=2'}) == ('DIFF','[|=~]')
    assert classify_tool('edit', {'path':'a.py','old':'x=1\ny=2\n','new':'x=1\n'}) == ('DIFF','[|=~]')  # borrado puro
    cards=[('write',{'path':'n.py','content':'x'}),('edit',{'path':'a.py','old':'x','new':'x\ny'}),('edit',{'path':'a.py','old':'x','new':'z'})]
    assert compact_tool_summary(cards) == '1 [|=+] WRITE \u00b7 1 [|=>] EDIT \u00b7 1 [|=~] DIFF'
    assert present_tool('write',{'path':'n.py','content':'x'})['title'].startswith('[|=+] WRITE')
    assert present_tool('edit',{'path':'a.py','old':'x','new':'x\ny'})['title'].startswith('[|=>] EDIT')
    assert present_tool('edit',{'path':'a.py','old':'x','new':'z'})['title'].startswith('[|=~] DIFF')

def test_filtros_y_aprobacion(qapp=None):
    QApplication=pytest.importorskip('PySide6.QtWidgets').QApplication
    app=QApplication.instance() or QApplication([])
    from ui.panels.chat import ApprovalCard, StreamingAssistantBubble
    bubble=StreamingAssistantBubble(); bubble.resize(1366,768); bubble.show()
    bubble.add_tool_card('write',{'path':'nuevo.py','content':'x=1\n'})
    bubble.add_tool_card('edit',{'path':'a.py','old':'x=1\n','new':'x=1\ny=2\n'})
    bubble.add_tool_card('edit',{'path':'a.py','old':'x=1','new':'x=2'})
    for kind,label in [('WRITE','1 [|=+] WRITE'),('EDIT','1 [|=>] EDIT'),('DIFF','1 [|=~] DIFF')]:
        assert bubble.tool_filter_buttons[kind].text() == label
        bubble.tool_filter_buttons[kind].click()
        assert [c.kind for c in bubble._tool_cards if c.isVisible()] == [kind]
        bubble.tool_filter_buttons[kind].click()
    diff='--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-x=1\n+x=2'
    card=ApprovalCard('1','edit',{'path':'a.py','before_sha256':'abc'},diff)
    assert card._title_label.text().startswith('[|=~] DIFF')
    card2=ApprovalCard('2','write',{'path':'nuevo.py','before_sha256':None},'--- a/nuevo.py\n+++ b/nuevo.py\n@@ -0,0 +1 @@\n+x=1')
    assert card2._title_label.text().startswith('[|=+] WRITE')
    card3=ApprovalCard('3','edit',{'path':'a.py','before_sha256':'abc'},'--- a/a.py\n+++ b/a.py\n@@ -1 +1,2 @@\n x=1\n+y=2')
    assert card3._title_label.text().startswith('[|=>] EDIT')


@pytest.mark.parametrize("before,after,expected", [
    (None, "x", "WRITE"), ("a = 1", "b = 2", "DIFF"),
    ("a\nc", "a\nb\nc", "EDIT"), ("a\nb", "b", "DIFF"),
])
def test_write_se_clasifica_con_recibo_real(tmp_path, before, after, expected):
    from PySide6.QtWidgets import QApplication
    from core.proposals import ProposalService
    from ui.panels.chat import StreamingAssistantBubble
    app = QApplication.instance() or QApplication([])
    if before is not None:
        (tmp_path / "demo.py").write_text(before)
    args = {"path": "demo.py", "content": after}
    service = ProposalService(tmp_path)
    proposal = service.prepare("write", args)
    receipt = service.apply(proposal)
    evidence = {"proposal": {**receipt, "before": proposal.before}}
    bubble = StreamingAssistantBubble()
    card = bubble.add_tool_card("write", args)
    bubble.add_tool_card("read", {"path": "demo.py"})
    card.set_result(True, evidence=evidence)
    assert card.kind == expected
    assert expected in card.header_label.text()
    assert expected in bubble.tools_toggle.toolTip()
    assert expected in bubble.tool_filter_buttons[expected].text()
