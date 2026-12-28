"""A streamed block that loops on itself is cut at a fixed size."""

from __future__ import annotations

import queue
from types import SimpleNamespace


from harness.repetition_guard import (
    MIN_CHARS,
    RepetitionWatch,
    is_runaway_repetition,
)
from harness.send_loop_phases import (
    STREAM_REPETITION_MESSAGE,
    StreamRepetitionError,
    run_stream,
)

PHRASE = "I will now check the file again to be sure. "


def _loop(n: int, unit: str = PHRASE) -> str:
    return (unit * (n // len(unit) + 1))[:n]



def test_long_periods_and_varied_lines_in_a_loop_trip():
    paragraph = "".join("line %d of a long step that the model repeats\n" % i for i in range(40))
    assert len(paragraph) * 5 < 16_000
    assert is_runaway_repetition(_loop(40_000, paragraph))



FILLER = ["Emitting now.", "OK.", "Emitting.", "Go.", "Producing.", "Write.", "Output.and wait.", "Now.", "Write.and call."]



def test_real_source_text_is_not_filler():
    import glob

    text = "".join(open(p, encoding="utf-8").read() for p in sorted(glob.glob("harness/*.py"))[:20])
    assert len(text) > 100_000
    watch = RepetitionWatch()
    for i in range(0, len(text), 512):
        assert watch.feed(text[i:i + 512]) is False


def _session(chat_stream, cancel=None):
    history = [{"role": "system"}, {"role": "user", "content": "hi"}]
    return SimpleNamespace(
        pilot=SimpleNamespace(chat_stream=chat_stream, supports_streaming=True),
        _history=history,
        _cancel=cancel,
        _elide_stale_reads=lambda msgs: msgs,
        _messages_for_provider=lambda: history[1:],
    )


def test_run_stream_cuts_a_looped_reasoning_block():
    q: queue.Queue = queue.Queue()
    calls = {"after_trip": 0, "cancelled_seen": False}

    def chat_stream(messages, *, on_delta, on_reasoning_delta, is_cancelled=None, **_k):
        on_delta("Let me think. ")
        for i in range(0, 40_000, 100):
            if is_cancelled():
                calls["cancelled_seen"] = True
                break
            on_reasoning_delta(_loop(40_000)[i:i + 100])
        return SimpleNamespace(text="Let me think. ", meta={})

    run_stream(_session(chat_stream), q, [], "sys")
    items = []
    while not q.empty():
        items.append(q.get_nowait())
    kinds = [k for k, _ in items]
    assert kinds[0] == "delta"
    assert "done" not in kinds
    assert kinds[-1] == "error"
    assert isinstance(items[-1][1], StreamRepetitionError)
    assert STREAM_REPETITION_MESSAGE in str(items[-1][1])
    reasoning = "".join(v for k, v in items if k == "reasoning")
    assert len(reasoning) < MIN_CHARS
    assert calls["cancelled_seen"] is True
