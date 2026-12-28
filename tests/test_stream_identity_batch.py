"""Stream identity batching protects the 512-frame SSE replay ring."""

from __future__ import annotations

import queue
import time

import pytest

from harness.api.sse import SseEventRing, _SSE_RING_CAP
from harness.send_loop_phases import drain_stream_queue
from harness.stream_identity import (
    absorb_stream_snapshot,
)


def test_absorb_stream_snapshot_skips_replay_and_keeps_true_deltas():
    phrase = "Received—single response."
    assert absorb_stream_snapshot("", phrase) == phrase
    assert absorb_stream_snapshot(phrase, phrase) == ""
    assert absorb_stream_snapshot(phrase, phrase + "\n\n" + phrase) == ""
    assert absorb_stream_snapshot(phrase, phrase + phrase) == ""
    assert absorb_stream_snapshot("Received", phrase) == "—single response."
    assert absorb_stream_snapshot("Hello", " world") == " world"
    # A later heading marker is a real delta, not a replay of the opening "###".
    assert absorb_stream_snapshot("#", "#") == "#"
    assert absorb_stream_snapshot("##", "#") == "#"
    # Prefix crumbs of a long accumulator are also real deltas (dropping them
    # ate later "###" / "**" chunks and painted the answer twice).
    assert absorb_stream_snapshot(phrase, "Received") == "Received"
    # One Completions frame that already contains P + blank + P.
    assert absorb_stream_snapshot("", phrase + "\n\n" + phrase) == phrase



def _collect_drain(q):
    events = []
    gen = drain_stream_queue(q)
    try:
        while True:
            events.append(next(gen))
    except StopIteration as stop:
        return events, stop.value



def _replay_joined(events, kind):
    ring = SseEventRing("sess-batch", 1)
    for ev in events:
        ring.append(ev.kind, ev.data)
    replay = ring.since(0)
    assert replay["gap"] is False
    return "".join(
        (e.get("data") or {}).get("text") or ""
        for e in replay["events"]
        if e.get("kind") == kind
    )




# channel -> (queue kind, SSE event kind)
_CHANNEL_KINDS = {
    "answer": ("delta", "message_delta"),
    "reasoning": ("reasoning", "thinking"),
}



@pytest.mark.parametrize("channel", ["answer", "reasoning"])
def test_drain_batches_channel_word_deltas_without_exhausting_sse_ring(monkeypatch, channel):
    """520 same-identity words: first frame immediate, rest batched."""
    kind, event_kind = _CHANNEL_KINDS[channel]
    stream_id = f"msg_{channel}"
    monkeypatch.setattr(time, "monotonic", lambda: 1000.0)
    q: queue.Queue = queue.Queue()
    words = [f"w{i} " for i in range(520)]
    for w in words:
        q.put((
            kind,
            {
                "text": w,
                "stream_id": stream_id,
                "channel": channel,
                "output_index": 1,
            },
        ))
    q.put(("done", type("R", (), {"meta": {}})()))

    events, (streamed, resp) = _collect_drain(q)
    frames = [e for e in events if e.kind == event_kind]
    assert frames[0].data["text"] == words[0]
    # Immediate first frame + char-threshold batches — never one frame per word.
    assert 2 <= len(frames) < 80
    assert len(frames) < _SSE_RING_CAP // 2
    joined = "".join(f.data["text"] for f in frames)
    assert joined == "".join(words)
    assert all(f.data.get("stream_id") == stream_id for f in frames)
    assert all(f.data.get("channel") == channel for f in frames)
    assert _replay_joined(frames, event_kind) == joined
    if channel == "answer":
        assert streamed == joined
    else:
        assert all(f.data.get("delta") is True for f in frames)
        assert streamed == ""
        assert resp.meta["streamed_reasoning"] == joined



@pytest.mark.parametrize("kind,event_kind", [("delta", "message_delta"), ("reasoning", "thinking")])
def test_identity_less_deltas_batch_too(kind, event_kind):
    """Most providers send no stream_id; one frame per token filled the replay ring."""
    q: queue.Queue = queue.Queue()
    words = [f"w{i} " for i in range(520)]
    for w in words:
        q.put((kind, w))
    q.put(("done", type("R", (), {"meta": {}})()))
    events = []
    gen = drain_stream_queue(q)
    try:
        while True:
            events.append(next(gen))
    except StopIteration:
        pass
    frames = [e for e in events if e.kind == event_kind]
    assert len(frames) < 80
    assert frames[0].data["text"] == words[0]  # the first token still paints at once
    assert "".join(f.data["text"] for f in frames) == "".join(words)
    assert all("stream_id" not in f.data for f in frames)


def _drain_all(q: queue.Queue) -> list:
    events = []
    gen = drain_stream_queue(q)
    try:
        while True:
            events.append(next(gen))
    except StopIteration:
        pass
    return events


@pytest.mark.parametrize(
    "reasoning_meta, answer_meta",
    [
        ({}, {}),
        ({"stream_id": "r1"}, {"stream_id": "a1", "channel": "answer"}),
        ({"stream_id": "r1"}, {"stream_id": "p1", "channel": "progress"}),
    ],
)
def test_drain_flushes_pending_reasoning_before_prose_starts(reasoning_meta, answer_meta):
    # A fast model starts prose within the 16 ms batch window. The reasoning
    # tail must reach the client before the prose, or the client paints the
    # tail as a new Thought row below the prose.
    q: queue.Queue = queue.Queue()
    for word in ["Let", " me", " get", " the", " tail", "."]:
        q.put(("reasoning", {"text": word, **reasoning_meta}))
    for word in ["The", " activity"]:
        q.put(("delta", {"text": word, **answer_meta}))
    q.put(("done", type("R", (), {"meta": {}})()))

    events = [e for e in _drain_all(q) if e.kind in ("thinking", "message_delta")]

    kinds = [e.kind for e in events]
    first_prose = kinds.index("message_delta")
    assert "thinking" not in kinds[first_prose:]
    thought = "".join(e.data["text"] for e in events[:first_prose])
    assert thought == "Let me get the tail."
