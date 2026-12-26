"""Sealed sessions crypto core: envelope, keys, fail-closed rules."""
from __future__ import annotations

import json
import os
import secrets

import pytest

from harness import seal


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path))
    seal.lock()
    seal._sealed_ids.clear()
    seal._full_ids.clear()
    monkeypatch.setattr(seal, "_from_app", False)
    yield tmp_path
    seal.lock()
    seal._sealed_ids.clear()
    seal._full_ids.clear()


def _configure(master: bytes, enabled: bool = True, **more) -> None:
    os.makedirs(seal.seal_dir(), exist_ok=True)
    with open(seal.config_path(), "w", encoding="utf-8") as fh:
        json.dump({"v": 1, "enabled": enabled, "key_id": seal.key_id(master).hex(), **more}, fh)


def test_envelope_round_trip_and_layout():
    key = secrets.token_bytes(32)
    blob = seal.encrypt(key, "transcript:abc", b"hello")
    assert blob.startswith(b"MNSL\x01")
    assert blob[5:13] == seal.key_id(key)
    assert b"hello" not in blob
    assert seal.decrypt(key, "transcript:abc", blob) == b"hello"
    assert seal.encrypt(key, "p", b"x") != seal.encrypt(key, "p", b"x")


@pytest.mark.parametrize("mutate", [
    lambda b: b[:-1] + bytes([b[-1] ^ 1]),
    lambda b: b[:20] + bytes([b[20] ^ 1]) + b[21:],
    lambda b: b[:13] + bytes([b[13] ^ 1]) + b[14:],
    lambda b: b[:4] + b"\x02" + b[5:],
    lambda b: b"XXXX" + b[4:],
    lambda b: b[:30],
])
def test_changed_ciphertext_fails(mutate):
    key = secrets.token_bytes(32)
    blob = seal.encrypt(key, "p", b"secret text")
    with pytest.raises(seal.SealError):
        seal.decrypt(key, "p", mutate(blob))


def test_purpose_and_key_bind_the_blob():
    key = secrets.token_bytes(32)
    blob = seal.encrypt(key, "transcript:a", b"x")
    with pytest.raises(seal.SealError):
        seal.decrypt(key, "transcript:b", blob)
    with pytest.raises(seal.SealError):
        seal.decrypt(secrets.token_bytes(32), "transcript:a", blob)


def test_unlock_needs_matching_master(state):
    master = secrets.token_bytes(32)
    with pytest.raises(seal.SealError):
        seal.unlock(master)
    _configure(master)
    with pytest.raises(seal.SealError):
        seal.unlock(secrets.token_bytes(32))
    with pytest.raises(seal.SealError):
        seal.unlock(master[:16])
    assert not seal.unlocked()
    seal.unlock(master)
    assert seal.status() == {"configured": True, "enabled": True, "strict": True, "unlocked": True}


def test_session_codec_round_trip_and_isolation(state):
    master = secrets.token_bytes(32)
    _configure(master)
    seal.unlock(master)
    a = seal.create_session("sessa")
    b = seal.create_session("sessb")
    text = a.seal_text("title", "my private title")
    assert seal.is_sealed_text(text)
    assert "private" not in text
    assert a.open_text("title", text) == "my private title"
    with pytest.raises(seal.SealError):
        b.open_text("title", text)
    with pytest.raises(seal.SealError):
        a.open_text("other", text)
    blob = a.seal_json("transcript", {"history": ["hi"]})
    assert a.open_json("transcript", blob) == {"history": ["hi"]}
    assert "sessa" in repr(a) and repr(a).count("'") == 2


def test_session_key_file_holds_no_plain_key(state):
    master = secrets.token_bytes(32)
    _configure(master)
    seal.unlock(master)
    codec = seal.create_session("sessa")
    wrapped = open(seal.session_key_path("sessa"), "rb").read()
    assert codec._key not in wrapped
    assert seal.is_envelope(wrapped)
    with pytest.raises(seal.SealError):
        seal.create_session("sessa")


def test_locked_sealed_session_raises_and_plain_session_is_none(state):
    master = secrets.token_bytes(32)
    _configure(master)
    seal.unlock(master)
    codec = seal.create_session("sessa")
    blob = codec.seal("transcript", b"data")
    seal.lock()
    assert seal.codec_for("plainsess") is None
    with pytest.raises(seal.SealLocked):
        seal.codec_for("sessa")
    with pytest.raises(seal.SealLocked):
        seal.create_session("sessc")
    seal.unlock(master)
    assert seal.codec_for("sessa").open("transcript", blob) == b"data"


def test_either_marker_keeps_a_session_sealed(state):
    master = secrets.token_bytes(32)
    _configure(master)
    seal.unlock(master)
    seal.create_session("sessa")
    seal._sealed_ids.clear()
    assert seal.is_sealed("sessa")
    seal.mark_sealed("sessb")
    assert seal.is_sealed("sessb")
    with pytest.raises(seal.SealError):
        seal.codec_for("sessb")


