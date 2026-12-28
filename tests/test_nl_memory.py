"""Hermetic tests for the NL memory/wiki query synthesis core.

The model call is injected as a fake `complete`, so these tests run with NO
network and NO API keys, per AGENTS.md (intent/pure layer stays hermetic).
"""

from harness.nl_memory import (
    answer_from_memory,
)


ENTRIES = [
    {
        "title": "Driver decision",
        "body": "We decided the default driver should be the local adapter for deterministic evals.",
        "source": "wiki/decisions",
    },
    {
        "title": "Auth notes",
        "body": "Auth uses JWT tokens verified in middleware.",
        "source": "wiki/auth",
    },
    {
        "title": "Scoring",
        "body": "Scoring is deterministic, no LLM-as-judge.",
        "source": "wiki/scoring",
    },
]



def test_citations_map_back_to_right_entries():
    def fake_complete(prompt):
        # Cite entries 3 and 2, in that order, plus an out-of-range [9] that
        # must be dropped.
        return "Scoring is deterministic [3] and auth uses JWT [2] [9]."

    out = answer_from_memory("summarize", ENTRIES, complete=fake_complete)
    assert out["citations"] == [3, 2]
    assert out["used_entry_ids"] == ["Scoring", "Auth notes"]
