"""The savings summary aggregates in SQLite with the same results as before."""
from __future__ import annotations

import sqlite3

from harness.tool_output_savings import DB_FILENAME, ToolOutputSavingsLedger



def test_legacy_ledger_without_job_id_still_opens_and_gets_the_index(tmp_path):
    conn = sqlite3.connect(tmp_path / DB_FILENAME)
    conn.execute("CREATE TABLE tool_output_savings (id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, session_id TEXT NOT NULL, tool_call_id TEXT NOT NULL, original_chars INTEGER NOT NULL, compact_chars INTEGER NOT NULL, tokens_saved INTEGER NOT NULL, reason TEXT NOT NULL DEFAULT '', UNIQUE(session_id, tool_call_id))")
    conn.execute("INSERT INTO tool_output_savings (ts, session_id, tool_call_id, original_chars, compact_chars, tokens_saved, reason) VALUES (1, 's', 'c', 100, 40, 15, 'spill')")
    conn.commit()
    conn.close()
    got = ToolOutputSavingsLedger(str(tmp_path)).summarize()
    assert (got.tokens_saved, got.chars_saved, got.record_count) == (15, 60, 1)
    names = {r[0] for r in sqlite3.connect(tmp_path / DB_FILENAME).execute("SELECT name FROM sqlite_master WHERE type='index'")}
    assert "idx_tool_output_savings_job" in names
