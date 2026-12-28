"""Secrets that the masks of v0.9.740 left readable."""
from __future__ import annotations

import pytest

from harness.api.redaction import redact_key_shapes, redact_secret_text, redact_stored_output

GHP = "ghp_" + "a1" * 13
AWS = "AKIA" + "ABCDEFGHIJKLMNOP"


@pytest.mark.parametrize("mask", [redact_secret_text, redact_stored_output])
@pytest.mark.parametrize("scheme", ["", "Bearer ", "basic ", "token "])
def test_a_flag_hides_the_scheme_and_the_token(mask, scheme):
    assert mask(f"cmd --token {scheme}abc123secret foo") == "cmd --token REDACTED foo"
    assert "abc123secret" not in mask(f"cmd --auth-token='{scheme}abc123secret' foo")


@pytest.mark.parametrize("key", [GHP, AWS])
@pytest.mark.parametrize("form", ["{}", "tok_{}", "{}_old", "a-{}-b", "'{}'"])
def test_a_key_beside_an_underscore_is_hidden(key, form):
    assert redact_key_shapes(form.format(key)) == form.format("REDACTED")
