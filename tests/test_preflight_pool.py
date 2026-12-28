"""Session.preflight accepts pooled OAuth tokens (no env required)."""

from __future__ import annotations

import os
import tempfile

import pytest

from harness import credential_pool as cp
from harness.config import HarnessConfig
from harness.session import Session


@pytest.fixture
def pool_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path))
    monkeypatch.delenv("OPENAI_CODEX_TOKEN", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    cp.clear_pools_for_tests()
    yield tmp_path
    cp.clear_pools_for_tests()


def test_preflight_ok_with_codex_pool_only(pool_dir, monkeypatch):
    cp.add_oauth_entry(
        "openai-codex",
        access_token="eyJhbGciOiJub25lIn0.e30.sig",
        label="chatgpt-codex",
    )
    # Env may be mirrored by add_oauth_entry; clear it to prove preflight
    # accepts the pool itself.
    monkeypatch.delenv("OPENAI_CODEX_TOKEN", raising=False)
    assert not os.environ.get("OPENAI_CODEX_TOKEN")

    cfg = HarnessConfig(
        driver="openai-codex:gpt-5.5",
        state_dir=str(tempfile.mkdtemp()),
    )
    s = Session(cfg)
    assert s.preflight() is None
    # Preflight mirrors for follow-on env checks.
    assert os.environ.get("OPENAI_CODEX_TOKEN", "").startswith("eyJ")
