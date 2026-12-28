from __future__ import annotations

from types import SimpleNamespace

from harness.goal_mode import (
    maybe_enqueue_session_goal_continuation,
)
from harness.session_goal import SessionGoal
from harness.swarm_run_facts import VERIFIED, CriterionEvidence, CriterionFact, SwarmRunFacts


def _facts(*criteria: CriterionFact) -> SwarmRunFacts:
    return SwarmRunFacts(
        job_id="job_test",
        job_status="complete",
        subject_cwd="/tmp/repo",
        state_root="/tmp/state",
        marionette_version="0.9.400",
        puppetmaster_version="1.22.43",
        artifact_total=1,
        artifact_type_counts={"finding": 1},
        non_routing_total=1,
        direct_provenance_total=1,
        criteria=criteria,
    )


def _criterion(text: str, status: str) -> CriterionFact:
    return CriterionFact(text=text, status=status, basis="test", evidence=CriterionEvidence.FAILED)



def test_maybe_enqueue_verified_criteria_does_not_enqueue():
    session = SimpleNamespace(
        config=SimpleNamespace(goal_auto_continue=True),
        _session_goal=SessionGoal().set("Ship it"),
        _turn_swarm_facts=[_facts(_criterion("tests", VERIFIED))],
        enqueued=0,
    )

    def _enqueue():
        session.enqueued += 1
        return {}

    session.enqueue_goal_continuation = _enqueue
    maybe_enqueue_session_goal_continuation(session, gate_blocks_idle=False)
    assert session.enqueued == 0
