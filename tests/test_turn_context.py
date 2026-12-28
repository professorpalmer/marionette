"""Tests for the turn-context journal (harness/turn_context.py)."""
import json

from harness.turn_context import (
    context_at,
    record_turn_context,
)


def test_record_and_read_back_across_turns(tmp_path):
    state = str(tmp_path)
    for turn in (1, 2, 3):
        record_turn_context(state, "s1", turn, repo=str(tmp_path))

    for turn in (1, 2, 3):
        record = context_at(state, "s1", turn)
        assert record is not None
        assert record["turn"] == turn
        assert record["session_id"] == "s1"
        assert "env" in record and "check_specs_hash" in record



def test_check_specs_hash_changes_with_specs(tmp_path):
    repo = tmp_path / "repo"
    checks_dir = repo / ".marionette" / "checks"
    checks_dir.mkdir(parents=True)
    state = str(tmp_path / "state")

    record_turn_context(state, "s1", 1, repo=str(repo))
    empty_hash = context_at(state, "s1", 1)["check_specs_hash"]
    assert empty_hash == ""

    (checks_dir / "c.json").write_text(
        json.dumps({"post": [{"id": "f", "kind": "file", "path": "x.txt", "exists": True}]}),
        encoding="utf-8",
    )
    record_turn_context(state, "s1", 2, repo=str(repo))
    populated = context_at(state, "s1", 2)
    assert populated["check_specs_hash"] != ""
    assert populated["check_spec_count"] == 1
