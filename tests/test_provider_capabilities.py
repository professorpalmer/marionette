from __future__ import annotations

"""Full-stack vs pilot-only capability map."""



# ---------------------------------------------------------------------------
# Reasoning-effort support per model spec
# ---------------------------------------------------------------------------



def test_reasoning_support_opencode_go_known_families():
    from harness.provider_capabilities import model_supports_reasoning_effort

    # GLM-5.3 has a dialect
    assert model_supports_reasoning_effort("opencode-go", "glm-5.3") is True
    # GLM-5.2 has a dialect
    assert model_supports_reasoning_effort("opencode-go", "glm-5.2") is True
    # Kimi K2 has a dialect
    assert model_supports_reasoning_effort("opencode-go", "kimi-k2.7-code") is True
    # DeepSeek-thinking has a dialect
    assert model_supports_reasoning_effort("opencode-go", "deepseek-v4-flash") is True
    # Unrecognised → False (reasoning_body_extras returns {})
    assert model_supports_reasoning_effort("opencode-go", "mimo-v2.5") is False
    assert model_supports_reasoning_effort("opencode-go", "grok-4.5") is False

    # alias resolution for "opencode_go"
    assert model_supports_reasoning_effort("opencode_go", "glm-5.3") is True
