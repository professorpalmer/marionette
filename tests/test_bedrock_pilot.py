"""BedrockDriver: interactive pilot over puppetmaster.bedrock.bedrock_chat."""
from __future__ import annotations

import os
import tempfile

import pytest

from harness import providers as prov
from pmharness.drivers.bedrock import BedrockDriver



def test_a_new_claude_model_gets_the_effort_and_no_budget(monkeypatch):
    monkeypatch.setenv("HARNESS_CODEX_REASONING_EFFORT", "high")
    driver = BedrockDriver("bedrock", "us.anthropic.claude-opus-5-6-v1:0", max_tokens=8000)
    fields = {"thinking": {"type": "adaptive", "display": "summarized"},
              "output_config": {"effort": "high"}}
    extra = driver._extra()
    assert extra["additionalModelRequestFields"] == fields and extra["max_tokens"] == 17024
    assert driver._stamp_thinking_fields({})["additionalModelRequestFields"] == fields



_BEDROCK_ENV = (
    "AWS_BEARER_TOKEN_BEDROCK",
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_SESSION_TOKEN",
    "AWS_REGION",
    "BEDROCK_REGION",
    "BEDROCK_MODEL_ID",
    "AWS_PROFILE",
)


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    state = tempfile.mkdtemp()
    monkeypatch.setenv("HARNESS_STATE_DIR", state)
    # Empty keys.json so get_keys_file_path does not migrate to the real
    # ~/.pmharness/keys.json (which may hold live Bedrock BYOK).
    with open(os.path.join(state, "keys.json"), "w", encoding="utf-8") as f:
        f.write("{}")
    with open(os.path.join(state, "disconnected.json"), "w", encoding="utf-8") as f:
        f.write("[]")
    for ev in _BEDROCK_ENV:
        monkeypatch.delenv(ev, raising=False)
    yield



def test_available_pilots_include_bedrock_and_model_id(monkeypatch):
    monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", "bedrock-bearer-test")
    monkeypatch.setenv(
        "BEDROCK_MODEL_ID",
        "us.anthropic.claude-opus-4-6-20250514-v1:0",
    )
    # Avoid live AWS listing in unit tests (would replace curated fallback).
    monkeypatch.setenv("PMHARNESS_LIVE_MODELS", "0")
    pilots = prov.available_pilots()
    assert "bedrock:us.anthropic.claude-sonnet-4-5-20250929-v1:0" in pilots
    assert "bedrock:us.anthropic.claude-haiku-4-5-20251001-v1:0" in pilots
    assert "bedrock:us.anthropic.claude-opus-4-6-20250514-v1:0" in pilots
    assert "bedrock:amazon.nova-micro-v1:0" in pilots
    assert "bedrock:deepseek.v3.2" in pilots
    assert "bedrock:zai.glm-4.7-flash" in pilots
