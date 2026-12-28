"""Catalog caches: a late or bad reply does not replace good data."""
from __future__ import annotations


import pytest

import harness.model_fetch as mf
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
