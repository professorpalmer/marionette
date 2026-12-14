"""A pilot request that loses the cached prefix of the previous request is reported."""
from __future__ import annotations

import json
import types

from harness import cache_drop
from harness.cache_drop import find_drop, observe


def _session(history=3, model="claude-opus-5-5"):
    return types.SimpleNamespace(_history=[{}] * history, pilot=types.SimpleNamespace(model=model))


def test_a_cold_write_that_is_never_read_is_a_drop():
    s = _session()
    assert observe(s, {"cache_read_tokens": 0, "cache_write_tokens": 40000}, now=100.0) is None
    drop = observe(s, {"cache_read_tokens": 0, "cache_write_tokens": 41000}, now=110.0)
    assert drop == {"cause": "unattributed", "previous_prefix_tokens": 40000,
                    "cache_read_tokens": 0, "lost_tokens": 40000}


def test_a_warm_read_is_not_a_drop():
    s = _session()
    observe(s, {"cache_read_tokens": 0, "cache_write_tokens": 40000}, now=100.0)
    assert observe(s, {"cache_read_tokens": 39000, "cache_write_tokens": 2000}, now=110.0) is None
    assert observe(s, {"cache_read_tokens": 40000, "cache_write_tokens": 500}, now=120.0) is None


def test_causes():
    prev = {"read": 30000, "write": 2000, "history_len": 10, "model": "m", "at": 0.0}
    assert find_drop(prev, 0, history_len=4, model="m", now=1.0)["cause"] == "history_rewritten"
    assert find_drop(prev, 0, history_len=12, model="n", now=1.0)["cause"] == "model_changed"
    assert find_drop(prev, 0, history_len=12, model="m", now=900.0)["cause"] == "idle"
    assert find_drop(prev, 0, history_len=12, model="m", now=1.0)["cause"] == "unattributed"


def test_small_or_unreported_prefixes_are_not_compared():
    s = _session()
    observe(s, {"cache_read_tokens": 0, "cache_write_tokens": 800}, now=1.0)
    assert observe(s, {"cache_read_tokens": 0, "cache_write_tokens": 900}, now=2.0) is None
    # A call with no cache fields neither compares nor moves the baseline.
    observe(s, {"cache_read_tokens": 0, "cache_write_tokens": 50000}, now=3.0)
    assert observe(s, {"tokens_in": 51000}, now=4.0) is None
    assert observe(s, {"cache_read_tokens": 0, "cache_write_tokens": 0}, now=5.0)["lost_tokens"] == 50000


def test_bad_counts_never_raise():
    s = _session()
    assert observe(s, {"cache_read_tokens": float("inf"), "cache_write_tokens": "x"}, now=1.0) is None
    assert observe(s, None) is None
    assert observe(object(), {"cache_read_tokens": 1}) is None


def _meter_session(tmp_path):
    counters = dict.fromkeys(
        ["_tokens_used", "_tokens_out", "_turn_output_tokens", "_tokens_in", "_last_prompt_tokens",
         "_tokens_cached", "_tokens_cache_write", "_tokens_cache_write_5m", "_tokens_cache_write_1h",
         "_last_turn_cache_read_tokens", "_provider_billed_tokens_in", "_provider_billed_tokens_out",
         "_provider_billed_tokens_cached", "_provider_billed_tokens_cache_write",
         "_provider_billed_tokens_cache_write_5m", "_provider_billed_tokens_cache_write_1h"], 0)
    return types.SimpleNamespace(
        **counters,
        _last_prompt_cache_activity_at=0.0, _plan_billing=False, _price_source="",
        _provider_cost_usd=0.0, _accumulate_session_meters=lambda **kw: None,
        _history=[{"role": "user", "content": "x"}], pilot=types.SimpleNamespace(model="m"),
        config=types.SimpleNamespace(state_dir=str(tmp_path), repo="", driver="anthropic:m"),
        harness_session_id="sid",
    )


def test_meter_step_feeds_the_event_and_the_turn_receipt(tmp_path, monkeypatch):
    from harness.send_loop_phases import meter_pilot_step, persist_turn_receipt

    monkeypatch.setattr("pmharness.registry.resolve_price_with_source",
                        lambda _name: (3.0, 15.0, "catalog"))
    s = _meter_session(tmp_path)
    cache_drop.begin_turn(s)
    for _ in range(2):
        resp = types.SimpleNamespace(meta={"cache_read_tokens": 0, "cache_write_tokens": 30000},
                                     tokens_in=31000, tokens_out=10, text="")
        meter_pilot_step(s, resp, "p")
    events = list(cache_drop.drain_events(s))
    assert [e.kind for e in events] == ["prompt_cache_drop"]
    assert events[0].data["lost_tokens"] == 30000
    assert list(cache_drop.drain_events(s)) == []
    persist_turn_receipt(s, "x")
    rows = [json.loads(l) for p in tmp_path.rglob("*.jsonl") for l in p.read_text().splitlines()]
    assert rows and rows[-1]["cache_drops"][0]["lost_tokens"] == 30000
