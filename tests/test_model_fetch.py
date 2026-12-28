"""Tests for live per-provider model discovery + merging into the picker catalog."""

import harness.model_fetch as mf
import harness.providers as prov
from harness import model_visibility as mv



def test_anthropic_oauth_token_lists_with_bearer(monkeypatch):
    # A Claude Max OAuth token sent as x-api-key got HTTP 401, and Settings
    # showed the curated 4.x list in place of the account's models.
    seen = {}

    def _fake_get(url, headers):
        seen.update(headers)
        return {"data": [{"id": "claude-opus-5-5"}]}

    monkeypatch.setattr(mf, "_get", _fake_get)
    out = mf._fetch_provider_models(prov.get_provider("anthropic"), "sk-ant-oat01-test")
    assert [r["id"] for r in out] == ["claude-opus-5-5"]
    assert seen["Authorization"] == "Bearer sk-ant-oat01-test"
    assert "oauth-2025-04-20" in seen["anthropic-beta"]
    assert "x-api-key" not in seen



def test_vendor_ids_from_openrouter_use_cached_namespace(monkeypatch):
    mf._RECORD_MEM["openrouter"] = [
        {"id": "z-ai/glm-5.3", "source": "live"},
        {"id": "z-ai/glm-ocr", "source": "live"},
        {"id": "moonshotai/kimi-k3", "source": "live"},
    ]
    try:
        assert mf.vendor_ids_from_openrouter("zai") == ["glm-5.3", "glm-ocr"]
        assert mf.vendor_ids_from_openrouter("anthropic") == []
    finally:
        mf._RECORD_MEM.pop("openrouter", None)



def test_cursor_cli_provider_models_prefers_live_order(monkeypatch):
    p = prov.get_provider("cursor-cli")
    monkeypatch.setattr(p.__class__, "key", lambda self: "1")
    monkeypatch.setattr(
        mf, "fetch_models",
        lambda provider, key, **kw: ["composer-2.5", "cursor-grok-4.5-high", "gpt-5.5-high"],
    )
    merged = mv.provider_models(p)
    assert merged[:3] == ["composer-2.5", "cursor-grok-4.5-high", "gpt-5.5-high"]


def test_codex_oauth_models_parse(monkeypatch):
    monkeypatch.setattr(
        mf, "_get",
        lambda url, headers: {
            "models": [
                {"slug": "gpt-5.5", "priority": 1},
                {"slug": "gpt-5.3-codex", "priority": 2},
                {"slug": "hidden-x", "visibility": "hidden", "priority": 0},
            ]
        },
    )
    out = mf._fetch_codex_oauth_models("tok")
    assert out[0] == "gpt-5.5"
    assert "gpt-5.3-codex" in out
    assert "hidden-x" not in out
    assert "gpt-5.6-sol" in out  # forward-compat


def test_provider_models_falls_back_to_curated_on_fetch_failure(monkeypatch):
    p = prov.get_provider("openai")
    monkeypatch.setattr(p.__class__, "key", lambda self: "fake-key")
    monkeypatch.setattr(mf, "fetch_models", lambda provider, key, **kw: [])
    merged = mv.provider_models(p)
    # Falls back to exactly the curated pilot_models.
    assert merged == list(p.pilot_models)



def test_openrouter_records_preserve_metadata_and_cache_round_trip(tmp_path, monkeypatch):
    p = prov.get_provider("openrouter")
    payload = {
        "data": [{
            "id": "deepseek/deepseek-v4-flash-0731",
            "name": "DeepSeek V4 Flash",
            "description": "fast model",
            "canonical_slug": "deepseek/deepseek-v4-flash-0731",
            "context_length": 1_000_000,
            "pricing": {"prompt": "0.000001", "completion": "0.000002"},
            "architecture": {"modality": "text->text"},
            "modalities": ["text"],
            "supported_parameters": ["tools"],
        }],
    }
    cache = tmp_path / "provider_models_cache.json"
    monkeypatch.setattr(mf, "_cache_path", lambda: str(cache))
    monkeypatch.setattr(mf, "_get", lambda url, headers: payload)
    mf._RECORD_MEM.clear()
    mf._MEM.clear()
    records = mf.fetch_model_records(p, "key", force=True)
    assert records[0]["context_length"] == 1_000_000
    assert records[0]["pricing"] == {"prompt": 1.0, "completion": 2.0}
    mf._RECORD_MEM.clear()
    mf._MEM.clear()
    cached = mf.fetch_model_records(p, "key")
    assert cached[0]["canonical_slug"] == "deepseek/deepseek-v4-flash-0731"
    assert mf.model_metadata("openrouter", "deepseek/deepseek-v4-flash-0731") == cached[0]
    import pmharness.registry as reg
    monkeypatch.setattr(reg, "_live_windows", lambda: {})
    monkeypatch.setattr(reg, "_PRICE_MEM", {})
    assert reg.context_window("deepseek/deepseek-v4-flash-0731") == 1_000_000
    assert reg.price("deepseek/deepseek-v4-flash-0731") == (1.0, 2.0)



def test_openrouter_drops_variants_without_a_chat_endpoint(tmp_path, monkeypatch):
    """A ``:batch`` variant serves only /api/v1/batches; a chat send gives 404."""
    p = prov.get_provider("openrouter")
    chat = ["/api/v1/chat/completions", "/api/v1/completions", "/api/v1/messages", "/api/v1/responses"]
    payload = {"data": [
        {"id": "deepseek/deepseek-v4.1-flash", "endpoints": chat},
        {"id": "deepseek/deepseek-v4.1-flash:batch", "endpoints": ["/api/v1/batches"]},
        {"id": "z-ai/glm-5.3:free", "endpoints": chat},
        {"id": "openai/gpt-6.1-sol"},
    ]}
    cache = tmp_path / "provider_models_cache.json"
    monkeypatch.setattr(mf, "_cache_path", lambda: str(cache))
    monkeypatch.setattr(mf, "_get", lambda url, headers: payload)
    mf._RECORD_MEM.clear()
    mf._MEM.clear()
    ids = [r["id"] for r in mf.fetch_model_records(p, "key", force=True)]
    assert ids == ["deepseek/deepseek-v4.1-flash", "z-ai/glm-5.3:free", "openai/gpt-6.1-sol"]



def test_failed_fetch_without_cache_is_not_retried_on_every_read(monkeypatch, tmp_path):
    # /api/config lists picker models on every read. A bad key with no cached
    # catalog made each read pay the provider round trip again.
    p = prov.get_provider("openrouter")
    monkeypatch.setattr(mf, "_cache_path", lambda: str(tmp_path / "provider_models_cache.json"))
    for table in (mf._RECORD_MEM, mf._MEM, mf._MEM_AT, mf._FAILED_AT, mf._LAST_ERROR):
        table.clear()
    calls = []

    def _fail(url, headers):
        calls.append(url)
        raise RuntimeError("simulated 401 unauthorized")

    monkeypatch.setattr(mf, "_get", _fail)
    assert mf.fetch_model_records(p, "bad-key") == []
    assert mf.fetch_model_records(p, "bad-key") == []
    assert len(calls) == 1
    assert "simulated 401" in (mf.last_fetch_error("openrouter") or "")

    # A new key, a forced refresh, and an expired backoff each fetch again.
    assert mf.fetch_model_records(p, "new-key") == []
    assert len(calls) == 2
    assert mf.fetch_model_records(p, "new-key", force=True) == []
    assert len(calls) == 3
    monkeypatch.setattr(mf, "_FAILED_RETRY_SECONDS", 0)
    assert mf.fetch_model_records(p, "new-key") == []
    assert len(calls) == 4
