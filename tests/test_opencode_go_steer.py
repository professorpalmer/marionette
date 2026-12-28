"""OpenCode Go steer: publication must survive compaction vs stale checkpoints.

A live pentest-playbook session (2026-09-12) showed mid-turn steer as
``[error] The native transcript contains history absent from this runner``.
The steer receipt later reconciled; the follow-up send published. Disk had
already been compacted (``_compressed_summary``, generation 7) while SSE
checkpoints can still write a full pre-compact snapshot taken without
``_busy_meta``. OpenCode Go hits this constantly: huge reasoning transcripts
and advisor-``now`` auto-compact.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.sessions import (
    load_transcript,
    persist_live_transcript,
    save_transcript,
)

# A deadlock guard, not a speed limit. A 2 s budget failed once on a Windows
# runner (run 39596554873) where 120 probe loops and two full shards passed:
# fresh-file I/O there can stall for seconds.
_HANG_GUARD_SECONDS = 30


@pytest.fixture
def session(tmp_path, monkeypatch):
    monkeypatch.setattr("harness.conversation.prov.build_pilot", lambda *_: SimpleNamespace())
    for name in ("SkillStore", "RuleStore"):
        monkeypatch.setattr(
            "harness.conversation." + name,
            lambda *_a, **_k: SimpleNamespace(list=lambda *_: []),
        )
    monkeypatch.setattr(
        "harness.conversation.MemoryStore",
        lambda *_a, **_k: SimpleNamespace(render_block=lambda *_a, **_k: ""),
    )
    monkeypatch.setattr(
        "harness.conversation.WikiClient",
        lambda *_a, **_k: SimpleNamespace(configured=False),
    )
    monkeypatch.setattr("harness.plugin_registry.list_enabled_plugin_skills", lambda *_a, **_k: [])
    monkeypatch.setattr("harness.browser_auth.ensure_shared_browser_env", lambda: {})
    s = ConversationalSession(HarnessConfig(state_dir=str(tmp_path), repo="", swarm_adapter="demo"))
    s.harness_session_id = "opencode-steer"
    s.bind_prompt_queue(str(tmp_path), s.harness_session_id)
    return s


def _fat_opencode_history(session):
    """Reasoning-heavy Go turn: DeepSeek-shaped rows plus a live tail."""
    session._history.extend([
        {"role": "user", "content": "earlier input", "input_ids": ["seed-user"]},
        {
            "role": "assistant",
            "content": "",
            "reasoning_content": "opaque reasoning " * 40,
            "tool_calls": [{
                "id": "call_00_SI8alDtCgQfC1ICJTAd92436",
                "type": "function",
                "function": {"name": "read_file", "arguments": "{}"},
            }],
        },
        {
            "role": "tool",
            "tool_call_id": "call_00_SI8alDtCgQfC1ICJTAd92436",
            "content": "tool result",
        },
        {
            "role": "assistant",
            "content": "Shipped. But you should know how it landed.",
            "reasoning_content": "final reasoning",
        },
    ])


def _compact_runner(session):
    sysmsg = session._history[0]
    tail = [m for m in session._history[1:] if not m.get("_compressed_summary")][-2:]
    session._history[:] = [
        sysmsg,
        {
            "role": "user",
            "content": "[Earlier conversation summarized to fit context]",
            "_compressed_summary": True,
        },
        *tail,
    ]



def test_steer_inject_syncs_disk_after_in_memory_compact(session):
    """Screenshot path on 476: compact in memory, then steer, no extra persist."""
    _fat_opencode_history(session)
    save_transcript(session.state_dir, session.harness_session_id, session.export_transcript_data())
    _compact_runner(session)
    session.enqueue_steer("why are these failing? we need to understand why. is it opencode go issue?")
    events = list(session._check_and_inject_steer())
    assert [e.kind for e in events] == ["steer"]
    assert all(r["status"] == "injected" for r in session.input_receipts())
    disk = load_transcript(session.state_dir, session.harness_session_id)
    assert disk["history"][0].get("_compressed_summary") is True
    assert "is it opencode go issue" in disk["history"][-1]["content"]



def test_fat_go_persist_then_list_does_not_kill_live_publish(session):
    """Session 574a8561f4f0: one long Go thread, not every send.

    persist_live_transcript writes the new input_id before publish_injected.
    Hydrate list() used to reconcile that same-instance delivering row and
    the next publish raised ``Input has no current delivery attempt.``
    Other sends on the same session that won the race stayed fine.
    """
    from harness.input_receipts import publish_session_injected, session_input_store

    _fat_opencode_history(session)
    save_transcript(session.state_dir, session.harness_session_id, session.export_transcript_data())
    store = session_input_store(session)
    row = store.admit(
        "no I will handle the fixes separately go ahead and do the next audit "
        "of the harness looking for improvements optimizations bugs breaks Etc "
        "as we wereuse the open router deepseek V 4.1"
    )
    store.prepare_delivery(row["id"])
    session._history.append({
        "role": "user",
        "content": row["original_text"],
        "input_id": row["id"],
    })
    persist_live_transcript(session, session.state_dir, session.harness_session_id)
    listed = next(r for r in store.list() if r["id"] == row["id"])
    assert listed["status"] == "delivering"
    publish_session_injected(session, [row["id"]])
    published = next(r for r in store.list() if r["id"] == row["id"])
    assert published["status"] == "injected"
    assert published.get("reason") != "exact_native_input_id_reconciled"
