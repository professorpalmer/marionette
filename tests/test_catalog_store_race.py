"""Catalog caches: a late or bad reply does not replace good data."""
from __future__ import annotations

import io
import json

import pytest

import harness.model_fetch as mf
import harness.models_dev as md
import harness.providers as prov


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setenv("PMHARNESS_LIVE_MODELS", "1")
    monkeypatch.setattr(mf, "_cache_path", lambda: str(tmp_path / "models.json"))
    for name in ("_MEM", "_RECORD_MEM", "_MEM_AT", "_FAILED_AT", "_LAST_ERROR"):
        monkeypatch.setattr(mf, name, {})


@pytest.mark.parametrize("target", ["anthropic", None])
def test_invalidation_during_a_fetch_wins(cache, monkeypatch, target):
    def fetch(_provider, _key):
        mf.invalidate_models_cache(target)
        return ["old-account-model"]

    monkeypatch.setattr(mf, "_fetch_provider_models", fetch)
    provider = prov.get_provider("anthropic")
    assert [r["id"] for r in mf.fetch_model_records(provider, "k")] == ["old-account-model"]
    assert mf._RECORD_MEM == {}
    assert mf._read_cache() == {}


def test_a_fetch_keeps_the_entry_that_another_provider_stored(cache, monkeypatch):
    def fetch(provider, _key):
        if provider.name == "anthropic":
            mf.fetch_model_records(prov.get_provider("openai"), "k")
        return [provider.name + "-model"]

    monkeypatch.setattr(mf, "_fetch_provider_models", fetch)
    mf.fetch_model_records(prov.get_provider("anthropic"), "k")
    assert set(mf._read_cache()) == {"anthropic", "openai"}


def test_models_dev_error_object_keeps_the_registry(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path))
    good = {"openai": {"models": {"m": {"name": "M"}}}}
    monkeypatch.setattr(md, "_read_disk", lambda: {"fetched_at": 1, "registry": good})
    written = []
    monkeypatch.setattr(md, "_write_disk", written.append)
    body = json.dumps({"error": {"message": "try later"}}).encode()
    monkeypatch.setattr(md.urllib.request, "urlopen", lambda *a, **k: io.BytesIO(body))
    md.clear_cache_for_tests()
    try:
        assert md._registry(allow_network=True) == good
        assert written == []
    finally:
        md.clear_cache_for_tests()
