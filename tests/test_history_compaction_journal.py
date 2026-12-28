"""Tests for history compaction journal."""
from __future__ import annotations

import sqlite3
import tempfile
import time

import pytest

from harness.history_compaction_journal import (
    EVENT_CACHE_BUST,
    EVENT_COMPACT,
    fingerprint_transcript,
    history_compaction_payload,
    load_compaction_session_state,
    record_history_compaction,
    save_compaction_session_state,
    summarize_history_compactions,
)

_GOOD_SUMMARY = (
    "## Historical Task Snapshot\n"
    "Journal fixture summary seeded past the degenerate-char floor.\n"
    "## Resolved\nHistory compaction journal record written.\n"
    "## Pending / Open Questions\nNone.\n"
    "## Key Facts / Decisions / Files\ntests/test_history_compaction_journal.py\n"
)


@pytest.fixture(autouse=True)
def _allow_small_fixture_compaction(monkeypatch):
    monkeypatch.setattr("harness.compaction_mixin.MIN_COMPACTABLE_TOKENS", 0)



def test_savings_pct_legacy_percentage_coerced_to_ratio():
    """Writers that still pass 0..100 percentage points are stored as 0..1."""
    with tempfile.TemporaryDirectory() as state_dir:
        record_history_compaction(
            state_dir,
            "sess-pct",
            messages_compacted=3,
            chars_before=2000,
            chars_after=500,
            summary_preview=_GOOD_SUMMARY,
            savings_pct=66.7,
        )
        conn = sqlite3.connect(f"{state_dir}/history_compaction.sqlite")
        try:
            row = conn.execute(
                "SELECT savings_pct FROM compactions"
            ).fetchone()
            assert row[0] == pytest.approx(0.667)
        finally:
            conn.close()



def test_journal_stores_measured_cost_only_when_provided():
    with tempfile.TemporaryDirectory() as state_dir:
        record_history_compaction(
            state_dir,
            "sess-cost",
            messages_compacted=2,
            chars_before=1000,
            chars_after=200,
            summary_preview="ok",
            estimated_cost_usd=0.0123,
        )
        summary = summarize_history_compactions(state_dir, session_id="sess-cost")
        assert summary.estimated_cost_usd == pytest.approx(0.0123)
        payload = history_compaction_payload(state_dir, "sess-cost")
        assert payload["history_compaction_cost_usd"] == pytest.approx(0.0123)



def test_inverse_partial_schema_without_event_kind_declines_deferred_rows(
    monkeypatch,
):
    """Without event_kind, deferred/refreeze rows must not land or masquerade."""
    from harness.history_compaction_journal import (
        record_compact_deferred,
        record_compact_refreeze,
    )

    with tempfile.TemporaryDirectory() as state_dir:
        path = f"{state_dir}/history_compaction.sqlite"
        conn = sqlite3.connect(path)
        try:
            conn.execute(
                "CREATE TABLE compactions ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "session_id TEXT NOT NULL, "
                "ts REAL NOT NULL, "
                "messages_compacted INTEGER NOT NULL, "
                "chars_before INTEGER NOT NULL, "
                "chars_after INTEGER NOT NULL, "
                "summary_preview TEXT NOT NULL DEFAULT '')"
            )
            conn.commit()
        finally:
            conn.close()

        monkeypatch.setattr(
            "harness.history_compaction_journal._TELEMETRY_COLUMNS",
            (),
        )

        record_compact_deferred(state_dir, "sess-no-kind", cache_read_tokens=9000)
        record_compact_refreeze(state_dir, "sess-no-kind", cache_bust_tokens=500)

        conn = sqlite3.connect(path)
        try:
            assert conn.execute("SELECT COUNT(*) FROM compactions").fetchone()[0] == 0
        finally:
            conn.close()

        summary = summarize_history_compactions(state_dir, "sess-no-kind")
        assert summary.record_count == 0
        assert summary.deferred_count == 0
        assert summary.refreeze_count == 0
        assert summary.cache_read_tokens == 0

        payload = history_compaction_payload(state_dir, "sess-no-kind")
        assert payload["history_compactions"] == 0
        assert payload["history_compaction_deferred"] == 0
        assert payload["history_compaction_refreeze"] == 0
        assert "history_compaction_ran" not in payload
        assert payload["history_cache_read_tokens"] == 0



