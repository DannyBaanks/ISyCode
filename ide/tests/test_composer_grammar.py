import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from pathlib import Path
import pytest
from core.composer_commands import (
    CommandRegistry, append_receipt, bash2_wrapped, find_mentions,
    load_custom_commands, parse_prompt, receipts_path, render_custom,
    resolve_mention, scan_workspace_files, search_files, verify_chain)

def test_parse_slash_shell_unknown_and_absolute_path():
    known={"models","steer"}
    assert parse_prompt("/models glm", known).kind=="slash"
    assert parse_prompt("/nope x", known).kind=="unknown_slash"
    assert parse_prompt("/home/danny/x.py", known).kind=="prompt"
    shell=parse_prompt("!pytest -q", known)
    assert shell.kind=="shell" and shell.command=="pytest -q"
    assert parse_prompt("!= x", known).kind=="prompt"

def test_registry_alias_search_and_duplicate():
    reg=CommandRegistry(); reg.add("models","Modelos",lambda a:None,aliases=("model",),live=True)
    assert reg.get("/model").slash=="models"
    assert reg.search("mod")[0].slash=="models"
    with pytest.raises(ValueError): reg.add("model","dup",lambda a:None)

def test_mentions_resolve_safe_and_deny_escape_sensitive_symlink(tmp_path):
    (tmp_path/"src").mkdir(); (tmp_path/"src"/"a.py").write_text("x")
    (tmp_path/".env").write_text("secret")
    (tmp_path/"link.py").symlink_to(tmp_path/"src"/"a.py")
    assert find_mentions("mira @src/a.py y @src/a.py")==["src/a.py"]
    assert resolve_mention(tmp_path,"src/a.py").name=="a.py"
    for bad in ("../x",".env","link.py","src"):
        with pytest.raises(ValueError): resolve_mention(tmp_path,bad)
    files=scan_workspace_files(tmp_path)
    assert "src/a.py" in files and ".env" not in files and "link.py" not in files
    assert search_files(files,"a.py")==["src/a.py"]

def test_custom_commands_limits_no_shadow_and_render(tmp_path):
    folder=tmp_path/".isycode"/"commands"; folder.mkdir(parents=True)
    (folder/"ship.md").write_text("# Ship it\nHaz $ARGUMENTS")
    (folder/"models.md").write_text("shadow")
    (folder/"big.md").write_text("x"*40000)
    (folder/"link.md").symlink_to(folder/"ship.md")
    specs=load_custom_commands(tmp_path,reserved={"models"})
    assert [s.slash for s in specs]==["ship"]
    assert render_custom(specs[0],"esto")=="# Ship it\nHaz esto"

def test_bash2_wrap_and_receipt_chain_no_plaintext(tmp_path):
    wrapped=bash2_wrapped("echo hola")
    assert "bash2" in wrapped and "--stream" in wrapped and "BASH2_UNAVAILABLE" in wrapped
    append_receipt(tmp_path,action="shell",approval="approved",result="ok",exit_code=0,command="echo secreto",output=b"salida")
    raw=receipts_path(tmp_path).read_text()
    assert "secreto" not in raw and "salida" not in raw
    assert verify_chain(receipts_path(tmp_path))==(True,1,"")

def test_composer_autocomplete_popup_accepts_slash_and_mention():
    from PySide6.QtWidgets import QApplication
    from ui.panels.chat import PromptComposer
    app=QApplication.instance() or QApplication([])
    composer=PromptComposer(); composer.resize(500,60); composer.show(); app.setActiveWindow(composer); composer.setFocus(); app.processEvents()
    composer.set_suggestion_provider(lambda text,cursor: [
        {"label":"[=] /models","detail":"Modelos","insert":"/models ","start":0,"end":cursor}]
        if text.startswith("/") else [
        {"label":"[=] @src/a.py","detail":"adjuntar","insert":"@src/a.py ","start":5,"end":cursor}])
    composer.setPlainText("/mod"); composer.moveCursor(composer.textCursor().MoveOperation.End); app.processEvents()
    assert composer.suggestions_visible()
    assert composer._accept_suggestion(0)
    assert composer.toPlainText()=="/models "
    composer.setPlainText("mira @a"); composer.moveCursor(composer.textCursor().MoveOperation.End); app.processEvents()
    assert composer._accept_suggestion(0)
    assert composer.toPlainText()=="mira @src/a.py "
