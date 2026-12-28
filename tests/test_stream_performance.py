"""Deterministic TTFT / provider-output timing for the interactive pilot stream."""

from __future__ import annotations

import queue
from types import SimpleNamespace


from harness.send_loop_phases import (
    _finish_and_attach_timing,
    meter_pilot_step,
    run_stream,
)
from harness.stream_performance import (
    FIRST_ANSWER_CALLBACK_MS,
    FIRST_CONTENT_CALLBACK_MS,
    PROVIDER_OUTPUT_TPS,
    STREAM_PERFORMANCE_KEY,
    THROUGHPUT_BASIS,
    THROUGHPUT_BASIS_KEY,
    StreamTimingAccumulator,
    classify_stream_event,
    yield_timed_phase,
)
from pmharness.drivers.base import DriverResponse


class FakeClock:
    """Monotonic clock in seconds, advanced by exact millisecond ticks."""

    def __init__(self, start: float = 1000.0) -> None:
        self._ms = int(round(start * 1000.0))

    def __call__(self) -> float:
        return self._ms / 1000.0

    def advance(self, seconds: float) -> None:
        self._ms += int(round(seconds * 1000.0))


def _stream_session(chat_stream):
    history = [{"role": "system"}, {"role": "user", "content": "hi"}]
    return SimpleNamespace(
        pilot=SimpleNamespace(
            chat_stream=chat_stream,
            supports_streaming=True,
        ),
        _history=history,
        _elide_stale_reads=lambda msgs: msgs,
        _messages_for_provider=lambda: history[1:],
    )


def _meter_session():
    meters = {}
    return SimpleNamespace(
        _tokens_used=0,
        _tokens_out=0,
        _turn_output_tokens=0,
        _tokens_in=0,
        _last_prompt_tokens=0,
        _tokens_cached=0,
        _tokens_cache_write=0,
        _tokens_cache_write_5m=0,
        _tokens_cache_write_1h=0,
        _plan_billing=False,
        _price_source="",
        _provider_cost_usd=0.0,
        _provider_billed_tokens_in=0,
        _provider_billed_tokens_out=0,
        _provider_billed_tokens_cached=0,
        _provider_billed_tokens_cache_write=0,
        _provider_billed_tokens_cache_write_5m=0,
        _provider_billed_tokens_cache_write_1h=0,
        config=SimpleNamespace(driver="openai/gpt-test"),
        _accumulate_session_meters=lambda **kw: meters.update(kw),
        meters=meters,
    )


def test_classify_stream_event_table():
    cases = (
        ("delta", "hello", "answer"),
        ("delta", "  hello  ", "answer"),
        ("delta", {"text": "hi", "channel": "answer"}, "answer"),
        ("delta", {"delta": "hi", "stream_id": "a"}, "answer"),
        ("reasoning", "think", "reasoning"),
        ("thinking", {"text": "think", "channel": "reasoning"}, "reasoning"),
        ("delta", {"text": "think", "channel": "reasoning"}, "reasoning"),
        ("delta", "", None),
        ("delta", "   ", None),
        ("delta", None, None),
        ("delta", {"text": ""}, None),
        ("delta", {"text": "ok", "channel": "progress"}, None),
        ("progress", "still working", None),
        ("tool", "read_file", None),
        ("tool_call", "read_file", None),
        ("delta", {"text": "ok", "channel": "tool"}, None),
        ("delta", {"text": "ok", "channel": "tool_call"}, None),
        ("tool_hint", "read_file", None),
        ("wait", "still working", None),
        ("item_done", {"stream_id": "a"}, None),
        ("delta", {"type": "usage", "usage": {"output_tokens": 3}}, None),
        ("delta", {"type": "header"}, None),
        ("delta", {"type": "keepalive"}, None),
        ("delta", {"event": "ping"}, None),
        ("delta", {"kind": "completion"}, None),
        ("usage", {"output_tokens": 4}, None),
        ("done", "ok", None),
    )
    for kind, payload, expected in cases:
        assert classify_stream_event(kind, payload) == expected, (kind, payload)



def test_multiple_deltas_exact_max_gap_and_tps():
    clock = FakeClock()
    acc = StreamTimingAccumulator(clock=clock)
    clock.advance(0.100)
    acc.note("delta", "A")
    clock.advance(0.100)
    acc.note("delta", "B")
    clock.advance(0.300)
    acc.note("delta", "C")
    clock.advance(0.100)
    acc.finish()
    snap = acc.snapshot(tokens_out=12)
    assert snap["content_delta_count"] == 3
    assert snap["request_to_first_content_callback_ms"] == 100.0
    assert snap["request_to_first_answer_callback_ms"] == 100.0
    assert snap["decode_window_ms"] == 400.0
    assert snap["max_inter_delta_ms"] == 300.0
    assert snap["provider_call_total_ms"] == 600.0
    # 12 provider tokens / 0.400s first-content→last-content, not / 0.600s total.
    assert snap["provider_output_tokens_per_second"] == 30.0
    assert snap[THROUGHPUT_BASIS_KEY] == THROUGHPUT_BASIS



