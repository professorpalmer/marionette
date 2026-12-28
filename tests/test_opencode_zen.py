"""OpenCode Zen: registration, key reuse, live catalog, Ox Alpha, routing."""

import pytest

import harness.model_fetch as mf
from harness import opencode_go as go
from harness import opencode_zen as zen
from harness import providers as prov
import json
from harness import keys as hkeys


@pytest.fixture(autouse=True)
def _keyed_opencode_zen(monkeypatch, tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setenv("HARNESS_STATE_DIR", str(state))
    (state / "keys.json").write_text("{}", encoding="utf-8")
    (state / "disconnected.json").write_text("[]", encoding="utf-8")
    monkeypatch.setenv(zen.API_KEY_ENV, "sk-zen-test")
    monkeypatch.delenv("OPENCODE_API_KEY", raising=False)
    monkeypatch.delenv(go.API_KEY_ENV, raising=False)
    monkeypatch.setenv("PMHARNESS_LIVE_MODELS", "0")
    monkeypatch.setattr(mf, "_cache_path", lambda: str(tmp_path / "models_cache.json"))
    mf._MEM.clear()
    mf._RECORD_MEM.clear()
    mf._MEM_AT.clear()
    mf._LAST_ERROR.clear()
    yield
    mf._MEM.clear()
    mf._RECORD_MEM.clear()
    mf._MEM_AT.clear()
    mf._LAST_ERROR.clear()



def test_zen_gpt_and_claude_follow_the_endpoint_table():
    assert zen.api_mode_for_model("gpt-5.5") == zen.OPENAI_RESPONSES
    assert zen.api_mode_for_model("claude-sonnet-4-6") == zen.ANTHROPIC_MESSAGES
    assert zen.api_mode_for_model("qwen3.7-plus") == zen.ANTHROPIC_MESSAGES
    assert zen.api_mode_for_model("unknown-new-model") == zen.CHAT_COMPLETIONS


def test_zen_required_and_optional_protocol_defaults(monkeypatch):
    monkeypatch.delenv("HARNESS_MAX_TOKENS", raising=False)
    anthropic = prov.build_pilot("opencode-zen:claude-sonnet-4-6")
    assert anthropic.max_tokens == 32000
    responses = prov.build_pilot("opencode-zen:gpt-5.5")
    assert responses.max_tokens is None
    body = responses._build_body([{"role": "user", "content": "continue"}])
    assert "max_output_tokens" not in body


def test_build_pilot_routes_ox_alpha_to_chat(monkeypatch):
    from pmharness.drivers.openai_compat import OpenAICompatDriver

    driver = prov.build_pilot("opencode-zen:x-preview-f-free")
    assert isinstance(driver, OpenAICompatDriver)
    assert driver.base_url == zen.BASE_URL
    assert driver.model == "x-preview-f-free"
    assert driver.api_key_env == zen.API_KEY_ENV



_OX_PROVIDERS = [
    pytest.param("opencode-go", go, "ox-alpha-free", go.API_KEY_ENV, "sk-go-test", id="go"),
    pytest.param("opencode-zen", zen, "x-preview-f-free", zen.API_KEY_ENV, "sk-zen-test", id="zen"),
]


def test_persist_does_not_copy_go_key_into_zen_identity(monkeypatch):
    monkeypatch.delenv(zen.API_KEY_ENV, raising=False)
    monkeypatch.delenv("OPENCODE_API_KEY", raising=False)
    monkeypatch.setenv(go.API_KEY_ENV, "sk-go-shared")
    open(hkeys.get_keys_file_path(), "w", encoding="utf-8").write("{}")
    imported = hkeys.persist_env_api_keys()
    assert "opencode-zen" not in imported
    with open(hkeys.get_keys_file_path(), encoding="utf-8") as f:
        stored = json.load(f)
    assert "opencode-zen" not in stored
    assert stored.get("opencode-go") == "sk-go-shared"
    assert prov.get_provider("opencode-zen").key() == "sk-go-shared"