def test_compaction_journal_written_during_history_compact():
    from harness.config import HarnessConfig
    from harness.conversation import ConversationalSession

    class _MockPilot:
        name = "mock"

        def __init__(self, return_text=_GOOD_SUMMARY):
            self.return_text = return_text

        def chat(self, messages, tools=None, system=None):
            return type("R", (), {"text": self.return_text, "error": "", "tokens_out": 1})()

        def complete(self, prompt, system=None):
            return type("R", (), {"text": self.return_text, "error": "", "tokens_out": 1})()

    with tempfile.TemporaryDirectory() as state_dir:
        cfg = HarnessConfig(max_context_tokens=1000, state_dir=state_dir)
        session = ConversationalSession(cfg)
        session.harness_session_id = "compact-test"
        session._history[0]["content"] = "sys"
        session.pilot = _MockPilot()  # type: ignore

        for i in range(10):
            session._history.append({"role": "user", "content": f"User {i}: " + ("A" * 150)})
            session._history.append({"role": "assistant", "content": f"Assistant {i}: " + ("B" * 150)})

        list(session._maybe_compact_history())

        summary = summarize_history_compactions(state_dir, session_id="compact-test")
        assert summary.record_count == 1
        assert summary.tokens_saved > 0
        assert summary.cache_bust_tokens > 0
        assert summary.estimated_cost_usd is None

        conn = sqlite3.connect(f"{state_dir}/history_compaction.sqlite")
        try:
            # Deterministic event model: one compact + one cache_bust signal.
            row = conn.execute("SELECT COUNT(*) FROM compactions").fetchone()
            assert row[0] == 2
            kinds = {
                r[0]
                for r in conn.execute("SELECT event_kind FROM compactions").fetchall()
            }
            assert kinds == {EVENT_COMPACT, EVENT_CACHE_BUST}
            compact = conn.execute(
                "SELECT estimated_cost_usd, cache_bust_tokens, savings_pct "
                "FROM compactions WHERE event_kind = ?",
                (EVENT_COMPACT,),
            ).fetchone()
            assert compact[0] is None
            assert compact[1] == 0  # bust counted on the signal row only
            assert 0.0 < float(compact[2]) <= 1.0
            bust = conn.execute(
                "SELECT cache_bust_tokens FROM compactions WHERE event_kind = ?",
                (EVENT_CACHE_BUST,),
            ).fetchone()
            assert bust[0] > 0
            assert bust[0] == summary.cache_bust_tokens
        finally:
            conn.close()

        payload = history_compaction_payload(state_dir, "compact-test")
        assert payload["history_compaction_ran"] is True
        assert payload["history_cache_bust_tokens"] > 0
        assert "history_compaction_cost_usd" not in payload


def test_session_state_table_schema_and_round_trip():
    """session_state is created additively; load/save never raise."""
    with tempfile.TemporaryDirectory() as state_dir:
        fp, n = fingerprint_transcript([
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "yo"},
        ])
        until = time.time() + 90
        save_compaction_session_state(
            state_dir,
            "sess-state",
            fail_until=until,
            transcript_fp=fp,
            transcript_len=n,
        )
        conn = sqlite3.connect(f"{state_dir}/history_compaction.sqlite")
        try:
            cols = {
                row[1]
                for row in conn.execute("PRAGMA table_info(session_state)").fetchall()
            }
        finally:
            conn.close()
        for required in ("session_id", "fail_until", "transcript_fp", "transcript_len"):
            assert required in cols
        loaded = load_compaction_session_state(state_dir, "sess-state")
        assert loaded.fail_until == pytest.approx(until)
        assert loaded.transcript_fp == fp
        assert loaded.transcript_len == n

        save_compaction_session_state(state_dir, "sess-state", fail_until=0.0)
        loaded2 = load_compaction_session_state(state_dir, "sess-state")
        assert loaded2.fail_until == 0.0
        assert loaded2.transcript_fp == fp

        same_fp, same_n = fingerprint_transcript([
            {"role": "user", "content": "ab"},
            {"role": "assistant", "content": "cd"},
        ])
        assert same_fp == fp
        assert same_n == n
        grown_fp, grown_n = fingerprint_transcript([
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "yo"},
            {"role": "user", "content": "more"},
        ])
        assert grown_fp != fp
        assert grown_n == n + 1

        assert load_compaction_session_state("", "x").fail_until == 0.0
        save_compaction_session_state("", "x", fail_until=1.0)
        missing = load_compaction_session_state("/no/such/marionette-state", "x")
        assert missing.transcript_fp == ""
        assert missing.transcript_len == 0
