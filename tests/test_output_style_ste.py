"""Opt-in Simplified Technical English for the pilot and its workers."""
from __future__ import annotations

from harness.api.settings import post_settings
from harness.output_style import OUTPUT_STYLE_ENV, WORKER_OUTPUT_STYLE_ENV, output_style_turn_note

from tests.test_api_settings_peel import _svc


def _isolate(monkeypatch):
    # post_settings writes os.environ; set first so teardown restores the old values.
    monkeypatch.setenv(OUTPUT_STYLE_ENV, "off")
    monkeypatch.setenv(WORKER_OUTPUT_STYLE_ENV, "off")


def test_the_setting_turns_on_the_pilot_and_the_workers(monkeypatch):
    _isolate(monkeypatch)
    svc, _, _, calls = _svc()
    code, _ = post_settings({"outputStyle": "ste"}, svc)
    assert code == 200
    assert dict(calls["persist"]) == {OUTPUT_STYLE_ENV: "ste", WORKER_OUTPUT_STYLE_ENV: "ste"}
    note = output_style_turn_note()
    assert "OUTPUT STYLE (ste)" in note and "ASD-STE100" in note

    code, _ = post_settings({"outputStyle": "off"}, svc)
    assert code == 200
    assert output_style_turn_note() == ""
