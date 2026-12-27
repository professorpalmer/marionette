"""Session search finds words in each script."""
from __future__ import annotations

import pytest

from harness.session_fts import index_session_transcript, search_sessions

CHATS = {
    "zh": "\u6211\u4eec\u4eca\u5929\u7684\u4f1a\u8bae\u8ba8\u8bba\u4e86\u7f13\u5b58",
    "ru": "\u041f\u0440\u0438\u0432\u0435\u0442, \u043f\u043e\u0447\u0438\u043d\u0438 \u0441\u0431\u043e\u0440\u043a\u0443",
    "fr": "The caf\u00e9 page is broken",
    "ko": "\ub0b4\uc77c \ud68c\uc758\uc5d0\uc11c \ubc30\ud3ec",
    "th": "\u0e1e\u0e23\u0e38\u0e48\u0e07\u0e19\u0e35\u0e49\u0e08\u0e30\u0e2a\u0e48\u0e07\u0e07\u0e32\u0e19",
    "en": "deploy the build",
    "mixed": "Hello\u65e5\u672c\u8a9e world",
    "ainu": "\u31f0\u31f1\u31f2",
    "hangul_half": "\uffa1\uffa2\uffa3",
    "hi": "\u0928\u092e\u0938\u094d\u0924\u0947 \u0926\u0941\u0928\u093f\u092f\u093e",
    "th_parts": "\u0e2a\u0e27\u0e22 \u0e41\u0e25\u0e30 \u0e2a\u0e14\u0e43\u0e2a",
    "wide": "\uff21\uff22\uff23 page",
    "number": "page n\u00ba 7 of FTS5",
    "sigma": "\u65e5\u0391\u03a3\u0391\u03a3 x",
    "ar": "\u0645\u0631\u062d\u0628\u0627 \u0628\u0643",
}


@pytest.fixture
def state(tmp_path):
    for sid, text in CHATS.items():
        index_session_transcript(str(tmp_path), sid, {
            "history": [{"role": "user", "content": text}],
            "display": [{"type": "message", "role": "user", "text": text}],
            "job_ids": [],
        })
    return str(tmp_path)


@pytest.mark.parametrize("query, sid", [
    ("\u4f1a\u8bae", "zh"),
    ("\u4f1a\u8bae \u7f13\u5b58", "zh"),
    ("\u043f\u0440\u0438\u0432\u0435\u0442", "ru"),
    ("caf\u00e9", "fr"),
    ("cafe", "fr"),
    ("\ud68c\uc758", "ko"),
    ("\u0e2a\u0e48\u0e07\u0e07\u0e32\u0e19", "th"),
    ("deploy build", "en"),
    ("hello\u65e5\u672c\u8a9e", "mixed"),
    ("\uff28ello\u65e5\u672c", "mixed"),
    ("\u31f1\u31f2", "ainu"),
    ("\u65e5\u0391\u03a3", "sigma"),
    ("abc", "wide"),
    ("\uff21\uff22\uff23", "wide"),
    ("\uff26\uff34\uff33\uff15", "number"),
    ("n\u00ba", "number"),
    ("deploy _ build", "en"),
    ("deploy \u0301 build", "en"),
    ("\uffa1\uffa2", "hangul_half"),
    ("\u0928\u092e\u0938\u094d\u0924\u0947", "hi"),
    ("\u0645\u0631\u062d\u0628\u0627", "ar"),
])
def test_search_finds_the_chat(state, query, sid):
    hits = search_sessions(state, query)
    assert {hit["session_id"] for hit in hits} == {sid}


@pytest.mark.parametrize("query", ["\u5929\u6c14", "\u4f1a\u8bae \u5929\u6c14", "\u0e2a\u0e27\u0e31\u0e2a\u0e14\u0e35", "%", "_", "\"'()*", ""])
def test_search_gives_no_wrong_chat(state, query):
    assert list(search_sessions(state, query)) == []


@pytest.mark.parametrize("word", ["deploy", "\u7f13\u5b58"])
def test_one_long_chat_does_not_hide_the_other_chats(tmp_path, word):
    for sid, rows in (("long", 60), ("b", 1), ("c", 1)):
        rows = [{"type": "message", "role": "user", "text": f"{word} {n}"} for n in range(rows)]
        index_session_transcript(str(tmp_path), sid, {"history": [], "display": rows, "job_ids": []})
    assert len(search_sessions(str(tmp_path), word, limit=2)) == 2
    hits = search_sessions(str(tmp_path), word, limit=5)
    assert {hit["session_id"] for hit in hits} == {"long", "b", "c"}
    assert all(word in hit["snippet"] for hit in hits)


def test_the_shown_text_has_the_word_after_letters_that_fold_longer(tmp_path):
    text = "\u0130" * 400 + " \u7f13\u5b58 " + "x" * 400
    index_session_transcript(str(tmp_path), "s", {
        "history": [], "display": [{"type": "message", "role": "user", "text": text}], "job_ids": []})
    (hit,) = search_sessions(str(tmp_path), "\u7f13\u5b58")
    assert "\u7f13\u5b58" in hit["snippet"]


def test_a_key_in_wide_letters_is_not_in_the_index(tmp_path):
    key = "sk-abcdefghijklmnopqrstuvwxyz0123456789"
    text = "zebra " + "".join(chr(ord(c) + 0xFEE0) for c in key)
    index_session_transcript(str(tmp_path), "s", {
        "history": [{"role": "user", "content": text}],
        "display": [{"type": "message", "role": "user", "text": text}], "job_ids": []})
    assert search_sessions(str(tmp_path), "zebra")
    assert key.encode() not in (tmp_path / "session_fts.sqlite").read_bytes()


def test_a_password_in_wide_quotes_is_not_in_the_index(tmp_path):
    text = "zebra PASSWORD=\uff02my secret phrase\uff02 ok"
    index_session_transcript(str(tmp_path), "s", {
        "history": [], "display": [{"type": "message", "role": "user", "text": text}], "job_ids": []})
    (hit,) = search_sessions(str(tmp_path), "zebra")
    assert "secret" not in hit["snippet"] and "phrase" not in hit["snippet"]


def test_a_submitted_secret_in_wide_letters_is_not_in_the_index(tmp_path, monkeypatch):
    secret = "pw" + "".join(chr(ord(c) + 0xFEE0) for c in "ABzzzz1234")
    monkeypatch.setattr("harness.session_fts.mask_secret_values", lambda text: text.replace(secret, "[hidden]"))
    index_session_transcript(str(tmp_path), "s", {
        "history": [], "display": [{"type": "message", "role": "user", "text": f"zebra {secret}"}], "job_ids": []})
    (hit,) = search_sessions(str(tmp_path), "zebra")
    assert "[hidden]" in hit["snippet"] and "1234" not in hit["snippet"]


def test_a_latin_letter_with_no_case_uses_the_word_index():
    from harness.session_fts import _needs_scan

    assert not _needs_scan("\u0294a") and not _needs_scan("n\u00ba")
    assert not any(map(_needs_scan, ("\u02bbokina", "\u0561\u0559", "\u0431\ua66e")))
    assert all(map(_needs_scan, ("a\u65e5", "\u3005", "\u30fc", "\u0e46")))
