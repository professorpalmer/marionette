from types import SimpleNamespace

import pytest

from harness.api.streams import (
    _admit_owned_stream_input,
    _stream_session_pilot,
)
from harness.input_receipts import InputReceiptError
from harness.sessions import SessionStore


def test_explicit_stream_owner_survives_view_switch():
    owner = SimpleNamespace(harness_session_id="a")
    other = SimpleNamespace(harness_session_id="b")
    runners = {"a": owner, "b": other}
    svc = SimpleNamespace(get_pilot=lambda: other, sessions=SimpleNamespace(active="b"),
                          get_runners=lambda: runners, pilot_swap_lock=None)
    assert _stream_session_pilot(svc, "a") is owner
    assert _admit_owned_stream_input(svc, owner, "a", "hello", [], "")[2] == "hello"
    runners["a"] = SimpleNamespace(harness_session_id="a")
    with pytest.raises(InputReceiptError):
        _admit_owned_stream_input(svc, owner, "a", "hello", [], "")
    runners["a"] = other
    with pytest.raises(InputReceiptError):
        _stream_session_pilot(svc, "a")
    with pytest.raises(InputReceiptError):
        _stream_session_pilot(svc, "missing")


def test_session_historical_value_roundtrip_and_legacy(tmp_path):
    path = str(tmp_path / "sessions.json")
    store = SessionStore(path)
    sid = store.create()["id"]
    store.accumulate_meters(sid, input_tokens=100, estimated_cost_usd=0,
                            nominal_cost_usd=2, cache_savings_usd=3,
                            billing="plan", value_complete=True)
    row = SessionStore(path).list()[0]
    assert row["estimated_cost_usd"] == 0
    assert row["nominal_cost_usd"] == 2
    assert row["cache_savings_usd"] == 3
    assert row["plan_calls"] == 1
    assert row["list_price_complete"] is True
    store.accumulate_meters(sid, input_tokens=10, estimated_cost_usd=1)
    row = SessionStore(path).list()[0]
    assert row["estimated_cost_usd"] == 1
    assert row["nominal_cost_usd"] == 3
    assert row["list_price_complete"] is False
