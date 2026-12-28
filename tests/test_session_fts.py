"""Hermetic tests for FTS5 session transcript recall."""
from __future__ import annotations

import tempfile

from harness.session_fts import (
    index_session_transcript,
    remove_session_from_index,
    search_sessions,
)
from harness.sessions import save_transcript


def _synthetic_transcript(user_text: str, assistant_text: str = "") -> dict:
    history = [{"role": "user", "content": user_text}]
    display = [{"type": "message", "role": "user", "text": user_text}]
    if assistant_text:
        history.append({"role": "assistant", "content": assistant_text})
        display.append({"type": "message", "role": "assistant", "text": assistant_text})
    return {"history": history, "display": display, "job_ids": []}



def test_save_transcript_hooks_fts_index():
    with tempfile.TemporaryDirectory() as state_dir:
        save_transcript(
            state_dir,
            "hook-sess",
            _synthetic_transcript("durable state mango indexing"),
        )
        hits = search_sessions(state_dir, "mango")
        assert len(hits) == 1
        assert hits[0]["session_id"] == "hook-sess"


def test_remove_session_from_index():
    with tempfile.TemporaryDirectory() as state_dir:
        index_session_transcript(
            state_dir,
            "gone-sess",
            _synthetic_transcript("temporary blueberry content"),
        )
        assert search_sessions(state_dir, "blueberry")
        assert remove_session_from_index(state_dir, "gone-sess")
        assert search_sessions(state_dir, "blueberry") == []


def test_index_rejects_unsafe_session_id():
    with tempfile.TemporaryDirectory() as state_dir:
        assert index_session_transcript(
            state_dir,
            "../evil",
            _synthetic_transcript("should not index"),
        ) is False
        assert search_sessions(state_dir, "should") == []
