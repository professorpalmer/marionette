"""Hermetic tests for HARNESS_SCHEMA_TOKEN_CALIBRATION (S07)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.schema_token_calibration import (
    SchemaTokenCalibrator,
    estimate_tools_from_schema,
)
from harness.send_loop_phases import meter_pilot_step



def _session(budget: int = 100_000) -> ConversationalSession:
    cfg = HarnessConfig(max_context_tokens=budget)
    s = ConversationalSession(cfg)
    s._history[0]["content"] = "sys"
    return s



def test_sustained_drift_triggers_reset():
    cal = SchemaTokenCalibrator()
    fp = "stable"
    for _ in range(3):
        cal.maybe_update(
            provider_floor=1000,
            non_tool_heuristic=100,
            cold_start_tools=100,
            fingerprint=fp,
        )
    assert cal.disabled is True
    assert cal.ema_factor == 1.0
    assert cal.observation_count == 0


def test_calibration_success_telemetry():
    cal = SchemaTokenCalibrator()
    cal.observation_count = 20
    cal.residual_sum = 100.0
    cal.provider_floor_sum = 20_000.0
    assert cal.mean_residual_pct() == pytest.approx(0.005)
    assert cal.calibration_success() is True



def test_meter_pilot_step_triggers_calibration_update(monkeypatch):
    monkeypatch.setenv("HARNESS_SCHEMA_TOKEN_CALIBRATION", "1")
    s = _session()
    s._history.append({"role": "user", "content": "hello"})

    prefix = s._context_usage_prefix_tokens()
    tools = s._build_visible_tools_schema()
    cold, _ = estimate_tools_from_schema(tools)
    non_tool = sum(prefix.values())
    provider_floor = non_tool + cold * 2

    resp = SimpleNamespace(tokens_out=5, tokens_in=provider_floor, meta={})
    meter_pilot_step(s, resp, prompt="hello")

    cal = s._schema_token_calibrator
    assert cal.observation_count == 1
    assert s._last_prompt_tokens == provider_floor


def test_no_cost_invention_from_calibration_fields(monkeypatch):
    monkeypatch.setenv("HARNESS_SCHEMA_TOKEN_CALIBRATION", "1")
    s = _session()
    s._tokens_in = 100
    s._tokens_out = 50
    s._tokens_used = 150
    s._provider_cost_usd = 0.42

    usage = s.get_context_usage()
    assert s._tokens_in == 100
    assert s._tokens_out == 50
    assert s._tokens_used == 150
    assert s._provider_cost_usd == 0.42
    assert "schema_token_calibration_basis" in usage
