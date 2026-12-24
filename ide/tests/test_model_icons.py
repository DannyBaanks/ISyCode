from ui.icons import model_brand


def test_model_brand_by_maker():
    assert model_brand("claude-sonnet-4-5") == "claude"
    assert model_brand("gpt-5.2") == "openai"
    assert model_brand("openai/gpt-5.2") == "openai"
    assert model_brand("google/gemini-2.5-flash") == "gemini"
    assert model_brand("deepseek-v4-flash") == "deepseek"
    assert model_brand("spur-glm-5-3") == ""
    assert model_brand("") == ""
    assert model_brand(None) == ""
