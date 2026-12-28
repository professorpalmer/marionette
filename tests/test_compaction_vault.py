from __future__ import annotations

from harness.compaction_vault import (
    VAULT_HEADING,
    build_turn_vault_cite,
    index_elided_messages,
    retrieve_vault_result,
)



def test_vault_retrieve_is_session_scoped(tmp_path):
    index_elided_messages(
        str(tmp_path),
        "sess-a",
        [{"role": "user", "content": "never write to production.db"}],
    )
    index_elided_messages(
        str(tmp_path),
        "sess-b",
        [{"role": "user", "content": "omega-cache-token-9f3a"}],
    )
    hits = retrieve_vault_result(
        str(tmp_path),
        "sess-a",
        "What early write constraint was set for the database files?",
    )["hits"]
    assert any("production.db" in hit for hit in hits)
    assert not any("omega-cache-token-9f3a" in hit for hit in hits)



def test_vault_redacts_secrets(tmp_path):
    index_elided_messages(
        str(tmp_path),
        "sess-secret",
        [{"role": "tool", "content": "failed with token sk-abcdefghijklmnopqrstuvwx"}],
    )
    hits = retrieve_vault_result(
        str(tmp_path),
        "sess-secret",
        "What token failed?",
    )["hits"]
    blob = "\n".join(hits)
    assert "sk-abcdefghijklmnopqrstuvwx" not in blob


def test_vault_rae_no_overlap_empty_query_and_overlapping_cite(tmp_path):
    """Fail-closed retrieve: inject only when topic tokens overlap."""
    buried = [
        {
            "role": "user",
            "content": (
                "please keep this docs only: ship the canary to the spare "
                "region before Friday."
            ),
        },
        {"role": "assistant", "content": "Noted the ship plan."},
    ]
    index_elided_messages(str(tmp_path), "sess-rae", buried)

    miss = build_turn_vault_cite(
        str(tmp_path),
        "sess-rae",
        "please keep the changelog warmer",
    )
    assert miss["route"] == "empty"
    assert miss["snippets"] == []
    assert miss["section"] == ""

    empty_q = build_turn_vault_cite(str(tmp_path), "sess-rae", "")
    assert empty_q["route"] == "empty"
    assert empty_q["snippets"] == []
    assert empty_q["section"] == ""
    empty_retrieve = retrieve_vault_result(str(tmp_path), "sess-rae", "")
    assert empty_retrieve["route"] == "empty"
    assert empty_retrieve["hits"] == []

    hit = build_turn_vault_cite(
        str(tmp_path),
        "sess-rae",
        "Where does the canary ship before Friday?",
    )
    assert hit["route"] == "fts"
    assert any("spare region" in snippet.lower() for snippet in hit["snippets"])
    assert VAULT_HEADING in hit["section"]


def test_vault_recap_without_plan_hits_stays_empty(tmp_path):
    """Recap does not fall through to FTS when no plan chunk exists."""
    index_elided_messages(
        str(tmp_path),
        "sess-noplan",
        [{
            "role": "tool",
            "content": (
                "We decided earlier to keep omega-cache-token-9f3a "
                "in the measurement log."
            ),
        }],
    )
    recap = retrieve_vault_result(
        str(tmp_path),
        "sess-noplan",
        "Remind me what we decided earlier.",
    )
    assert recap["route"] == "empty"
    assert recap["hits"] == []
