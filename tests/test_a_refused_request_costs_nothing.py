"""A request that no provider took adds no tokens and no cost to the session."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from harness.send_loop_phases import meter_pilot_step
from harness.stream_performance import STREAM_PERFORMANCE_KEY
from pmharness.drivers.base import DriverResponse

ZERO = ("_tokens_used", "_tokens_out", "_turn_output_tokens", "_tokens_in", "_tokens_cached", "_tokens_cache_write",
        "_tokens_cache_write_5m", "_tokens_cache_write_1h", "_provider_cost_usd", "_provider_billed_tokens_in",
        "_provider_billed_tokens_out", "_provider_billed_tokens_cached", "_provider_billed_tokens_cache_write",
        "_provider_billed_tokens_cache_write_5m", "_provider_billed_tokens_cache_write_1h")


@pytest.mark.parametrize("fields, counted", [
    ({"error": "no key"}, False),
    ({"error": "sign in", "meta": {STREAM_PERFORMANCE_KEY: {"content_delta_count": 0}}}, False),
    ({"error": "cut", "text": "Half of a rep"}, True),
    ({"error": "cut", "tokens_in": 40}, True),
    ({"error": "cut", "meta": {"provider_cost_usd": 0.01}}, True),
    ({"error": "cut", "meta": {STREAM_PERFORMANCE_KEY: {"content_delta_count": 3}}}, True),
    ({"text": "Done."}, True),
    ({}, True),
], ids=["no key", "no part came", "half a reply", "tokens", "cost", "only thoughts", "a reply", "an empty reply"])
def test_only_a_request_that_a_provider_took_counts(fields, counted):
    rows: list = []
    session = SimpleNamespace(
        **{name: 0 for name in ZERO}, _last_prompt_tokens=7, _plan_billing=False, _price_source="",
        config=SimpleNamespace(driver="openai/gpt-test"), _accumulate_session_meters=lambda **row: rows.append(row))
    meter_pilot_step(session, DriverResponse(**{"text": "", **fields}), "x" * 400)
    assert bool(rows) == counted
    assert (session._tokens_used > 0) == counted
    assert counted or session._last_prompt_tokens == 7
