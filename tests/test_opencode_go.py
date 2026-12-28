"""OpenCode Go: catalog, flat-id normalization, per-model endpoint routing,
model-specific reasoning/ceiling policy, key persistence, and picker visibility.

Go is a reseller whose wire protocol changes per model, so the interesting
invariants are all about picking the right driver for a bare id -- not about
one provider-wide api_mode.
"""
import json

import pytest

import harness.model_fetch as mf
from harness import keys as hkeys
from harness import model_visibility as mv
from harness import opencode_go as go
from harness import providers as prov


@pytest.fixture(autouse=True)
def _keyed_opencode_go(monkeypatch, tmp_path):
    """A configured Go subscription with no live catalog and no disk cache."""
    monkeypatch.setenv(go.API_KEY_ENV, "sk-go-test")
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


# ── Catalog ────────────────────────────────────────────────────────────────


# ── Flat-namespace normalization ───────────────────────────────────────────


# ── Endpoint routing ───────────────────────────────────────────────────────

@pytest.mark.parametrize("model,mode", [
    ("glm-5.2", go.CHAT_COMPLETIONS),
    ("kimi-k3", go.CHAT_COMPLETIONS),
    ("deepseek-v4-flash", go.CHAT_COMPLETIONS),
    ("mimo-v2.5-pro", go.CHAT_COMPLETIONS),
    ("grok-4.6", go.OPENAI_RESPONSES),
    ("grok-4.5", go.OPENAI_RESPONSES),
    ("muse-spark-1.2-contributor", go.OPENAI_RESPONSES),
    ("subq-savant-1.4-free", go.OPENAI_RESPONSES),
    ("opencode-go/subq-savant-1.4-free", go.OPENAI_RESPONSES),
    ("hy3", go.CHAT_COMPLETIONS),
    ("ox-alpha-free", go.CHAT_COMPLETIONS),
    ("minimax-m3", go.ANTHROPIC_MESSAGES),
    ("minimax-m2.7", go.ANTHROPIC_MESSAGES),
    ("qwen3.7-max", go.ANTHROPIC_MESSAGES),
    ("qwen3.6-plus", go.ANTHROPIC_MESSAGES),
    ("gpt-5.6-luna", go.OPENAI_RESPONSES),
    ("opencode-go/gpt-5.6-luna", go.OPENAI_RESPONSES),
    ("", go.CHAT_COMPLETIONS),
])
def test_api_mode_for_model(model, mode):
    assert go.api_mode_for_model(model) == mode



def test_driver_base_url_leaves_custom_relays_alone():
    assert go.driver_base_url("https://relay.internal/go") == "https://relay.internal/go"


# ── Model-specific ceilings and reasoning dialects ─────────────────────────


def test_deepseek_factory_default_omits_marionette_output_cap(monkeypatch):
    monkeypatch.delenv("HARNESS_MAX_TOKENS", raising=False)
    monkeypatch.setenv(go.API_KEY_ENV, "go-test")
    driver = prov.build_pilot("opencode-go:deepseek-flash")
    assert driver.max_tokens == 0
    body = driver._build_chat_body([{"role": "user", "content": "continue"}])
    assert "max_tokens" not in body
    assert "max_completion_tokens" not in body



def test_glm_5_2_alias_spellings_are_recognized():
    for alias in ("glm-5-2", "glm-5p2", "opencode-go/glm-5.2"):
        assert go.reasoning_body_extras(alias, "high") == {"reasoning_effort": "high"}



@pytest.mark.parametrize("effort,expected", [
    ("none", "low"), ("low", "low"), ("high", "high"), ("max", "max"),
])
def test_glm_5_3_on_go_relay_omits_thinking(effort, expected):
    # Go 400s `unknown field "thinking"` (2026-09-26); reasoning_effort alone works.
    assert go.reasoning_body_extras("glm-5.3", effort, go_relay=True) == {"reasoning_effort": expected}


def test_go_driver_for_glm_5_3_sends_no_thinking():
    driver = go.build_driver(spec="opencode-go:glm-5.3-flash", model="glm-5.3-flash", max_tokens=None)
    assert "thinking" not in driver.extra_body
    assert driver.extra_body.get("reasoning_effort")



def test_models_without_a_reasoning_knob_send_nothing_extra():
    for model in ("mimo-v2.5-pro", "grok-4.6", "grok-4.5", "hy3", "minimax-m3"):
        assert go.reasoning_body_extras(model, "high") == {}


# ── Provider registration + driver selection ───────────────────────────────


def test_disconnect_hides_the_provider_even_with_the_key_exported():
    hkeys.mark_disconnected("opencode-go")
    try:
        assert prov.get_provider("opencode-go").key() is None
        assert "opencode-go" not in [p.name for p in prov.available_providers()]
    finally:
        hkeys.unmark_disconnected("opencode-go")



# ── Key configuration and persistence ──────────────────────────────────────

def test_set_api_key_persists_and_injects_the_env_var(monkeypatch):
    monkeypatch.delenv(go.API_KEY_ENV, raising=False)
    hkeys.set_api_key("opencode-go", "sk-go-stored")
    import os

    assert os.environ[go.API_KEY_ENV] == "sk-go-stored"
    with open(hkeys.get_keys_file_path(), encoding="utf-8") as f:
        assert json.load(f)["opencode-go"] == "sk-go-stored"
    assert hkeys.get_api_key_status("opencode-go")["has_key"] is True



def test_shell_exported_key_is_persisted_for_the_next_cold_start():
    assert "opencode-go" in hkeys.persist_env_api_keys()
    with open(hkeys.get_keys_file_path(), encoding="utf-8") as f:
        assert json.load(f)["opencode-go"] == "sk-go-test"



# ── Catalog fetch + curated fallback ───────────────────────────────────────

def test_live_models_are_normalized_to_bare_ids(monkeypatch):
    p = prov.get_provider("opencode-go")
    monkeypatch.setattr(mf, "_get", lambda url, headers: {
        "data": [{"id": "opencode-go/kimi-k3"}, {"id": "deepseek-v4-flash"}],
    })
    assert mf._fetch_provider_models(p, "sk-go-test") == ["kimi-k3", "deepseek-v4-flash"]
    assert mf.last_fetch_error("opencode-go") is None



def test_unreachable_models_endpoint_falls_back_to_the_curated_catalog(monkeypatch):
    p = prov.get_provider("opencode-go")

    def _offline(url, headers):
        raise RuntimeError("simulated connection refused")

    monkeypatch.setattr(mf, "_get", _offline)
    assert mf._fetch_provider_models(p, "sk-go-test") == []
    assert "simulated connection refused" in mf.last_fetch_error("opencode-go")

    monkeypatch.setattr(mf, "fetch_models", lambda provider, key, **kw: [])
    assert mv.provider_models(p) == list(go.CURATED_MODELS)



# ── Driver plumbing the routing depends on ─────────────────────────────────


# ── Picker visibility ──────────────────────────────────────────────────────


# ── OpenCode Go session routing header ─────────────────────────────────────

def test_openai_compat_go_sends_x_opencode_session_header():
    from pmharness.drivers.openai_compat import OpenAICompatDriver

    driver = prov.build_pilot("opencode-go:deepseek-v4-flash")
    assert isinstance(driver, OpenAICompatDriver)
    headers = {"Authorization": "Bearer test"}
    driver._finalize_http_headers(headers, session_id="sess-go-1")
    assert headers["User-Agent"] == go.USER_AGENT
    assert headers["x-opencode-session"] == "sess-go-1"
