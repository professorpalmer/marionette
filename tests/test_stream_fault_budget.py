"""A rate limit or a silent stream in a headless run waits and retries the step.

LiteLLM (proxy for Vertex AI) answers an upstream 429 that comes after the
stream opened with one SSE frame ``data: {"error": {..., "code": "429"}}``,
then closes with no ``[DONE]``. The driver must stop at that frame and give
a rate-limit error. Under the headless wait budget, the step then waits with
the backoff of ``with_retry`` and retries. Interactive sessions (no budget)
keep the fixed limit of 3 attempts.
"""

from __future__ import annotations

import json
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.send_loop_phases import (
    STREAM_ARGUMENT_NUDGE,
    STREAM_IDLE_STUCK_MESSAGE,
    StreamFaultWaits,
    StreamIdleStuckError,
)
from pmharness.drivers import error_classifier
from pmharness.drivers.base import (
    TOOL_ARGUMENT_BLANK_LIMIT,
    TOOL_ARGUMENT_RUNAWAY_ERROR,
    DriverResponse,
)
from pmharness.drivers.openai_compat import OpenAICompatDriver, _OpenAIChatSseAccumulator
from pmharness.drivers.retry import RATE_LIMIT_WAIT_ENV, extract_status

# The frame shape of litellm 1.90.0 proxy_server.async_data_generator.
LITELLM_MESSAGE = (
    "litellm.MidStreamFallbackError: litellm.RateLimitError: litellm.RateLimitError: "
    "vertex_ai_betaException - b'{\\n  \"error\": {\\n    \"code\": 429,\\n    "
    "\"message\": \"Resource exhausted. Please try again later.\",\\n    "
    "\"status\": \"RESOURCE_EXHAUSTED\"\\n  }\\n}\\n'"
)
LITELLM_FRAME = {
    "error": {"message": LITELLM_MESSAGE, "type": "throttling_error", "param": None, "code": "429"},
}
CONTENT_FRAME = {
    "id": "c1", "object": "chat.completion.chunk", "model": "m",
    "choices": [{"index": 0, "delta": {"role": "assistant", "content": "Working on it"}}],
}


class _SseHandler(BaseHTTPRequestHandler):
    hold = threading.Event()

    def log_message(self, *_a):
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for frame in (CONTENT_FRAME, LITELLM_FRAME):
            self.wfile.write(b"data: " + json.dumps(frame).encode() + b"\n\n")
            self.wfile.flush()
        # Keep the socket open: the driver must not wait for the close.
        self.hold.wait(20)


@pytest.fixture
def sse_server():
    _SseHandler.hold = threading.Event()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _SseHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/v1"
    finally:
        _SseHandler.hold.set()
        server.shutdown()
        server.server_close()


def test_litellm_error_frame_ends_the_stream_as_a_rate_limit(sse_server):
    driver = OpenAICompatDriver(
        "fake", "m", sse_server, "NO_SUCH_KEY_ENV", allow_keyless=True, timeout=30,
    )
    deltas = []
    t0 = time.monotonic()
    resp = driver.chat_stream([{"role": "user", "content": "hi"}], on_delta=deltas.append)
    elapsed = time.monotonic() - t0

    assert elapsed < 10, elapsed
    assert "".join(deltas) == "Working on it"
    assert resp.error.startswith("HTTP 429: litellm.MidStreamFallbackError")
    assert resp.meta["stream_started"] and resp.meta["stream_terminal"] == "error"
    status = extract_status(resp.error)
    assert error_classifier.classify(status, resp.error) is error_classifier.ErrorClass.RATE_LIMIT


def test_rate_limit_text_with_no_status_is_a_rate_limit():
    for body in ("provider stream error: Resource exhausted. Please try again later.",
                 "provider stream error: RESOURCE_EXHAUSTED", "rate limit reached, try again"):
        assert error_classifier.classify(None, body) is error_classifier.ErrorClass.RATE_LIMIT


MID_STREAM_ERRORS = {
    "503": "HTTP 503: The model is overloaded. Please try again later.",
    "reset": "provider stream error: Connection reset by peer",
    "policy": "HTTP 500: sensitive_words_detected",
}


