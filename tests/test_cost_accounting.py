"""Deterministic cost-accounting tests.

Per AGENTS.md, scoring/cost must be pure functions of tokens + prices. These
exercise the helpers directly (no server, no network, no keys) so pricing is
verifiable in isolation.
"""
import pytest

from types import SimpleNamespace

from harness.server import (
    CACHE_READ_MULTIPLIER,
    CACHE_WRITE_1H_MULTIPLIER,
    _session_cost,
    _session_cost_split,
    _cost_source_label,
    _resolve_active_prices_with_source,
    _spend_is_estimated,
)


PRICE_IN = 3.0   # $/Mtok
PRICE_OUT = 15.0  # $/Mtok



def test_provider_cost_plus_uncovered_estimate_and_workers():
    # Half the pilot tokens lacked usage.cost (legacy turn); price that slice.
    pilot = SimpleNamespace(
        _tokens_in=200_000,
        _tokens_out=20_000,
        _tokens_cached=50_000,
        _worker_tokens_in=0,
        _worker_tokens_out=0,
        _worker_cost_usd=0.40,
        _provider_cost_usd=1.10,
        _provider_billed_tokens_in=100_000,
        _provider_billed_tokens_out=10_000,
        _provider_billed_tokens_cached=40_000,
    )
    rem = _session_cost(100_000, 10_000, 10_000, PRICE_IN, PRICE_OUT)
    assert _session_cost_split(pilot, PRICE_IN, PRICE_OUT) == pytest.approx(1.10 + rem + 0.40)
    assert _cost_source_label(pilot) == "mixed"



def test_anthropic_style_read_plus_write_estimate():
    # Inclusive total: 50 uncached + 100k read + 20k 1h-write.
    uncached, cached, write = 50_000, 100_000, 20_000
    t_in = uncached + cached + write
    cost = _session_cost(
        t_in, 1_000, cached, PRICE_IN, PRICE_OUT,
        cache_write_1h=write,
    )
    expected = (
        (uncached / 1.0e6) * PRICE_IN
        + (cached / 1.0e6) * PRICE_IN * CACHE_READ_MULTIPLIER
        + (write / 1.0e6) * PRICE_IN * CACHE_WRITE_1H_MULTIPLIER
        + (1_000 / 1.0e6) * PRICE_OUT
    )
    assert cost == pytest.approx(expected)



def test_resolve_active_prices_unknown_explicit_openrouter_fails_closed(monkeypatch):
    """(None, None) from resolve_price must not become float(None) or 0.5/2.0."""
    import harness.api.cost as cost_mod
    import pmharness.registry as reg
    from harness.api.cost_accounting import PRICE_SOURCE_UNKNOWN

    class _Cfg:
        driver = "openrouter:acme/definitely-not-a-real-model-xyz"

    monkeypatch.setattr(cost_mod, "_cfg", lambda: _Cfg())
    monkeypatch.setattr(reg, "_PRICE_MEM", {})
    monkeypatch.setattr(reg, "_live_windows", lambda: {})
    pin, pout, src = _resolve_active_prices_with_source()
    assert (pin, pout) == (0.0, 0.0)
    assert src == PRICE_SOURCE_UNKNOWN
    assert _spend_is_estimated("estimated", src) is True



def test_get_swarm_live_logs_on_price_resolve_exception(monkeypatch, caplog):
    """jobs.py resolve_price failures must warn via harness.cost before 0.5/2.0."""
    import logging

    from harness.api.jobs import JobServices, get_swarm_live

    def _boom(_name):
        raise RuntimeError("registry unavailable")

    monkeypatch.setattr(
        "pmharness.registry.resolve_price", _boom, raising=False
    )

    class _Session:
        def state(self):
            return SimpleNamespace()

    class _Pilot:
        _tokens_used = 0
        _tokens_cached = 0
        _worker_tokens_in = 0
        _worker_tokens_out = 0
        _provider_cost_usd = 0.0
        harness_session_id = ""

        def live_local_jobs(self):
            return []

    svc = JobServices(
        cfg=SimpleNamespace(driver="broken/driver", repo="/repo"),
        sessions=SimpleNamespace(active=""),
        get_pilot=lambda: _Pilot(),
        get_session=lambda: _Session(),
        diag=lambda *_a, **_k: None,
        scoped_jobs_snapshot=lambda **_k: [],
        scoped_jobs_with_stores=lambda **_k: ([], None, None),
        retry_on_locked=lambda fn: fn(),
        swarm_registry=lambda: [],
        job_status_is_terminal=lambda _s: False,
        slim_swarm_list_artifacts=lambda *_a, **_k: [],
        job_swarm_accounting=lambda *_a, **_k: (0, 0.0),
        task_swarm_accounting=lambda *_a, **_k: {},
        routing_saved_usd=lambda *_a, **_k: 0.0,
        cache_saved_usd_swarm=lambda *_a, **_k: 0.0,
        tokens_cached_swarm=lambda *_a, **_k: 0,
        repo_session_stamped_meters=lambda *_a, **_k: {},
        session_cost_split=lambda *_a, **_k: 0.0,
        cache_savings=lambda *_a, **_k: 0.0,
        tool_output_savings_fields=lambda *_a, **_k: {},
        cost_source_label=lambda *_a, **_k: "estimated",
    )
    with caplog.at_level(logging.WARNING, logger="harness.cost"):
        code, payload = get_swarm_live(None, svc)
    assert code == 200
    assert payload["session"]["price_source"] == "default"
    assert any("default 0.5/2.0" in r.message for r in caplog.records)


def test_provider_override_keeps_spend_non_estimated():
    assert _spend_is_estimated("provider", "default") is False
    assert _spend_is_estimated("estimated", "live") is True
    assert _spend_is_estimated("mixed", "static") is True



def test_boot_session_cost_keeps_provider_usd_when_split_raises(monkeypatch):
    from harness.api import usage_meters as um

    um._boot_usage_reset_for_tests()
    runner = SimpleNamespace(
        _provider_cost_usd=1.25,
        _worker_cost_usd=0.0,
        config=SimpleNamespace(driver="broken"),
    )

    def _boom_prices(_runner):
        raise RuntimeError("no runner price")

    def _boom_split(*_a, **_k):
        raise RuntimeError("no split")

    monkeypatch.setattr(um, "_resolve_prices_for_runner", _boom_prices)
    monkeypatch.setattr(um, "_iter_live_runners", lambda: [runner])
    monkeypatch.setattr(um, "_session_cost_split", _boom_split)
    try:
        total = um._boot_session_cost(1.0, 2.0)
        assert total == pytest.approx(1.25)
    finally:
        um._boot_usage_reset_for_tests()
