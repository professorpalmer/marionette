"""Tests for live model pricing resolution (cost estimator shows real $5/$25 for
Opus 4.8 etc., not a 0.5/2.0 placeholder) -- offline via a mocked price map."""

import pmharness.registry as reg



def test_resolve_price_unknown_explicit_openrouter_slug_has_no_defaults(monkeypatch):
    monkeypatch.setattr(reg, "_PRICE_MEM", {})
    monkeypatch.setattr(reg, "_live_windows", lambda: {})
    slug = "deepseek/deepseek-v4-unknown"
    assert reg.resolve_price(slug) == (None, None)
    assert reg.resolve_price(f"openrouter:{slug}") == (None, None)
    pin, pout, src = reg.resolve_price_with_source(slug)
    assert (pin, pout) == (None, None)
    assert src == "unknown"



def test_resolve_price_live_for_picker_spec(monkeypatch):
    monkeypatch.setattr(reg, "_PRICE_MEM", {"openai/gpt-5.5": (5.0, 30.0)})
    monkeypatch.setattr(reg, "_live_windows", lambda: {})
    pin, pout = reg.resolve_price("openrouter:openai/gpt-5.5")
    assert (pin, pout) == (5.0, 30.0)



def test_price_cache_roundtrip_restores_prices(monkeypatch):
    # Prices persisted in the disk cache must restore into _PRICE_MEM.
    monkeypatch.setattr(reg, "_PRICE_MEM", {})
    disk = {"prices": {"anthropic/claude-opus-4.8": [5.0, 25.0]}}
    reg._restore_prices_from_disk(disk)
    assert reg._PRICE_MEM.get("anthropic/claude-opus-4.8") == (5.0, 25.0)
