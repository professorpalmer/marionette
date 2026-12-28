"""Release audit of v0.9.725: confirmed bugs with no older test file of their own."""
from __future__ import annotations

import json

import pytest

from harness import credential_pool as cp
from harness import keys


@pytest.fixture
def seeding(tmp_path, monkeypatch):
    """The pool of one provider, seeded from the environment and this keys.json."""
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path))
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    path = tmp_path / "keys.json"
    monkeypatch.setattr(keys, "get_keys_file_path", lambda: str(path))
    cp.clear_pools_for_tests()
    yield path
    cp.clear_pools_for_tests()


def _peek(monkeypatch):
    # The pool does not seed while pytest names a test, and pytest sets the
    # name again after the fixtures run.
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    return cp.peek_token("openrouter")



def test_a_placeholder_env_key_does_not_hide_a_stored_key(seeding, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-placeholder-key")
    seeding.write_text(json.dumps({"openrouter": "sk-or-v1-0123456789"}), encoding="utf-8")
    assert _peek(monkeypatch) == "sk-or-v1-0123456789"


def test_a_placeholder_stored_key_is_not_a_credential(seeding, monkeypatch):
    seeding.write_text(json.dumps({"openrouter": "doctor-bearer-token-1"}), encoding="utf-8")
    assert _peek(monkeypatch) is None
