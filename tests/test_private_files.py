"""Saved keys at rest: sealed with a master key, plain without one, never lost."""
from __future__ import annotations

import json
import os
import secrets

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


def test_a_new_key_never_touches_the_disk_in_plain_text(state):
    seal.unlock(MASTER)
    keys.set_api_key("openrouter", SECRET)
    assert SECRET.encode() not in _on_disk(state)
    keys.clear_api_key("openrouter")
    assert "openrouter" not in keys._read_keys()


def test_with_no_master_key_all_stays_as_it_was(state):
    keys.set_api_key("openrouter", SECRET)
    assert json.loads((state / "keys.json").read_text())["openrouter"] == SECRET
    assert private_files.status() == {"credentials_sealed": False, "credentials_locked": False}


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


def test_pool_entries_of_both_files_stay_and_the_later_one_wins():
    row = lambda i, token: {"id": i, "access_token": token}
    merged = credential_pool.merge_stores(
        {"version": 1, "pools": {"a": [row("1", "old"), row("2", "two")]}, "removed": ["x"]},
        {"version": 1, "pools": {"a": [row("1", "new")], "b": [row("3", "three")]}, "removed": ["y"]},
    )
    assert merged["pools"] == {"a": [row("1", "new"), row("2", "two")], "b": [row("3", "three")]}
    assert merged["removed"] == ["x", "y"]


def test_a_sealed_file_that_does_not_open_is_kept_aside(state):
    seal.unlock(MASTER)
    keys.set_api_key("openrouter", SECRET)
    path = state / "keys.json.sealed"
    damaged = path.read_bytes()[:-1] + b"!"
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


def test_a_plain_file_that_does_not_parse_stays(state):
    (state / "keys.json").write_text('{"openrouter": "sk-')
    seal.unlock(MASTER)
    assert (state / "keys.json").read_text() == '{"openrouter": "sk-'


def test_another_profile_key_opens_nothing(state):
    seal.unlock(MASTER)
    keys.set_api_key("openrouter", SECRET)
    seal.lock()
    with pytest.raises(seal.SealError):
        seal.unlock(secrets.token_bytes(32))
    assert keys._read_keys() == {}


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


def test_a_terminal_command_says_why_it_has_no_key(state, capsys):
    from harness import cli

    seal.unlock(MASTER)
    keys.set_api_key("openrouter", SECRET)
    cli._say_when_keys_are_locked()
    assert capsys.readouterr().err == ""
    seal.lock()
    cli._say_when_keys_are_locked()
    assert private_files.LOCKED_NOTICE in capsys.readouterr().err
