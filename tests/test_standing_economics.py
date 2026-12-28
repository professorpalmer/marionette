"""Standing economics (HARNESS_STANDING_ECONOMICS) — estimated floor + TTL."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

# usage_meters ↔ cost is circular at import time; load server first.
import harness.server  # noqa: F401
from harness.api.usage_meters import (
    _standing_economics_fields,
    prompt_cache_ttl_ms_for_driver,
)

_SONNET = "anthropic/claude-sonnet-4"
_SMALL_FLOOR = [
    {"name": "System prompt", "tokens": 5_000},
    {"name": "Tool definitions", "tokens": 5_000},
]


def _use_sonnet_pilot(monkeypatch, categories, *, activity_age=None, cache_read=None):
    """Patch usage_meters to a Sonnet pilot with these context categories.

    activity_age is seconds since the last prompt cache activity. None leaves
    the activity attributes off the pilot.
    """
    import time

    import harness.api.usage_meters as um

    fields = {
        "config": SimpleNamespace(driver=_SONNET),
        "get_context_usage": lambda: {"categories": list(categories)},
    }
    if activity_age is not None:
        fields["_last_prompt_cache_activity_at"] = time.time() - activity_age
        fields["_last_turn_cache_read_tokens"] = cache_read
    pilot = SimpleNamespace(**fields)
    monkeypatch.setattr(um, "_pilot", lambda: pilot)
    monkeypatch.setattr(um, "_cfg", lambda: SimpleNamespace(driver=_SONNET))



def test_prompt_cache_ttl_unknown_provider_refuses():
    assert prompt_cache_ttl_ms_for_driver("groq/llama") is None
    assert prompt_cache_ttl_ms_for_driver("") is None



def test_standing_fields_estimated_floor_and_warm_ttl(monkeypatch):
    monkeypatch.setenv("HARNESS_STANDING_ECONOMICS", "1")
    monkeypatch.delenv("HARNESS_ANTHROPIC_CACHE_TTL", raising=False)
    _use_sonnet_pilot(
        monkeypatch,
        [
            {"name": "System prompt", "tokens": 10_000},
            {"name": "Tool definitions", "tokens": 20_000},
            {"name": "Rules", "tokens": 1_000},
            {"name": "Conversation", "tokens": 50_000},
        ],
        activity_age=600,  # 10 minutes ago
        cache_read=12_000,
    )

    payload = _standing_economics_fields(3.0)
    assert payload["standing_economics_basis"] == "estimated"
    assert payload["standing_floor_tokens"] == 31_000
    assert payload["standing_system_tokens"] == 10_000
    assert payload["standing_tool_tokens"] == 20_000
    # 31000/1e6 * 3.0
    assert payload["standing_floor_cost_usd"] == pytest.approx(0.093)
    # Cached floor at 0.1x — only while warm.
    assert payload["standing_floor_cost_cached_usd"] == pytest.approx(0.0093)
    assert payload["prompt_cache_ttl_ms"] == 3_600_000
    assert payload["prompt_cache_state"] == "warm"
    assert payload["prompt_cache_expires_in_ms"] > 0
