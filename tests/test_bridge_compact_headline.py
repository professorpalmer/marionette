"""_compact_artifact must NEVER surface a real finding as an empty headline.

Regression for a real defect: a full 5-worker audit swarm returned empty-headline
artifacts ("Agentic worker completed without structured findings") despite 8.4M
tokens of real work. The cause: _compact_artifact derived the headline ONLY from
a narrow set of payload keys (claim/decision/risk/check/summary/change). Workers
that emitted their analysis under a different key (report, message, text, note,
mitigation, why, result, observation, ...) had their headline collapse to '' and
the finding was dropped.

The fix broadens headline extraction to those keys, then falls back to the first
non-empty string value in the payload, and only labels by type when the payload
is genuinely empty of usable text. This exercises _compact_artifact directly on
artifact-shaped objects -- pure/hermetic, no Puppetmaster import.
"""


from pmharness.bridge import _compact_artifact


class _FakeArtifact:
    def __init__(self, type_="finding", payload=None, confidence=None):
        self.type = type_
        self.payload = payload or {}
        self.confidence = confidence



def test_empty_unstructured_prefers_stdout_over_plumbing_summary():
    """Plumbing summary must not hide parked stdout analysis from promote."""
    from pmharness.bridge import _promote_degraded_prose

    analysis = (
        "harness/worker.py:483 coerce_unlabeled_analysis_prose wraps unlabeled "
        "substantive prose as FINDING so Mode-Scoped audits stop failing empty."
    )
    a = _FakeArtifact(
        type_="verification",
        payload={
            "summary": "Agentic worker completed without structured findings",
            "stdout": analysis,
            "failure": "empty_or_unstructured_agentic_result",
        },
    )
    c = _compact_artifact(a)
    assert "without structured findings" not in (c.get("headline") or "").lower()
    assert "harness/worker.py:483" in (c.get("body") or c.get("headline") or "")
    out = _promote_degraded_prose([c])
    findings = [row for row in out if row.get("type") == "finding"]
    assert findings, "stdout analysis behind plumbing summary must promote"
    assert "harness/worker.py:483" in findings[0]["body"]
    assert findings[0]["body"].startswith("FINDING: ")
