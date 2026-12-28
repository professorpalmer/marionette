"""Tests for peeled API secret redaction (skills/hooks list responses)."""


from harness.api.redaction import redact_api_secrets



def test_nested_sensitive_keys_and_query_credentials_are_redacted():
    raw = {"HeAdErS": {"Authorization": "Bearer secret-value", "X": "ok"}, "nested": {"API_KEY": "abc"}, "url": "https://x.test/a?access_token=supersecret&next=ok"}
    out = redact_api_secrets(raw)
    assert out["HeAdErS"]["Authorization"] == "REDACTED"
    assert out["nested"]["API_KEY"] == "REDACTED"
    assert "supersecret" not in out["url"]
