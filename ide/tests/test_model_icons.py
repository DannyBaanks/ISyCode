from ui.icons import model_brand


def test_model_brand_by_maker():
    assert model_brand("claude-sonnet-4-5") == "claude"
    assert model_brand("gpt-5.2") == "openai"
    assert model_brand("openai/gpt-5.2") == "openai"
    assert model_brand("google/gemini-2.5-flash") == "gemini"
    assert model_brand("deepseek-v4-flash") == "deepseek"
    assert model_brand("spur-glm-5-3") == "zai"      # a router's own name keeps the maker
    assert model_brand("meta-llama/llama-4-scout") == "meta"   # not Ollama, which only runs it
    assert model_brand("z-ai/glm-5.2") == "zai"
    assert model_brand("qwen4-35b-a3b") == "qwen"
    assert model_brand("moonshotai/kimi-k2.5") == "kimi"
    assert model_brand("spur-ds-flash") == "deepseek"
    assert model_brand("o3-mini") == "openai"
    assert model_brand("hari-rlm") == ""
    assert model_brand("") == ""
    assert model_brand(None) == ""


def test_every_brand_named_in_the_data_has_its_mark_and_its_provenance():
    import hashlib
    import json
    from ui.icons import _MARKS, PROVIDER_ALIASES, PROVIDER_ASSETS, PROVIDER_HOSTS
    assert set(PROVIDER_ALIASES.values()) | set(PROVIDER_HOSTS.values()) <= set(PROVIDER_ASSETS)
    listed = {row["file"]: row for row in json.loads((_MARKS / "provenance.json").read_text())["assets"]}
    assert set(listed) - {"LICENSE"} == {path.name for path in _MARKS.glob("*.svg")}
    for path in _MARKS.glob("*.svg"):
        assert hashlib.sha256(path.read_bytes()).hexdigest() == listed[path.name]["sha256"], path.name


def test_a_maker_without_a_mark_gets_its_own_tile(qapp):
    from ui.icons import model_icon
    first, second = model_icon("hari-rlm").pixmap(16).toImage(), model_icon("spur-auto").pixmap(16).toImage()
    assert not first.isNull() and first != second
