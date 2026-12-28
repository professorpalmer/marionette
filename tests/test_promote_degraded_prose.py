"""A swarm whose worker analyzed in PROSE (no submit_findings) must still surface
that analysis. The agentic adapter parks degraded final_text in a VERIFICATION
artifact's stdout; without promotion the pilot digest hides it as plumbing and
the swarm reads as 'completed without structured findings' despite real work.
"""
import pytest
from pmharness.bridge import (
    _compact_artifact,
    _promote_degraded_prose,
    rescue_analysis_compact,
)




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


class _Artifact:
    def __init__(self, type, payload, confidence=None):
        self.type = type
        self.payload = payload
        self.confidence = confidence


@pytest.mark.parametrize(
    "build",
    [
        pytest.param(
            lambda: [
                {"type": "finding", "headline": "real finding", "empty_headline": False},
                {"type": "verification", "headline": "some long verification prose here that is over forty chars", "empty_headline": False},
            ],
            id="hand_dict",
        ),
        pytest.param(
            lambda: [
                _compact_artifact(_Artifact("finding", {"claim": "a real structured finding"})),
                _compact_artifact(_Artifact("verification", {"stdout": "Y" * 2000})),
            ],
            id="compact_artifact_long_body",
        ),
    ],
)
def test_real_finding_blocks_promotion(build):
    out = _promote_degraded_prose(build())
    # Exactly the one real finding; the verification prose is NOT promoted.
    assert sum(1 for a in out if a.get("type") == "finding") == 1
