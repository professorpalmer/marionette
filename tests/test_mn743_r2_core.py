from __future__ import annotations

import pytest

from harness import billing_envelope
from harness.api.usage import post_usage


@pytest.fixture(autouse=True)
def _scratch_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path / "state"))


@pytest.mark.parametrize("body", [
    {"cap_usd": True},
    {"auto_reload_amount_usd": True},
    {"auto_reload_amount_usd": False},
    {"auto_reload": {"enabled": True, "amount_usd": True}},
    {"cap_usd": [5]},
    {"auto_reload_amount_usd": {"usd": 5}},
])
def test_a_value_that_is_no_amount_is_refused_and_nothing_is_stored(body):
    assert post_usage({"cap_usd": 20, "auto_reload_amount_usd": 3})[0] == 200
    before = billing_envelope.load_envelope()

    status, reply = post_usage(body)

    assert status == 400
    assert "must be a number" in reply["error"]
    assert billing_envelope.load_envelope() == before


@pytest.mark.parametrize("clear", [False, ""])
def test_false_or_empty_still_removes_the_cap(clear):
    assert post_usage({"cap_usd": 20})[0] == 200
    status, reply = post_usage({"cap_usd": clear})
    assert status == 200
    assert reply["envelope"]["cap"] is None
