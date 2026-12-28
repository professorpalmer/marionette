"""format_artifacts must forward ROUTING pin attribution fields to the GUI."""

from types import SimpleNamespace

from harness.state import DurableState



def _verification_artifact(**payload):
    return SimpleNamespace(
        id="verify-1",
        type="verification",
        confidence=1.0,
        created_by="worker",
        task_id="task-1",
        payload=payload,
    )



def test_format_failed_verification_projects_bounded_redacted_source_reason():
    ds = DurableState.__new__(DurableState)
    out = ds.format_artifacts([
        _verification_artifact(
            result="failed",
            failure="codex_turn_failed",
            turn_failure_message="Spend cap reached token=super-secret-value " + ("x" * 600),
            message="lower-priority message",
            stderr="lower-priority stderr",
        ),
    ])

    row = out[0]
    assert row["failure"] == "codex_turn_failed"
    assert row["detail"].startswith("Spend cap reached token=REDACTED")
    assert "super-secret-value" not in row["detail"]
    assert "lower-priority" not in row["detail"]
    assert len(row["detail"]) == 500
