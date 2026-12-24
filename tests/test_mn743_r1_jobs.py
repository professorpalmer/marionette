from __future__ import annotations

"""Confirmed faults of the scratch notes."""

import json
import os
import secrets

import pytest

from harness import seal
from harness.session_scratch import SCRATCH_FILENAME, ScratchStoreError, SessionScratchStore


@pytest.fixture
def sealed_session(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path))
    seal.lock()
    seal._sealed_ids.clear()
    master = secrets.token_bytes(32)
    os.makedirs(seal.seal_dir(), exist_ok=True)
    with open(seal.config_path(), "w", encoding="utf-8") as fh:
        json.dump({"v": 1, "enabled": True, "key_id": seal.key_id(master).hex()}, fh)
    seal.unlock(master)
    seal.create_session("sealedsid")
    yield "sealedsid"
    seal.lock()
    seal._sealed_ids.clear()


@pytest.mark.parametrize("key, value", [("k", "bad \ud800"), ("bad \ud800", "v")],
                         ids=["value", "key"])
def test_half_of_a_surrogate_pair_is_a_store_error(tmp_path, key, value):
    store = SessionScratchStore(str(tmp_path))
    store.set("old", "café \U0001f600")
    with pytest.raises(ScratchStoreError, match="failed to persist"):
        store.set(key, value)
    assert os.listdir(tmp_path) == [SCRATCH_FILENAME]
    assert store.list() == [("old", 6)]
    assert store.get("old") == "café \U0001f600"


def test_half_of_a_surrogate_pair_is_a_store_error_in_a_sealed_session(tmp_path, sealed_session):
    store = SessionScratchStore(str(tmp_path), lambda: sealed_session)
    store.set("old", "1")
    with pytest.raises(ScratchStoreError, match="failed to persist"):
        store.set("k", "bad \ud800")
    assert store.list() == [("old", 1)]