def test_erase_session_makes_ciphertext_unreadable(state):
    master = secrets.token_bytes(32)
    _configure(master)
    seal.unlock(master)
    codec = seal.create_session("sessa")
    blob = codec.seal("transcript", b"data")
    seal.erase_session("sessa")
    assert not os.path.exists(seal.session_key_path("sessa"))
    with pytest.raises(seal.SealError):
        seal.codec_for("sessa")
    seal.erase_session("sessa")
    assert blob


@pytest.mark.parametrize("sid", ["", "../x", "a/b", "a" * 129, "a b"])
def test_bad_session_ids_are_refused(state, sid):
    with pytest.raises(seal.SealError):
        seal.session_key_path(sid)


def test_a_chat_of_the_default_switch_keeps_its_features(state):
    master = secrets.token_bytes(32)
    _configure(master, strict=False)
    seal.unlock(master)
    seal.create_session("full1")
    assert seal.is_sealed("full1") and not seal.is_strict("full1")
    seal._full_ids.clear()
    assert not seal.is_strict("full1"), "the marker file survives a restart"

    _configure(master, strict=True)
    assert not seal.is_strict("full1"), "the switch does not change an old chat"
    seal.create_session("child", like="full1")
    seal.create_session("strict1")
    assert not seal.is_strict("child") and seal.is_strict("strict1")
    _configure(master, strict=False)
    seal.create_session("child2", like="strict1")
    assert seal.is_strict("child2")

    os.unlink(seal._full_marker("full1"))
    seal._full_ids.clear()
    assert seal.is_strict("full1"), "a lost marker makes a chat strict"
    assert not seal.is_strict("never-made")


def test_a_terminal_command_makes_plain_chats_with_the_default_switch(state, monkeypatch):
    master = secrets.token_bytes(32)
    assert not seal.seals_new_chats()
    _configure(master, strict=False)
    assert not seal.seals_new_chats(), "a terminal command has no key"
    monkeypatch.setattr(seal, "_from_app", True)
    assert seal.seals_new_chats(), "the app got no key: it does not write plain text"
    monkeypatch.setattr(seal, "_from_app", False)
    seal.unlock(master)
    assert seal.seals_new_chats()
    seal.lock()
    _configure(master, strict=True)
    assert seal.seals_new_chats()
    _configure(master, enabled=False, strict=False)
    assert not seal.seals_new_chats()


def test_drafts_of_encrypted_chats_are_kept_encrypted(state):
    from harness import sealed_drafts
    from harness.api.seal import get_session_drafts, post_session_draft

    master = secrets.token_bytes(32)
    _configure(master, strict=False)
    seal.unlock(master)
    seal.create_session("s1")
    draft = {"text": "half a thought", "quotes": [{"quote": "q", "reply": "r"}], "at": 5}
    assert post_session_draft({"session": "s1", "draft": draft})[0] == 200
    assert get_session_drafts()[1] == {
        "locked": False, "drafts": {"s1": {"text": "half a thought", "quotes": [{"quote": "q", "reply": "r"}]}}}
    assert not any(b"half a thought" in p.read_bytes() for p in state.rglob("*") if p.is_file())
    assert post_session_draft({"session": "plain", "draft": draft})[0] == 409
    assert post_session_draft({"draft": draft})[0] == 400
    seal.lock()
    assert get_session_drafts()[1] == {"drafts": {}, "locked": True}
    seal.unlock(master)
    assert sealed_drafts.save("s1", {"text": "  "})
    assert sealed_drafts.load_all() == {}
    sealed_drafts.save("s1", draft)
    seal.erase_session("s1")
    assert sealed_drafts.load_all() == {}


def test_a_new_key_leaves_the_old_chats_in_the_list(state):
    """The OS key store was lost: old chats do not open, and the app works on."""
    from harness.sessions import SessionStore

    master = secrets.token_bytes(32)
    _configure(master, strict=False)
    seal.unlock(master)
    path = str(state / "harness_sessions.json")
    store = SessionStore(path)
    old = store.create("secret title", repo="/w")["id"]
    store.flush()

    seal.lock()
    other = secrets.token_bytes(32)
    _configure(other, strict=False)
    seal.unlock(other)
    store = SessionStore(path)
    titles = {row["id"]: row["title"] for row in store.list()}
    assert titles == {old: "Encrypted session"}
    new = store.create("next", repo="/w")["id"]
    store.flush()
    with pytest.raises(seal.SealError):
        seal.codec_for(old)

    seal.lock()
    _configure(master, strict=False)
    seal.unlock(master)
    titles = {row["id"]: row["title"] for row in SessionStore(path).list()}
    assert titles == {old: "secret title", new: "Encrypted session"}
