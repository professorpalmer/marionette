"""In-flight objective dedup guard (audit finding #2).

The "one objective -> one worker / disjoint file sets" rule used to live only in
the system prompt. These tests lock in the code-level enforcement that stops the
same objective from being dispatched to two concurrent workers, which is the
PATCH-DID-NOT-APPLY re-dispatch loop the durable memory flagged."""


from harness.config import HarnessConfig
from harness.conversation import ConversationalSession


def _session():
    cfg = HarnessConfig(driver="stub-oracle-v2")
    return ConversationalSession(cfg)


def test_claim_rejects_duplicate_until_released():
    """Regression: twin run_implement (cursor/external + local agentic) used to
    both dispatch because only the local path claimed. The shared claim must
    block the second path."""
    s = _session()
    goal = "Add a retry-with-backoff helper to net.py"
    assert s._claim_objective(goal) is True      # first claim wins
    assert s._claim_objective(goal) is False     # duplicate rejected while in flight
    s._release_objective(goal)
    assert s._claim_objective(goal) is True       # legitimately dispatchable again