def test_run_stream_queue_shape_unchanged_and_attaches_performance():
    q: queue.Queue = queue.Queue()
    clock = FakeClock()
    resp = DriverResponse(
        text="ok",
        tokens_out=6,
        latency_ms=17.0,
        meta={"foo": "bar"},
    )

    def chat_stream(messages, **kwargs):
        kwargs["on_reasoning_delta"]("think")
        kwargs["on_delta"]("")
        kwargs["on_tool_hint"]("read_file")
        clock.advance(0.200)
        kwargs["on_delta"]("hello")
        return resp

    run_stream(_stream_session(chat_stream), q, [{"name": "t"}], "sys", clock=clock)
    events = []
    while not q.empty():
        events.append(q.get_nowait())
    kinds = [kind for kind, _val in events]
    assert kinds == ["reasoning", "delta", "tool_hint", "delta", "done"]
    assert events[1][1] == ""
    assert events[2][1] == "read_file"
    assert events[3][1] == "hello"
    done = events[-1][1]
    assert done is resp
    assert done.latency_ms == 17.0
    assert done.meta["foo"] == "bar"
    perf = done.meta[STREAM_PERFORMANCE_KEY]
    assert perf["content_delta_count"] == 2
    assert perf["request_to_first_content_callback_ms"] == 0.0
    assert perf["request_to_first_answer_callback_ms"] == 200.0
    assert perf["decode_window_ms"] == 200.0
    assert perf["provider_output_tokens_per_second"] == 30.0
    assert perf[THROUGHPUT_BASIS_KEY] == THROUGHPUT_BASIS



def test_run_stream_timing_failure_does_not_break_chat():
    q: queue.Queue = queue.Queue()
    resp = DriverResponse(text="ok", latency_ms=1.0)

    def boom_clock():
        raise RuntimeError("clock broke")

    def chat_stream(messages, **kwargs):
        kwargs["on_delta"]("hi")
        return resp

    run_stream(_stream_session(chat_stream), q, [], "sys", clock=boom_clock)
    kinds = []
    while not q.empty():
        kinds.append(q.get_nowait()[0])
    assert kinds == ["delta", "done"]


def test_meter_pilot_step_preserves_stream_performance_and_accounting(monkeypatch):
    session = _meter_session()
    perf = {
        "content_delta_count": 3,
        "request_to_first_content_callback_ms": 40.0,
        "request_to_first_answer_callback_ms": 80.0,
        "decode_window_ms": 200.0,
        "provider_output_tokens_per_second": 50.0,
    }
    resp = SimpleNamespace(
        tokens_out=10,
        tokens_in=100,
        latency_ms=33.0,
        meta={
            "cache_read_tokens": 40,
            "cache_write_tokens": 5,
            "provider_cost_usd": 0.0123,
            STREAM_PERFORMANCE_KEY: perf,
        },
    )
    meter_pilot_step(session, resp, prompt="x" * 400)
    assert resp.latency_ms == 33.0
    assert resp.meta[STREAM_PERFORMANCE_KEY] == perf
    assert resp.meta["tokens_in_basis"] == "provider"
    assert session._tokens_out == 10
    assert session._tokens_in == 100
    assert session._tokens_used == 110
    assert session._tokens_cached == 40
    assert session._provider_cost_usd == 0.0123
    assert session.meters["estimated_cost_usd"] == 0.0123
    assert session.meters["output_tokens"] == 10
    assert not hasattr(session, STREAM_PERFORMANCE_KEY)
    assert not hasattr(session, "_last_stream_performance")




def test_malformed_tokens_out_does_not_drop_receipt_or_raise():
    clock = FakeClock()
    acc = StreamTimingAccumulator(clock=clock)
    clock.advance(0.080)
    acc.note("delta", "Hello")
    clock.advance(0.020)
    acc.finish()
    for bad in ("nope", True, object(), [], {}):
        snap = acc.snapshot(tokens_out=bad)
        assert snap["content_delta_count"] == 1
        assert snap[FIRST_CONTENT_CALLBACK_MS] == 80.0
        assert snap[FIRST_ANSWER_CALLBACK_MS] == 80.0
        assert PROVIDER_OUTPUT_TPS not in snap
        assert THROUGHPUT_BASIS_KEY not in snap

    resp = DriverResponse(text="ok", tokens_out="nope", latency_ms=5.0, meta={"foo": "bar"})
    _finish_and_attach_timing(acc, resp)
    assert resp.latency_ms == 5.0
    assert resp.meta["foo"] == "bar"
    perf = resp.meta[STREAM_PERFORMANCE_KEY]
    assert perf[FIRST_CONTENT_CALLBACK_MS] == 80.0
    assert PROVIDER_OUTPUT_TPS not in perf




def test_yield_timed_phase_throw_uncaught_runs_inner_finally():
    seen = []

    def gen():
        try:
            yield "x"
            yield "y"
        finally:
            seen.append("finally")

    def runner():
        yield from yield_timed_phase(None, "task_profile", gen())

    it = runner()
    assert next(it) == "x"
    try:
        it.throw(ValueError("nope"))
        raise AssertionError("expected ValueError")
    except ValueError as exc:
        assert "nope" in str(exc)
    assert seen == ["finally"]


def test_yield_timed_phase_close_runs_inner_finally():
    clock = FakeClock()
    acc = StreamTimingAccumulator(clock=clock)
    seen = []

    def gen():
        try:
            clock.advance(0.004)
            yield "x"
            clock.advance(0.050)
            yield "y"
        finally:
            clock.advance(0.006)
            seen.append("finally")

    def runner():
        yield from yield_timed_phase(acc, "image_prep", gen())

    it = runner()
    next(it)
    clock.advance(0.300)
    it.close()
    assert seen == ["finally"]
    assert acc.snapshot()["image_prep_ms"] == 10.0
