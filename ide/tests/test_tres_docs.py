import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.tres_docs import compose_system_prompt, est_tokens, MAX_AGENTS_CHARS

def test_tres_documentos(tmp_path):
    (tmp_path / "AGENTS.md").write_text("Regla del proyecto: verifica.")
    s = compose_system_prompt(tmp_path)
    assert "Documento 1" in s and "Regla del proyecto" in s
    assert "Documento 2" in s and "recall" in s and "handoffs" in s.lower()
    assert "Documento 3" in s and "isymcp(accion=\"buscar\"" in s and "isymcp(accion=\"usar\"" in s
    for raiz in ("buscar", "leer", "editar", "ejecutar", "git", "isymem", "isymcp", "sistemas", "navegador"):
        assert raiz in s
    assert "tool_guide" not in s and "inputSchema" not in s

def test_recorte_honesto(tmp_path):
    (tmp_path / "AGENTS.md").write_text("x" * (MAX_AGENTS_CHARS + 5000))
    s = compose_system_prompt(tmp_path)
    assert "recortado" in s and str(MAX_AGENTS_CHARS + 5000) in s

def test_sin_agents(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "nada"))
    s = compose_system_prompt(tmp_path / "proj")
    assert "sin AGENTS.md" in s and "Documento 3" in s


def test_naming_a_system_points_to_its_call():
    from core.tres_docs import named_systems
    roots = {"isymcp", "isymem"}
    assert 'isymcp(accion="buscar"' in named_systems("me ayudas a liberar espacio con ISyMCP porfa", roots)
    assert "isymem(" in named_systems("búscalo en isymem", roots) and "isymcp(" not in named_systems("búscalo en isymem", roots)
    assert named_systems("hola", roots) == "" and named_systems("con isymcp", set()) == ""
