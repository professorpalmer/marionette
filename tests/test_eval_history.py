"""Tests for the persistent eval history (harness/eval_history.py)."""

from harness.eval_history import (
    record_eval_results,
    summarize_eval_history,
)


def _results(passed=True, failed=1):
    rows = [
        {"id": "check-pass", "phase": "post", "passed": True, "on_fail": "warn"},
    ]
    for i in range(failed):
        rows.append(
            {"id": f"check-fail-{i}", "phase": "post", "passed": False, "on_fail": "failed"}
        )
    return rows



def test_session_scoping(tmp_path):
    state = str(tmp_path)
    record_eval_results(state, "job_a", "declarative_check", _results(failed=1))
    record_eval_results(state, "job_b", "declarative_check", _results(failed=0))
    recorded_a, failed_a = summarize_eval_history(state, "job_a")
    assert (recorded_a, failed_a) == (2, 1)
    recorded_all, failed_all = summarize_eval_history(state)
    assert (recorded_all, failed_all) == (3, 1)



def test_rows_without_id_are_skipped(tmp_path):
    state = str(tmp_path)
    record_eval_results(
        state, "job_1", "declarative_check",
        [{"passed": False}, {"id": "", "passed": False}, "not a dict"],
    )
    assert summarize_eval_history(state) == (0, 0)
