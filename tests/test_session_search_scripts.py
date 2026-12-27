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
])
def test_search_finds_the_chat(state, query, sid):
    hits = search_sessions(state, query)
    assert {hit["session_id"] for hit in hits} == {sid}


@pytest.mark.parametrize("query", ["\u5929\u6c14", "\u4f1a\u8bae \u5929\u6c14", "%", "_", "\"'()*", ""])
def test_search_gives_no_wrong_chat(state, query):
    assert list(search_sessions(state, query)) == []
