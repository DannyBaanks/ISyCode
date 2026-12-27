"""Núcleo Zig: paridad diferencial contra Python/git, fallback honesto."""
import subprocess
from pathlib import Path

import pytest

from core import zigcore
from core.mincmd import compact_text, estimate_tokens as mincmd_estimate
from core.token_usage import estimate_tokens as usage_estimate

needs_isyctx = pytest.mark.skipif(zigcore.find_isyctx() is None, reason="isyctx sin compilar")
needs_zgrep = pytest.mark.skipif(zigcore.find_zgrep() is None, reason="zgrep ausente")

TEXTS = ["", "hola", "áéíóú" * 5000, "x" * 20000, "línea\n" * 3000, "🧞" * 4000]


@needs_isyctx
@pytest.mark.parametrize("text", TEXTS)
def test_isyctx_estimate_parity(text):
    assert zigcore.estimate_tokens_zig(text) == (len(text) + 3) // 4
    assert zigcore.estimate_tokens_zig(text, floor=True) == max(1, len(text) // 4)


@needs_isyctx
@pytest.mark.parametrize("text", TEXTS)
def test_isyctx_compact_parity(text):
    # compact_text ya delega a Zig; comparo contra la fórmula Python pura
    import hashlib
    limit = 6000
    if len(text) <= limit:
        expected = text
    else:
        head, tail = limit * 2 // 3, limit - limit * 2 // 3
        digest = hashlib.sha256(text.encode()).hexdigest()[:16]
        expected = (text[:head] + f"\n…[compactado: {len(text)-head-tail} caracteres omitidos de {len(text)}, sha256:{digest}; repite acotando path/pattern/rango para ver el resto]…\n" + text[-tail:])
    assert zigcore.compact_text_zig(text, limit) == expected
    assert compact_text(text, limit) == expected


def test_estimate_fallback_without_binary(monkeypatch):
    monkeypatch.setattr(zigcore, "find_isyctx", lambda: None)
    monkeypatch.setitem(zigcore._cache, "isyctx", None)
    assert usage_estimate("x" * 20000) == (20000 + 3) // 4
    assert mincmd_estimate("x" * 20000) == 5000


@needs_zgrep
def test_zgrep_search_parity(tmp_path):
    (tmp_path / "a.py").write_text("uno compact_history dos\ntres\ncompact_history otra vez\n")
    (tmp_path / "b.py").write_text("nada aquí\n")
    (tmp_path / ".env").write_text("compact_history secreto\n")
    found = zigcore.search_text("compact_history", tmp_path, ".")
    assert found["engine"] == "zigrep"
    assert [(m["path"], m["line"]) for m in found["matches"]] == [("a.py", 1), ("a.py", 3)]


def test_search_fallback_without_zgrep(monkeypatch, tmp_path):
    monkeypatch.setattr(zigcore, "find_zgrep", lambda: None)
    assert zigcore.search_text("x", tmp_path) is None


def test_systems_catalog_has_zig_core():
    from core.systems_registry import CATALOG
    keys = {spec.key for spec in CATALOG}
    assert {"zigrep", "zigit", "isyctx"} <= keys
