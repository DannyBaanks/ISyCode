"""Diff lado a lado de la tarjeta Editar archivo: anterior rojo, nuevo verde, lineas."""
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from ui import theme
from ui.tool_details import details_html, side_by_side_html, side_by_side_rows


def test_rows_align_added_removed_and_modified_lines():
    old = "uno\ndos\ntres\ncuatro"
    new = "uno\nDOS\ntres\ncinco\nseis"
    rows = side_by_side_rows(old, new, line_start=40)
    assert rows[0] == (40, "uno", 40, "uno", False)
    # dos -> DOS modificado, alineado en la misma fila
    assert (41, "dos", 41, "DOS", True) in rows
    assert (42, "tres", 42, "tres", False) in rows
    # cuatro -> cinco apareado como reemplazo; seis entra con hueco a la izquierda
    assert (43, "cuatro", 43, "cinco", True) in rows
    assert any(r[1] is None and r[3] == "seis" for r in rows)
    # numeros por lado: sin repetir ni saltar
    assert [r[0] for r in rows if r[0] is not None] == [40, 41, 42, 43]
    assert [r[2] for r in rows if r[2] is not None] == [40, 41, 42, 43, 44]


def test_pure_insert_and_delete_leave_gaps():
    rows = side_by_side_rows("a\nb", "a\nx\nb", line_start=7)
    assert rows == [(7, "a", 7, "a", False), (None, None, 8, "x", True), (8, "b", 9, "b", False)]
    rows = side_by_side_rows("a\nx\nb", "a\nb", line_start=7)
    assert rows == [(7, "a", 7, "a", False), (8, "x", None, None, True), (9, "b", 8, "b", False)]


def test_html_is_red_left_green_right_with_line_numbers():
    html = side_by_side_html("viejo()", "nuevo()", line_start=123)
    assert "Anterior" in html and "Nuevo" in html
    assert theme.DIFF_DEL_BG in html and theme.DIFF_ADD_BG in html
    assert ">123<" in html
    assert "líneas del archivo" in html
    # la linea inquebrable se parte dentro de su mitad, no impone ancho
    assert "word-break:break-all" in html and 'width="100%"' in html


def test_details_edit_shows_diff_and_keeps_evidence_metadata():
    evidence = {"actor": "AGENT", "approval": "once", "events": "recorded",
                "verification": {"status": "NOT_DEMONSTRATED"},
                "proposal": {"proposal_id": "a" * 32, "path": "x.py", "line_start": 55,
                             "before_sha256": "b" * 64, "after_sha256": "c" * 64}}
    html = details_html("edit", {"path": "x.py", "old": "a = 1", "new": "a = 2"},
                        done=True, success=True, stdout="Cambio aplicado: x.py", evidence=evidence)
    assert "Anterior" in html and "Nuevo" in html and ">55<" in html
    assert "líneas del archivo" in html
    # metadatos de siempre, no tapados por el diff
    for text in ("Tu permiso", "Aprobado una vez", "Verificación", "Registro",
                 "proposal · proposal_id", "proposal · before_sha256", "proposal · after_sha256"):
        assert text in html, text
    # old/new ya no van como filas planas mezcladas
    assert ">old<" not in html and ">new<" not in html


def test_details_without_receipt_numbers_the_fragment_and_says_so():
    html = details_html("edit", {"path": "x.py", "old": "a", "new": "b"}, done=True, evidence={})
    assert "líneas del fragmento" in html and ">1<" in html


def test_proposal_records_real_line_start(tmp_path):
    from core.proposals import ProposalService
    (tmp_path / "x.py").write_text("l1\nl2\nl3\nOBJETIVO\nl5\n", encoding="utf-8")
    service = ProposalService(tmp_path)
    proposal = service.prepare("edit", {"path": "x.py", "old": "OBJETIVO", "new": "NUEVO\nOTRO"})
    assert proposal.line_start == 4
    receipt = service.apply(proposal)
    assert receipt["line_start"] == 4
    assert service.inspect(proposal.id)["line_start"] == 4


def test_card_does_not_overflow_narrow_column():
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from ui.panels.chat import ToolCard
    long_line = "x" * 400
    card = ToolCard("edit", {"path": "x.py", "old": long_line, "new": long_line + "y"})
    card.set_result(True, stdout="Cambio aplicado: x.py", evidence={
        "proposal": {"proposal_id": "a" * 32, "path": "x.py", "line_start": 9}})
    card.resize(420, 600)
    card._toggle_expand()
    card.show()
    app.processEvents()
    # la tarjeta y su detalle caben en la columna angosta; la linea larga se parte
    assert card.width() <= 420
    assert card.detail_area.width() <= 420
    assert card.detail_area.horizontalScrollBar().maximum() == 0
    assert "Anterior" in card.detail_area.toHtml()
    card.close()


def test_syntax_colours_for_mjs_and_py():
    from ui.tool_details import highlighted_lines
    js = highlighted_lines("const x = 'hola'; // nota", "ask-web.mjs")
    assert js and "#569cd6" in js[0] and "#ce9178" in js[0]  # const, string
    py = highlighted_lines("def f():\n    return 42", "x.py")
    assert py and "#c586c0" in py[0] and "#dcdcaa" in py[0] and "#b5cea8" in py[1]  # def, funcion, numero


def test_unknown_extension_stays_plain():
    from ui.tool_details import highlighted_lines
    assert highlighted_lines("const x = 1", "datos.zzzqq") is None
    html = details_html("read", {"path": "datos.zzzqq"}, done=True, stdout="const x = 1")
    assert "const x = 1" in html and "#569cd6" not in html


def test_read_card_shows_syntax_and_real_offset():
    html = details_html("read", {"path": "ask-web.mjs", "offset": 30}, done=True,
                        stdout="const a = 1;\nconst b = 2;")
    assert "#569cd6" in html and ">30<" in html and ">31<" in html


def test_diff_keeps_red_green_with_syntax_on_top():
    html = details_html("edit", {"path": "ask-web.mjs", "old": "const a = 1;", "new": "const a = 2;"},
                        done=True, evidence={"proposal": {"line_start": 5}})
    assert theme.DIFF_DEL_BG in html and theme.DIFF_ADD_BG in html
    assert "#569cd6" in html  # const coloreado sobre el fondo
    assert ">5<" in html


def test_write_overwrite_shows_what_it_replaced():
    # Sobrescribir el archivo completo: "old" no viaja en los argumentos,
    # el texto anterior llega en el recibo de la propuesta (copia de UI).
    evidence = {"proposal": {"proposal_id": "a" * 32, "path": "x.py", "line_start": 1,
                             "before": "viejo = 1\n", "before_sha256": "b" * 64}}
    html = details_html("write", {"path": "x.py", "content": "nuevo = 2\n"},
                        done=True, success=True, stdout="Cambio aplicado: x.py", evidence=evidence)
    assert "Anterior" in html and "viejo" in html and "nuevo" in html
    # el texto anterior va en el diff, no volcado como fila de metadatos
    assert "proposal · before</td>" not in html