class _Pilot:
    supports_streaming = True
    name = "budget-pilot"

    def __init__(self, faults):
        self.faults = list(faults)
        self.calls = 0

    def chat(self, messages, **_k):
        raise AssertionError("chat() must not run when streaming is available")

    def chat_stream(self, messages, *, tools=None, system=None, on_delta,
                    on_reasoning_delta=None, on_tool_hint=None, is_cancelled=None, **_k):
        self.calls += 1
        fault = self.faults.pop(0) if self.faults else None
        if fault == "stuck":
            raise StreamIdleStuckError(STREAM_IDLE_STUCK_MESSAGE)
        if fault == "429":
            on_delta("Working on it")
            return DriverResponse(text="Working on it", error="HTTP 429: " + LITELLM_MESSAGE, meta={
                "tool_calls": [], "finish_reason": "", "stream_terminal": "error",
                "stream_started": True})
        if fault in MID_STREAM_ERRORS:
            on_delta("Working on it")
            return DriverResponse(text="Working on it", error=MID_STREAM_ERRORS[fault], meta={
                "tool_calls": [], "finish_reason": "", "stream_terminal": "error",
                "stream_started": True})
        on_delta("Done.")
        return DriverResponse(text="Done.", tokens_out=2, meta={
            "tool_calls": [], "finish_reason": "stop", "stream_terminal": "stop", "stream_started": True})


def _run(monkeypatch, faults, budget):
    monkeypatch.setenv(RATE_LIMIT_WAIT_ENV, str(budget))
    waits = []
    monkeypatch.setattr(StreamFaultWaits, "pause", staticmethod(lambda _s, seconds: waits.append(seconds)))
    s = ConversationalSession(HarnessConfig(driver="stub-oracle-v2", state_dir=tempfile.mkdtemp()))
    s.pilot = _Pilot(faults)
    return s, list(s.send("Write the file.")), waits


def _errors(events):
    return [e for e in events if e.kind == "error"]


def test_mid_stream_rate_limit_waits_and_retries_the_step(monkeypatch):
    s, events, waits = _run(monkeypatch, ["429"], 1800)
    assert not _errors(events)
    assert s.pilot.calls == 2 and waits == [15.0]
    assert [e for e in events if e.kind == "message"][-1].data["text"] == "Done."


def test_silent_stream_twice_then_success_under_the_budget(monkeypatch):
    s, events, waits = _run(monkeypatch, ["stuck", "stuck"], 1800)
    assert not _errors(events)
    assert s.pilot.calls == 3 and waits == [15.0, 30.0]


def test_budget_outlasts_the_fixed_attempt_limit(monkeypatch):
    s, events, waits = _run(monkeypatch, ["stuck", "429", "stuck", "429"], 1800)
    assert not _errors(events)
    assert s.pilot.calls == 5 and waits == [15.0, 30.0, 60.0, 120.0]


def test_spent_budget_ends_the_step(monkeypatch):
    s, events, waits = _run(monkeypatch, ["stuck", "stuck", "stuck"], 40)
    assert s.pilot.calls == 2 and waits == [15.0]
    assert _errors(events)


def test_no_budget_keeps_the_three_attempt_limit(monkeypatch):
    s, events, waits = _run(monkeypatch, ["stuck"] * 4, 0)
    assert s.pilot.calls == 3 and waits == []
    assert _errors(events)


def test_no_budget_settles_a_mid_stream_rate_limit(monkeypatch):
    s, events, waits = _run(monkeypatch, ["429"], 0)
    assert s.pilot.calls == 1 and waits == []


@pytest.mark.parametrize("fault", ["503", "reset"])
def test_mid_stream_transient_fault_waits_and_retries_the_step(monkeypatch, fault):
    s, events, waits = _run(monkeypatch, [fault], 1800)
    assert not _errors(events)
    assert s.pilot.calls == 2 and waits == [15.0]
    notices = [e.data.get("reason") for e in events if e.kind == "notice"]
    assert "stream_transient" in notices


def test_no_budget_settles_a_mid_stream_transient_fault(monkeypatch):
    s, events, waits = _run(monkeypatch, ["503"], 0)
    assert s.pilot.calls == 1 and waits == []


def test_mid_stream_refusal_is_not_retried_under_the_budget(monkeypatch):
    s, events, waits = _run(monkeypatch, ["policy"], 1800)
    assert s.pilot.calls == 1 and waits == []


