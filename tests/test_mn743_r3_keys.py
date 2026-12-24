"""Faults of the stored keys that the third audit found."""

from __future__ import annotations

import os

import pytest

from harness import keys

MODEL, COPY = "BEDROCK_MODEL_ID", "ANTHROPIC_MODEL"


@pytest.fixture(autouse=True)
def bedrock_with_a_model(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(keys, "_ENV_KEY_CACHE", {})
    for name in (*keys.BEDROCK_ENV_FIELDS, COPY):
        # setenv first: then monkeypatch also removes at the end what the code sets.
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    keys.set_bedrock_credentials({"AWS_BEARER_TOKEN_BEDROCK": "stub-bearer", MODEL: "m1"})
    assert os.environ[COPY] == "m1"


def test_a_cleared_bedrock_model_takes_its_copy_with_it():
    status = keys.set_bedrock_credentials({MODEL: ""})
    assert status["model_id"] == ""
    assert MODEL not in os.environ
    assert COPY not in os.environ


@pytest.mark.parametrize("new", ["", "m2"])
def test_the_copy_follows_the_model_while_bedrock_is_off(new):
    keys.set_provider_enabled("bedrock", False)
    keys.set_bedrock_credentials({MODEL: new})
    assert os.environ.get(MODEL, "") == new
    assert os.environ.get(COPY, "") == new


def test_a_model_that_the_user_set_stays(monkeypatch):
    monkeypatch.setenv(COPY, "mine")
    keys.set_bedrock_credentials({MODEL: ""})
    assert os.environ[COPY] == "mine"


def test_another_cleared_field_keeps_the_model():
    keys.set_bedrock_credentials({"AWS_REGION": "eu-west-1"})
    keys.set_bedrock_credentials({"AWS_REGION": ""})
    assert "AWS_REGION" not in os.environ
    assert os.environ[MODEL] == os.environ[COPY] == "m1"
