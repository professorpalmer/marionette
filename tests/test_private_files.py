"""Saved keys at rest: sealed with a master key, plain without one, never lost."""
from __future__ import annotations

import json
import os

import pytest

from harness import credential_pool, keys, private_files, seal, wiki_config

SECRET = "sk-or-v1-" + "a1b2" * 10
MASTER = bytes(range(32))


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(keys, "_KEYS_FILE", str(tmp_path / "legacy" / "keys.json"))
    for name in ("OPENROUTER_API_KEY", "WIKI_API_BASE", "WIKI_OWNER_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    seal.lock()
    os.makedirs(seal.seal_dir(), exist_ok=True)
    with open(seal.config_path(), "w", encoding="utf-8") as fh:
        json.dump({"v": 1, "enabled": False, "key_id": seal.key_id(MASTER).hex()}, fh)
    credential_pool.clear_pools_for_tests()
    yield tmp_path
    seal.lock()
    credential_pool.clear_pools_for_tests()


def _on_disk(folder) -> bytes:
    return b"\n".join(p.read_bytes() for p in folder.rglob("*") if p.is_file())


def test_the_key_seals_what_is_on_disk_and_each_reader_still_reads_it(state):
    keys.set_api_key("openrouter", SECRET)
    credential_pool.add_api_key("openrouter", SECRET, label="mine")
    wiki_config.set_wiki_config("https://portablellm.wiki/me", owner_token="wiki-" + SECRET)
    assert SECRET.encode() in _on_disk(state)

    seal.unlock(MASTER)

    assert SECRET.encode() not in _on_disk(state)
    assert not (state / "keys.json").exists() and not (state / "auth_pool.json").exists()
    assert keys._read_keys()["openrouter"] == SECRET
    assert wiki_config.get_wiki_config()["has_token"] is True
    credential_pool.clear_pools_for_tests()
    assert [e.access_token for e in credential_pool.load_pool("openrouter").entries()] == [SECRET]
    from harness.jev.client import resolve_openrouter_key
    assert resolve_openrouter_key() == SECRET



def test_a_locked_store_keeps_its_keys_and_takes_new_ones(state, monkeypatch):
    seal.unlock(MASTER)
    keys.set_api_key("openrouter", SECRET)
    keys.set_api_key("groq", "gsk_" + "old1" * 10)
    sealed = (state / "keys.json.sealed").read_bytes()
    seal.lock()

    assert private_files.status()["credentials_locked"] is True
    assert keys._read_keys() == {}
    # A key of the shell must not go over the saved one that nobody can see now.
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-v1-" + "ffff" * 10)
    assert keys.persist_env_api_keys() == []
    new = "gsk_" + "new2" * 10
    keys.set_api_key("groq", new)
    assert (state / "keys.json.sealed").read_bytes() == sealed

    seal.unlock(MASTER)
    assert keys._read_keys() == {"openrouter": SECRET, "groq": new}
    assert not (state / "keys.json").exists()


def test_a_wiki_address_saved_while_locked_does_not_get_the_old_token(state):
    seal.unlock(MASTER)
    wiki_config.set_wiki_config("https://portablellm.wiki/me", owner_token="wiki-" + SECRET)
    seal.lock()
    wiki_config.set_wiki_config("https://other.example")
    seal.unlock(MASTER)
    assert wiki_config.get_wiki_config() == {"api_base": "https://other.example", "has_token": False}
    wiki_config.clear_wiki_config()
    assert wiki_config.get_wiki_config()["has_token"] is False



def test_a_sealed_file_that_does_not_open_is_kept_aside(state):
    seal.unlock(MASTER)
    keys.set_api_key("openrouter", SECRET)
    path = state / "keys.json.sealed"
    raw = path.read_bytes()
    damaged = raw[:-1] + bytes([raw[-1] ^ 1])  # A fixed byte is the right one in 1 of 256 runs.
    path.write_bytes(damaged)
    assert keys._read_keys() == {}
    keys.set_api_key("groq", "gsk_" + "new2" * 10)
    kept = list(state.glob("keys.json.sealed.unreadable-*"))
    assert [p.read_bytes() for p in kept] == [damaged]
    assert list(keys._read_keys()) == ["groq"]


def test_a_failed_seal_leaves_the_plain_file(state, monkeypatch):
    keys.set_api_key("openrouter", SECRET)
    monkeypatch.setattr(private_files, "write_sealed", lambda *a: (_ for _ in ()).throw(OSError("disk full")))
    seal.unlock(MASTER)
    assert json.loads((state / "keys.json").read_text())["openrouter"] == SECRET



def test_unlock_after_the_start_loads_the_keys(state):
    import base64
    from harness.api.seal import SealServices, get_seal_status, post_seal_unlock

    seal.unlock(MASTER)
    keys.set_api_key("openrouter", SECRET)
    seal.lock()
    calls = []
    svc = SealServices(get_sessions=lambda: None, reload_credentials=lambda: calls.append(keys._read_keys()))
    assert get_seal_status(svc)[1]["credentials_locked"] is True
    body = {"master_key": base64.b64encode(MASTER).decode()}
    code, reply = post_seal_unlock(dict(body), svc)
    assert code == 200 and reply["credentials_locked"] is False
    assert calls == [{"openrouter": SECRET}]
    post_seal_unlock(dict(body), svc)
    assert len(calls) == 1