_LIST_DIR_CALL = {
    "id": "call_1", "type": "function",
    "function": {"name": "list_dir", "arguments": "{\"path\": \".\"}"},
}
OUTAGE_ERRORS = {
    "refused": "URLError(ConnectionRefusedError(61, 'Connection refused'))",
    "529": "HTTP 529: Overloaded",
    "429": "HTTP 429: " + LITELLM_MESSAGE,
    "400": "HTTP 400: bad request",
}


class _OutagePilot(_Pilot):
    """Step 1 calls a tool. A later step can fail before the first part."""

    def chat_stream(self, messages, *, tools=None, system=None, on_delta,
                    on_reasoning_delta=None, on_tool_hint=None, is_cancelled=None, **_k):
        self.calls += 1
        fault = self.faults.pop(0) if self.faults else None
        if fault == "tool":
            return DriverResponse(text="", tokens_out=2, meta={
                "tool_calls": [dict(_LIST_DIR_CALL, id=f"call_{self.calls}")],
                "finish_reason": "tool_calls", "stream_terminal": "tool_calls",
                "stream_started": True})
        if fault in OUTAGE_ERRORS:
            return DriverResponse(text="", error=OUTAGE_ERRORS[fault], meta={
                "stream_started": False, "retry_attempts": 4})
        on_delta("Done.")
        return DriverResponse(text="Done.", tokens_out=2, meta={
            "tool_calls": [], "finish_reason": "stop", "stream_terminal": "stop", "stream_started": True})


def _run_outage(monkeypatch, faults, budget):
    monkeypatch.setenv(RATE_LIMIT_WAIT_ENV, str(budget))
    waits = []
    monkeypatch.setattr(StreamFaultWaits, "pause", staticmethod(lambda _s, seconds: waits.append(seconds)))
    s = ConversationalSession(HarnessConfig(
        driver="stub-oracle-v2", state_dir=tempfile.mkdtemp(), repo=tempfile.mkdtemp()))
    s.pilot = _OutagePilot(faults)
    return s, list(s.send("List the folder.")), waits


@pytest.mark.parametrize("fault", ["refused", "529"])
def test_an_outage_after_a_good_step_waits_and_retries_the_step(monkeypatch, fault):
    s, events, waits = _run_outage(monkeypatch, ["tool", fault, fault], 1800)
    assert not _errors(events)
    assert s.pilot.calls == 4 and waits == [15.0, 30.0]
    assert [e for e in events if e.kind == "message"][-1].data["text"] == "Done."


def test_an_outage_on_the_first_step_ends_the_turn(monkeypatch):
    s, events, waits = _run_outage(monkeypatch, ["refused"], 1800)
    assert s.pilot.calls == 1 and waits == []
    assert _errors(events)


def test_an_outage_with_no_budget_ends_the_turn(monkeypatch):
    s, events, waits = _run_outage(monkeypatch, ["tool", "refused"], 0)
    assert s.pilot.calls == 2 and waits == []
    assert _errors(events)


@pytest.mark.parametrize("fault", ["429", "400"])
def test_a_fault_that_is_not_an_outage_gets_no_second_wait(monkeypatch, fault):
    # The driver spent the budget on a 429 before the first part. A 400 is final.
    s, events, waits = _run_outage(monkeypatch, ["tool", fault], 1800)
    assert s.pilot.calls == 2 and waits == []
    assert _errors(events)


def _tool_frame(arguments, name=None):
    function = {"arguments": arguments}
    if name:
        function["name"] = name
    return {
        "id": "c1", "object": "chat.completion.chunk", "model": "m",
        "choices": [{"index": 0, "delta": {"tool_calls": [
            {"index": 0, "id": "call_1", "type": "function", "function": function}]}}],
    }


def _feed(frames):
    acc = _OpenAIChatSseAccumulator()
    for count, frame in enumerate(frames, 1):
        if not acc.feed("data: " + json.dumps(frame)):
            return acc, count
    return acc, None


def test_a_run_of_blank_space_in_tool_arguments_ends_the_stream():
    frames = [_tool_frame('{"path": "a.txt", "content": "', "write_file")]
    frames += [_tool_frame(" " * 64)] * 100
    acc, stopped_at = _feed(frames)
    assert stopped_at == 1 + TOOL_ARGUMENT_BLANK_LIMIT // 64
    result = acc.finalize()
    assert result["error"] == TOOL_ARGUMENT_RUNAWAY_ERROR
    assert result["stream_terminal"] == "error"


