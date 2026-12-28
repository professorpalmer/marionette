"""Hermetic tests for optional observability side export."""
from __future__ import annotations

import json
import os
import time

import pytest

from harness.observability_export import (
    _reset_for_tests,
    emit_event,
    export_enabled,
    export_routing_savings,
    export_tool_output_savings,
)


def _wait_for_file(path, timeout=2.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if os.path.isfile(path):
            return True
        time.sleep(0.02)
    return os.path.isfile(path)



@pytest.fixture(autouse=True)
def _reset_observability():
    _reset_for_tests()
    yield
    _reset_for_tests()


def test_export_disabled_by_default(monkeypatch, tmp_path):
    monkeypatch.delenv("HARNESS_OBSERVABILITY_EXPORT", raising=False)
    out = tmp_path / "obs.jsonl"
    monkeypatch.setenv("HARNESS_OBSERVABILITY_EXPORT_FILE", str(out))
    assert not export_enabled()
    emit_event("harness.test", {"x": 1})
    export_tool_output_savings(
        session_id="s",
        tool_call_id="tc",
        original_chars=1000,
        compact_chars=100,
        tokens_saved=225,
    )
    time.sleep(0.05)
    assert not out.exists()



def test_export_redacts_seeded_secret_kinds(monkeypatch, tmp_path):
    out = tmp_path / "events.jsonl"
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("HARNESS_OBSERVABILITY_EXPORT", "1")
    monkeypatch.setenv("HARNESS_OBSERVABILITY_EXPORT_FILE", str(out))
    jwt = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0In0.signaturepadxx"
    emit_event("harness.test.event", {"note": "keep " + jwt})
    assert _wait_for_file(out)
    rec = json.loads(out.read_text(encoding="utf-8").strip().splitlines()[0])
    assert jwt not in json.dumps(rec)
    assert rec["attributes"]["note"].startswith("keep ")
    assert "***" in rec["attributes"]["note"]
    assert rec["attributes"]["install.id"]



def test_http_failure_never_raises(monkeypatch):
    monkeypatch.setenv("HARNESS_OBSERVABILITY_EXPORT", "1")
    monkeypatch.setenv(
        "HARNESS_OBSERVABILITY_EXPORT_ENDPOINT",
        "http://127.0.0.1:1/unreachable",
    )
    monkeypatch.setenv("HARNESS_OBSERVABILITY_EXPORT_TIMEOUT_MS", "20")
    export_routing_savings(
        job_id="j1",
        routing_saved_usd=0.05,
        routing_savings_basis="estimated",
    )
