"""Compaction must preserve an artifact's attribution, not just its prose.

``_compact_artifact`` shrinks a Puppetmaster ``Artifact`` so a follow-up driver
turn stays cheap. When it dropped identity along with the bulk, every surfaced
row arrived with no ``execution_ref`` — and the downstream provenance counter
honestly reported ``0/N`` for a run that had in fact produced all N. The fix is
to carry the identity the ``Artifact`` already knows (id, job_id, task_id,
evidence loci, explicit criteria, sanitized execution provenance) and nothing
else: no fabricated spend, no copied payload bulk.
"""

from __future__ import annotations

from pmharness.bridge import (
    _compact_artifact,
)

JOB = "job-abc123"
TASK = "task-def456"


class _Artifact:
    """The subset of puppetmaster.models.Artifact that compaction reads."""

    def __init__(
        self,
        type="finding",
        payload=None,
        *,
        job_id=JOB,
        task_id=TASK,
        id="artifact-1",
        evidence=None,
        confidence=0.8,
    ):
        self.type = type
        self.payload = payload if payload is not None else {"claim": "a real finding"}
        self.job_id = job_id
        self.task_id = task_id
        self.id = id
        self.evidence = (
            ["harness/router.py:88"] if evidence is None else list(evidence)
        )
        self.confidence = confidence


class TestIdentityIsPreserved:
    def test_job_and_task_ids_travel(self):
        compact = _compact_artifact(_Artifact())
        assert compact["id"] == "artifact-1"
        assert compact["job_id"] == JOB
        assert compact["task_id"] == TASK


class TestAcceptanceCriteria:

    def test_structured_passed_status_dict_travels(self):
        compact = _compact_artifact(_Artifact(payload={
            "claim": "pyright run is clean",
            "acceptance_criteria": [{
                "criterion": "pyright is clean",
                "status": "passed",
                "evidence": "harness/a.py:1",
            }],
        }))
        row = compact["acceptance_criteria"][0]
        assert isinstance(row, dict)
        assert row["status"] == "passed"
        assert row["evidence"] == "harness/a.py:1"

    def test_malformed_dict_rows_are_omitted(self):
        compact = _compact_artifact(_Artifact(payload={
            "claim": "c",
            "acceptance_criteria": [
                {"status": "passed", "evidence": "harness/a.py:1"},
                "pyright is clean",
            ],
        }))
        assert compact["acceptance_criteria"] == ["pyright is clean"]


class TestSanitizedExecutionProvenance:
    def test_only_identity_and_known_status_fields_survive(self):
        compact = _compact_artifact(_Artifact(payload={
            "claim": "a real finding",
            "execution_provenance": {
                "adapter": "agentic",
                "model": "anthropic/claude-sonnet",
                "adapter_model_name": "claude-sonnet",
                "router_model_id": "agentic/anthropic/claude-sonnet",
                "usage_known": True,
                "cost_known": False,
                # Everything below is spend / bulk and must not be copied.
                "tokens": 12345,
                "est_cost_usd": 4.21,
                "api_key": "sk-live-secret",
                "raw_response": {"choices": [{"text": "x" * 10000}]},
            },
        }))
        assert compact["execution_provenance"] == {
            "adapter": "agentic",
            "model": "anthropic/claude-sonnet",
            "adapter_model_name": "claude-sonnet",
            "router_model_id": "agentic/anthropic/claude-sonnet",
            "usage_known": True,
            "cost_known": False,
        }
