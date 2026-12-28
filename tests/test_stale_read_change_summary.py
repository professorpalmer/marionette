"""Superseded reads collapse to a DELTA summary, not a content-losing pointer.

When an earlier whole-file read of a path is elided because a newer read of the
same path exists, the pointer is enriched with a one-line-per-region delta
(via harness.change_summary.summarize_change) describing WHAT changed between the
earlier and the newer, kept read -- so the model keeps that knowledge instead of
discarding it. Every enrichment is fully guarded: if the file text cannot be
extracted, summarize_change raises, or the two reads are identical, the pointer
falls back to EXACTLY today's bare pointer string so behavior never regresses.

Hermetic: exercises _elide_stale_reads directly.
"""
import tempfile

from harness.change_summary import summarize_change
from harness.config import HarnessConfig
from harness.conversation import ConversationalSession

BARE = "elided to save tokens"


def _s():
    return ConversationalSession(HarnessConfig(state_dir=tempfile.mkdtemp()))



def test_content_block_list_is_extracted():
    # Content as a list of provider blocks is extracted and summarized.
    old_blocks = [{"type": "text", "text": "a\nb\nc\n"}]
    new_blocks = [{"type": "text", "text": "a\nb CHANGED\nc\n"}]
    hist = [
        {"role": "tool", "tool_call_id": "1", "content": old_blocks, "_read_path": "b.py"},
        {"role": "tool", "tool_call_id": "2", "content": new_blocks, "_read_path": "b.py"},
    ]
    out = _s()._elide_stale_reads(hist)
    ptr = out[0]["content"]
    assert "changed since:" in ptr
    assert summarize_change("a\nb\nc\n", "a\nb CHANGED\nc\n") in ptr
