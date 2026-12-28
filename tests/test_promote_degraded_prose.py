"""A swarm whose worker analyzed in PROSE (no submit_findings) must still surface
that analysis. The agentic adapter parks degraded final_text in a VERIFICATION
artifact's stdout; without promotion the pilot digest hides it as plumbing and
the swarm reads as 'completed without structured findings' despite real work.
"""




def test_no_model_goal_echo_not_promoted_or_completed():
    """Provider routing failures must not masquerade as findings or clean completion."""
    from pmharness.bridge import (
        _analysis_bridge_status,
        _is_meta_degrade_artifact,
        _promote_degraded_prose,
    )

    goal = (
        "Review harness/browser.py for macOS Chrome path probing gaps and report "
        "FINDING: missing Application paths."
    )
    compact = [{
        "type": "verification",
        "headline": goal[:240],
        "body": goal,
        "empty_headline": False,
        "failure": "no_model",
    }]
    assert _is_meta_degrade_artifact(compact[0])
    out = _promote_degraded_prose(compact)
    assert not any(a.get("type") == "finding" for a in out)
    status, summary = _analysis_bridge_status(
        compact, job_status="completed", summary=goal[:120],
    )
    assert status == "failed"
    assert "no structured findings" in summary.lower()
    assert "completed" not in summary.lower()
    assert "0 findings" not in summary.lower()
    assert "without structured findings" not in summary.lower()
