"""Characterization tests for platform + bedrock API peels."""
from __future__ import annotations


from harness.api.platform import (
    get_bedrock,
    post_bedrock,
)



def test_bedrock_set_clear(monkeypatch):
    monkeypatch.setattr(
        "harness.keys.set_bedrock_credentials",
        lambda patch: {"configured": True, "keys": list(patch.keys())},
    )
    monkeypatch.setattr(
        "harness.keys.clear_bedrock_credentials",
        lambda: {"configured": False},
    )
    monkeypatch.setattr(
        "harness.keys.get_bedrock_status",
        lambda: {"configured": True, "region": "us-east-1"},
    )
    monkeypatch.setattr(
        "harness.auto_registry.sync_agentic_registry_safe", lambda: None
    )

    assert post_bedrock({})[0] == 400
    code, payload = post_bedrock({"AWS_BEARER_TOKEN_BEDROCK": "tok"})
    assert code == 200 and payload["ok"] is True and payload["configured"] is True
    code2, cleared = post_bedrock({"clear": True})
    assert code2 == 200 and cleared["configured"] is False
    code3, status = get_bedrock()
    assert code3 == 200 and status["region"] == "us-east-1"
