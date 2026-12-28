"""The current-run evidence contract that replaced the prose-only boundary.

Prose ("trust only this job") is unfalsifiable; these tests pin the facts a
reader can check instead: which build ran, which subject it read, what it
returned, how much of that traces back to THIS job, which acceptance criteria
are settled, and which optional prerequisites went unproven.

Two rules are easy to regress and are asserted head-on:

* provenance never launders itself — normalization stamps run identity and the
  evidence locus but leaves parent attribution alone, so ``0/M`` stays ``0/M``;
* an unavailable optional prerequisite is a readiness gap with a remedy, never
  a finding, risk, or harness defect.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from harness.pilot import PilotAction
from harness.repo_resolve import resolve_effective_repo
from harness.send_loop_dispatch import dispatch_swarm_action
from harness.swarm_run_facts import (
    CLASSIFICATION_POLICY,
    NOT_VERIFIED,
    VERIFIED,
    build_swarm_run_facts,
    clear_probe_cache,
    evaluate_acceptance_criteria,
    first_evidence_locus,
    normalize_execution_refs,
)

CURRENT_JOB = "job-current"

_EXPLICIT_SUBJECT_REPO = "/repo/subject"
_RESOLVED_SUBJECT_REPO = resolve_effective_repo(_EXPLICIT_SUBJECT_REPO)


@pytest.fixture(autouse=True)
def _fresh_probe_cache():
    clear_probe_cache()
    yield
    clear_probe_cache()


@pytest.fixture
def stub_probe(monkeypatch):
    """Deterministic environment payload; tests opt into the shape they need."""
    def _install(**overrides):
        payload = {
            "tool_paths": {"pyright": "~/n/pyright", "tsc": "~/n/tsc"},
            "browser_path": "/Applications/Chrome",
            "puppetmaster_version": "1.21.5",
            "mcp_server_names": ["discord-mcp", "puppetmaster"],
        }
        payload.update(overrides)
        monkeypatch.setattr(
            "harness.environment_fingerprint.compute_environment_fingerprint",
            lambda cwd, strict=True: (dict(payload), ""),
        )
        return payload
    return _install


def _facts(stub_probe, **kwargs):
    stub_probe()
    defaults = dict(
        job_id=CURRENT_JOB,
        subject_cwd="/subject/marionette",
        state_root="/state/root",
        artifacts=[],
        acceptance_criteria=[],
    )
    defaults.update(kwargs)
    return build_swarm_run_facts(**defaults)


class TestEvidenceLocus:

    def test_locus_is_empty_without_a_path_reference(self):
        assert first_evidence_locus({"headline": "the audit went well"}) == ""


class TestAcceptanceCriteria:
    """Only an artifact ATTRIBUTED to this job may settle a criterion.

    "It came back in this batch" is not evidence that this run produced it, so
    the citing row must carry ``execution_ref.job_id == job_id``. Without that
    rule a recycled or unattributed artifact could mark a criterion verified —
    exactly the laundering the provenance counters exist to prevent.
    """

    @pytest.mark.parametrize(
        ("criterion", "artifact"),
        [
            pytest.param(
                "tsc passes",
                {
                    "type": "finding",
                    "acceptance_criteria": ["tsc passes"],
                    "execution_ref": {"job_id": CURRENT_JOB},
                },
                id="string_citation_without_locus",
            ),
            pytest.param(
                "pyright is clean",
                {
                    "type": "verification",
                    "acceptance_criteria": [{
                        "criterion": "pyright is clean",
                        "status": "passed",
                        "evidence": "datetime.utcnow",
                    }],
                    "execution_ref": {"job_id": CURRENT_JOB},
                },
                id="malformed_non_path_evidence",
            ),
            pytest.param(
                "tsc passes",
                {
                    "type": "verification",
                    "acceptance_criteria": [{
                        "criterion": "tsc passes",
                        "status": "unknown",
                        "evidence": "not_reported",
                    }],
                    "execution_ref": {"job_id": CURRENT_JOB},
                },
                id="unknown_status_dict",
            ),
            pytest.param(
                "pyright is clean",
                {
                    "type": "verification",
                    "acceptance_criteria": [{
                        "criterion": "pyright is clean",
                        "status": "failed",
                        "evidence": "harness/a.py:1",
                    }],
                    "execution_ref": {"job_id": CURRENT_JOB},
                },
                id="failed_status_dict",
            ),
            pytest.param(
                "pyright is clean",
                {
                    "type": "verification",
                    "acceptance_criteria": [{"status": "passed", "evidence": "x"}],
                    "execution_ref": {"job_id": CURRENT_JOB},
                },
                id="malformed_dict",
            ),
            pytest.param(
                "tsc passes",
                {
                    "type": "finding",
                    "acceptance_criteria": [{
                        "criterion": "tsc passes",
                        "status": "passed",
                        "evidence": "harness/a.py:1",
                    }],
                    "execution_ref": {"job_id": "job-older"},
                },
                id="foreign_job_structured_record",
            ),
            pytest.param(
                "pyright is clean",
                {
                    "type": "verification",
                    "body": "Pyright is clean across the package.",
                    "execution_ref": {"job_id": CURRENT_JOB},
                },
                id="current_prose_without_explicit_mapping",
            ),
            pytest.param(
                "tsc passes",
                {
                    "type": "finding",
                    "acceptance_criteria": ["tsc passes"],
                    "execution_ref": {"job_id": "job-older"},
                },
                id="foreign_structural_citation",
            ),
            pytest.param(
                "tsc passes",
                {
                    "type": "verification",
                    "headline": "checked harness/a.py:1",
                    "acceptance_criteria": [
                        {
                            "criterion": "tsc passes",
                            "status": "unknown",
                            "evidence": "not_reported",
                        },
                        "tsc passes",
                    ],
                    "execution_ref": {"job_id": CURRENT_JOB},
                },
                id="mixed_string_and_unknown_structured_record",
            ),
            pytest.param(
                "pyright is clean",
                {
                    "type": "verification",
                    "headline": "checked harness/a.py:1",
                    "acceptance_criteria": [
                        {
                            "criterion": "pyright is clean",
                            "status": "failed",
                            "evidence": "harness/a.py:1",
                        },
                        "pyright is clean",
                    ],
                    "execution_ref": {"job_id": CURRENT_JOB},
                },
                id="mixed_string_and_failed_structured_record",
            ),
        ],
    )
    def test_citation_that_proves_nothing_stays_not_verified(self, criterion, artifact):
        facts = evaluate_acceptance_criteria([criterion], [artifact], CURRENT_JOB)
        assert facts[0].status == NOT_VERIFIED


def _honest_provenance(**overrides):
    stamp = {
        "adapter": "agentic",
        "model": "anthropic/claude-sonnet",
        "usage_known": False,
        "cost_known": False,
    }
    stamp.update(overrides)
    return stamp


class TestProvenanceSelfReportCriteria:
    """Model-id / execution_provenance rows settle from stamps, not citations.

    The anti-false-green citation rule still owns check criteria (pyright,
    tsc). This class pins the narrow second path: already-stamped
    ``execution_provenance`` on current-job non-routing artifacts.
    """

    _CRITERION = (
        "Every non-routing artifact carries full provenance "
        "(model id, usage_known:false, cost_known:false — no fake zeros)"
    )

    def _row(self, **overrides):
        row = {
            "type": "finding",
            "headline": "something else entirely",
            "execution_ref": {"job_id": CURRENT_JOB},
            "execution_provenance": _honest_provenance(),
        }
        row.update(overrides)
        return row

    def test_missing_known_flags_stays_not_verified(self):
        facts = evaluate_acceptance_criteria(
            [self._CRITERION],
            [self._row(execution_provenance={
                "model": "anthropic/claude-sonnet",
            })],
            CURRENT_JOB,
        )
        assert facts[0].status == NOT_VERIFIED

    def test_copied_spend_zeros_stay_not_verified(self):
        facts = evaluate_acceptance_criteria(
            [self._CRITERION],
            [self._row(execution_provenance=_honest_provenance(
                tokens=0, est_cost_usd=0.0,
            ))],
            CURRENT_JOB,
        )
        assert facts[0].status == NOT_VERIFIED

    @pytest.mark.parametrize(
        "criterion",
        [
            "state your model",
            "state the model identifier on each finding",
            "every artifact carries full provenance",
            "all artifacts report their model",
            "each finding is stamped with provenance",
            "no invented zeros on child artifacts",
            "usage known and cost known on every row",
        ],
        ids=[
            "state_your_model",
            "model_identifier",
            "every_artifact_provenance",
            "all_artifacts_model",
            "each_finding_stamped",
            "no_invented_zeros",
            "usage_known_words",
        ],
    )
    def test_alternate_wordings_still_settle_from_stamps(self, criterion):
        facts = evaluate_acceptance_criteria(
            [criterion],
            [self._row()],
            CURRENT_JOB,
        )
        assert facts[0].status == VERIFIED
        assert "stamped execution_provenance" in facts[0].basis


class TestRunFacts:

    def test_probe_failure_degrades_to_not_verified(self, monkeypatch):
        monkeypatch.setattr(
            "harness.environment_fingerprint.compute_environment_fingerprint",
            lambda cwd, strict=True: (None, "environment_probe_failed:OSError"),
        )
        facts = build_swarm_run_facts(
            job_id=CURRENT_JOB, subject_cwd="/subject", artifacts=[],
        )
        assert facts.probe_error == "environment_probe_failed:OSError"
        assert {fact.status for fact in facts.readiness} == {NOT_VERIFIED}
        assert all(fact.remedy for fact in facts.readiness)


class TestOptionalReadiness:

    def test_disabled_browser_loopback_is_policy(self, monkeypatch, stub_probe):
        monkeypatch.delenv("HARNESS_ALLOW_PRIVATE_URLS", raising=False)
        monkeypatch.setenv("HARNESS_BROWSER_ALLOW_LOOPBACK", "0")
        facts = _facts(stub_probe)
        policy = {fact.name: fact for fact in facts.readiness}["browser_localhost_policy"]
        assert policy.classification == CLASSIFICATION_POLICY
        assert policy.status == NOT_VERIFIED
        assert policy.remedy

    def test_enabled_private_url_policy_is_verified(self, monkeypatch, stub_probe):
        monkeypatch.setenv("HARNESS_ALLOW_PRIVATE_URLS", "1")
        facts = _facts(stub_probe)
        policy = {fact.name: fact for fact in facts.readiness}["browser_localhost_policy"]
        assert policy.status == VERIFIED
        assert policy.classification == CLASSIFICATION_POLICY



class TestSynchronousBoundary:
    """The digest the pilot receives when a swarm runs inline."""

    def _dispatch(self, monkeypatch, artifacts, criteria=None):
        import harness.send_loop_dispatch as dispatch

        result = SimpleNamespace(
            job_id=CURRENT_JOB,
            adapter="agentic",
            mode="swarm",
            num_artifacts=len(artifacts),
            artifact_types=sorted({a["type"] for a in artifacts}),
            artifacts=artifacts,
            auth_failure="",
            summary="done",
        )
        monkeypatch.delenv("HARNESS_ALLOW_DEMO_SWARM", raising=False)
        monkeypatch.setattr(dispatch, "_non_git_workspace_error", lambda *_a, **_k: None)
        monkeypatch.setattr(
            dispatch, "stream_swarm",
            lambda session, intent, q, *_a: q.put(("done", result)),
        )
        session = SimpleNamespace(
            config=SimpleNamespace(repo=_EXPLICIT_SUBJECT_REPO),
            state_dir="/state/root",
            _session_job_ids=[],
            _register_local_job=MagicMock(),
            _finish_local_job=MagicMock(),
            _append_action_result=MagicMock(),
            _display_transcript=[],
        )
        list(dispatch_swarm_action(
            session,
            PilotAction(
                kind="run_swarm", goal="audit routing",
                acceptance_criteria=list(criteria or []),
                arguments={},
            ),
            "a-1", True,
            counters={"swarms": 0, "demo_swarms": 0},
            turn_findings=[],
        ))
        return session._append_action_result.call_args.args[2]

    def test_a_real_bridge_result_reports_full_provenance(
        self, monkeypatch, stub_probe,
    ):
        """The regression this closes: a genuine fresh run reading as 0/N.

        These rows are shaped by ``pmharness.bridge._compact_artifact``, which
        now carries the Artifact's own job/task ids. Before that, compaction
        dropped ``execution_ref`` and every real swarm reported zero direct
        provenance for work it had just performed.
        """
        stub_probe()
        text = self._dispatch(monkeypatch, [
            {
                "type": "finding",
                "headline": "harness/router.py:88 drops the rejected alternative",
                "body": "The receipt is written after the alternatives are discarded.",
                "id": "artifact-1",
                "job_id": CURRENT_JOB,
                "task_id": "task-1",
                "evidence": ["harness/router.py:88"],
                "execution_ref": {"job_id": CURRENT_JOB, "task_id": "task-1"},
            },
            {
                "type": "risk",
                "headline": "harness/cost.py:12 bills cached tokens at full price",
                "id": "artifact-2",
                "job_id": CURRENT_JOB,
                "task_id": "task-1",
                "evidence": ["harness/cost.py:12"],
                "execution_ref": {"job_id": CURRENT_JOB, "task_id": "task-1"},
            },
        ])
        assert "Direct execution provenance: 2/2 non-routing artifacts." in text
        assert "provenance=" not in text
        assert "provenance=unstamped" not in text


class TestDuplicateContradictoryAndBoundedEvidence:

    def test_cross_artifact_contradiction_fails_closed(self):
        facts = evaluate_acceptance_criteria(
            ["tsc passes"],
            [
                {
                    "type": "verification",
                    "headline": "checked harness/a.py:1",
                    "acceptance_criteria": [{
                        "criterion": "tsc passes",
                        "status": "passed",
                        "evidence": "harness/a.py:1",
                    }],
                    "execution_ref": {"job_id": CURRENT_JOB},
                },
                {
                    "type": "verification",
                    "headline": "checked harness/b.py:1",
                    "acceptance_criteria": [{
                        "criterion": "tsc passes",
                        "status": "failed",
                        "evidence": "harness/b.py:1",
                    }],
                    "execution_ref": {"job_id": CURRENT_JOB},
                },
            ],
            CURRENT_JOB,
        )
        assert facts[0].status == NOT_VERIFIED
        assert "contradictory" in facts[0].basis

    def test_hermetic_probe_to_artifact_path(self, stub_probe, tmp_path):
        """Environment probe output must land via the production boundary helper."""
        from harness.conversation_jobs import _background_evidence_boundary

        subject = tmp_path / "subject"
        subject.mkdir()
        stub_probe(
            tool_paths={"pyright": str(subject / "pyright"), "tsc": ""},
            browser_path="",
            puppetmaster_version="9.9.9",
            mcp_server_names=["hermetic-probe"],
        )
        session = SimpleNamespace(
            state_dir=str(tmp_path / "state"),
            config=SimpleNamespace(repo=str(subject)),
        )
        artifacts = [{
            "type": "verification",
            "headline": "checked harness/a.py:1",
            "acceptance_criteria": [{
                "criterion": "pyright is clean",
                "status": "passed",
                "evidence": "harness/a.py:1",
            }],
            "execution_ref": {"job_id": CURRENT_JOB},
            "job_id": CURRENT_JOB,
        }]
        res_job = {
            "status": "completed",
            "acceptance_criteria": ["pyright is clean"],
            "artifacts": artifacts,
        }
        stamped = {
            "cwd": str(subject),
            "status": "completed",
            "acceptance_criteria": ["pyright is clean"],
            "artifacts": artifacts,
        }
        text = _background_evidence_boundary(session, CURRENT_JOB, res_job, stamped)
        assert "9.9.9" in text
        assert "hermetic-probe" in text
        assert CURRENT_JOB in text
        assert "pyright is clean" in text
        # Direct builder still agrees with the boundary for the same inputs.
        facts = build_swarm_run_facts(
            job_id=CURRENT_JOB,
            subject_cwd=str(subject),
            state_root=str(tmp_path / "state"),
            artifacts=normalize_execution_refs(artifacts, CURRENT_JOB),
            acceptance_criteria=["pyright is clean"],
        )
        payload = facts.as_dict()
        assert payload["puppetmaster_version"] == "9.9.9"
        assert any(c["status"] == VERIFIED for c in payload["criteria"])
        by_name = {r["name"]: r for r in payload["readiness"]}
        assert by_name["pyright"]["status"] == VERIFIED
        assert by_name["tsc"]["status"] == NOT_VERIFIED
