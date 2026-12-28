"""Tests for provider cassette record/replay (pmharness/drivers/cassette.py)."""
import json


from pmharness.drivers.base import DriverResponse
from pmharness.drivers.cassette import CassetteDriver


class _CountingStub:
    name = "count-stub"
    model = "count-stub"

    def __init__(self):
        self.calls = 0

    def complete(self, task_prompt: str, *, system: str = "") -> DriverResponse:
        self.calls += 1
        text = f"echo:{task_prompt}"
        return DriverResponse(
            text=text,
            tokens_in=10,
            tokens_out=5,
            latency_ms=1.0,
            model=self.model,
            meta={"reasoning": "cached thought"},
        )

    def chat(self, messages, *, tools=None, system=None) -> DriverResponse:
        self.calls += 1
        text = json.dumps(messages)
        return DriverResponse(
            text=text,
            tokens_in=12,
            tokens_out=6,
            latency_ms=1.0,
            model=self.model,
        )



def test_scrubbing_redacts_sk_pattern(monkeypatch, tmp_path):
    cassette_dir = str(tmp_path)

    class _LeakyStub(_CountingStub):
        def complete(self, task_prompt: str, *, system: str = "") -> DriverResponse:
            self.calls += 1
            return DriverResponse(
                text="secret sk-abcdefghijklmnopqrstuvwxyz here",
                tokens_in=1,
                tokens_out=1,
                model=self.model,
            )

    inner = _LeakyStub()
    monkeypatch.setenv("HARNESS_CASSETTE_MODE", "record")
    monkeypatch.setenv("HARNESS_CASSETTE_DIR", cassette_dir)
    driver = CassetteDriver(inner, mode="record", cassette_dir=cassette_dir)
    driver.complete("scrub-me")

    raw = (tmp_path / "count-stub.json").read_text(encoding="utf-8")
    assert "sk-abcdefghijklmnopqrstuvwxyz" not in raw
    assert "[REDACTED]" in raw
