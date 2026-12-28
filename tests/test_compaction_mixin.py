"""CompactionContextMixin watermark and fence behavior."""

from harness.compaction_mixin import (
    CompactionContextMixin,
    REASON_WATERMARK_FENCE,
)
from harness.config import HarnessConfig
from harness.conversation import ConversationalSession


class _WatermarkHost(CompactionContextMixin):
    """Minimal host: mixin defines no __init__, so tests supply _history."""

    def __init__(self):
        self._history = [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "one"},
            {"role": "assistant", "content": "two"},
            {"role": "user", "content": "three"},
        ]
        self.state_dir = ""
        self.harness_session_id = "sess-physical-must-not-leak"
        self.conversation_key = "lineage-ROOT-1"


def test_get_active_message_watermark_is_max_live_index_or_id():
    host = _WatermarkHost()
    assert host.get_active_message_watermark() == 3
    host._history.append({"role": "user", "content": "four", "id": 12})
    assert host.get_active_message_watermark() == 12



def _fat_catalog_session(monkeypatch):
    monkeypatch.setattr("harness.compaction_mixin.MIN_COMPACTABLE_TOKENS", 0)
    monkeypatch.delenv("HARNESS_COMPACTION_RESIDUAL", raising=False)
    cfg = HarnessConfig(max_context_tokens=4000)
    session = ConversationalSession(cfg)
    session.harness_session_id = "sess-physical-must-not-leak"
    session.conversation_key = "lineage-ROOT-compact"
    session._history = [{"role": "system", "content": "sys"}]
    for i in range(10):
        session._history.append({
            "role": "user",
            "content": f"User message number {i}: " + ("A" * 150),
        })
        session._history.append({
            "role": "assistant",
            "content": f"Assistant response number {i}: " + ("B" * 150),
        })
    return session



def test_fence_blocks_maybe_compact_when_clone_would_drop_tail(monkeypatch):
    session = _fat_catalog_session(monkeypatch)
    orig = session._injected_residual_content
    original_len = len(session._history)

    def _append_tail_then_omit_clone(summary):
        session.mark_commit_watermark_fenced(session._compaction_start_watermark)
        if session._history[-1].get("content") != "concurrent-tail":
            session._history.append({"role": "user", "content": "concurrent-tail"})
        session._clone_concurrent_tail = lambda _watermark: []
        return orig(summary)

    session._injected_residual_content = _append_tail_then_omit_clone
    events = list(session._maybe_compact_history(force=True))
    assert events[-1].kind == "compaction"
    assert events[-1].data.get("aborted") is True
    assert events[-1].data.get("reason") == REASON_WATERMARK_FENCE
    assert session._history[-1]["content"] == "concurrent-tail"
    assert len(session._history) == original_len + 1