def test_blank_space_between_words_in_tool_arguments_is_not_a_runaway():
    line = "x" + " " * 1000
    frames = [_tool_frame('{"content": "', "write_file")] + [_tool_frame(line)] * 100
    frames += [_tool_frame(" " * 1000), _tool_frame('"}')]
    acc, stopped_at = _feed(frames)
    assert stopped_at is None and acc.stream_error is None


def test_escaped_newlines_in_tool_arguments_are_not_a_runaway():
    frames = [_tool_frame('{"content": "', "write_file")] + [_tool_frame("\\n" * 512)] * 20
    acc, stopped_at = _feed(frames)
    assert stopped_at is None and acc.stream_error is None


class _RunawayPilot(_Pilot):
    def chat_stream(self, messages, *, on_delta, **_k):
        if self.faults and self.faults[0] == "blank":
            self.faults.pop(0)
            self.calls += 1
            self.seen = [m.get("content") for m in messages]
            return DriverResponse(text="", error=TOOL_ARGUMENT_RUNAWAY_ERROR, meta={
                "tool_calls": [], "finish_reason": "", "stream_terminal": "error",
                "stream_started": True})
        self.seen = [m.get("content") for m in messages]
        return super().chat_stream(messages, on_delta=on_delta, **_k)


def test_a_tool_argument_runaway_retries_the_step_with_no_budget(monkeypatch):
    monkeypatch.setenv(RATE_LIMIT_WAIT_ENV, "0")
    s = ConversationalSession(HarnessConfig(driver="stub-oracle-v2", state_dir=tempfile.mkdtemp()))
    s.pilot = _RunawayPilot(["blank"])
    events = list(s.send("Write the file."))
    assert not _errors(events)
    assert s.pilot.calls == 2
    assert STREAM_ARGUMENT_NUDGE in s.pilot.seen
    assert [e.data["reason"] for e in events if e.kind == "notice"] == ["tool_argument_runaway"]
    assert [e for e in events if e.kind == "message"][-1].data["text"] == "Done."


def test_a_tool_argument_runaway_each_time_ends_the_turn(monkeypatch):
    monkeypatch.setenv(RATE_LIMIT_WAIT_ENV, "0")
    s = ConversationalSession(HarnessConfig(driver="stub-oracle-v2", state_dir=tempfile.mkdtemp()))
    s.pilot = _RunawayPilot(["blank"] * 10)
    events = list(s.send("Write the file."))
    assert len(_errors(events)) == 1 and s.pilot.calls == 3


class _RunawayHandler(_SseHandler):
    requests = 0

    def do_POST(self):
        type(self).requests += 1
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        frames = [_tool_frame('{"content": "', "write_file")] + [_tool_frame(" " * 256)] * 8
        for frame in frames:
            self.wfile.write(b"data: " + json.dumps(frame).encode() + b"\n\n")
            self.wfile.flush()
        # The model does not stop: the driver must end the read.
        self.hold.wait(20)


def test_the_driver_stops_the_read_at_a_tool_argument_runaway():
    _RunawayHandler.hold = threading.Event()
    _RunawayHandler.requests = 0
    server = ThreadingHTTPServer(("127.0.0.1", 0), _RunawayHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        driver = OpenAICompatDriver(
            "fake", "m", f"http://127.0.0.1:{server.server_address[1]}/v1",
            "NO_SUCH_KEY_ENV", allow_keyless=True, timeout=30,
        )
        t0 = time.monotonic()
        resp = driver.chat_stream([{"role": "user", "content": "hi"}], on_delta=lambda _t: None)
        elapsed = time.monotonic() - t0
    finally:
        _RunawayHandler.hold.set()
        server.shutdown()
        server.server_close()
    assert elapsed < 10, elapsed
    assert resp.error == TOOL_ARGUMENT_RUNAWAY_ERROR
    assert _RunawayHandler.requests == 1
    assert not resp.meta.get("tool_calls")
    assert StreamFaultWaits(budget=0).fault(resp, 0) is not None
