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
    ("cafe", "fr"),
    ("deploy build", "en"),
    ("hello\u65e5\u672c\u8a9e", "mixed"),
    ("abc", "wide"),
])
def test_search_finds_the_chat(state, query, sid):
    hits = search_sessions(state, query)
    assert {hit["session_id"] for hit in hits} == {sid}



def test_a_key_in_wide_letters_is_not_in_the_index(tmp_path):
    key = "sk-abcdefghijklmnopqrstuvwxyz0123456789"
    text = "zebra " + "".join(chr(ord(c) + 0xFEE0) for c in key)
    index_session_transcript(str(tmp_path), "s", {
        "history": [{"role": "user", "content": text}],
        "display": [{"type": "message", "role": "user", "text": text}], "job_ids": []})
    assert search_sessions(str(tmp_path), "zebra")
    assert key.encode() not in (tmp_path / "session_fts.sqlite").read_bytes()
