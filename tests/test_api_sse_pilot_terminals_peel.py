"""Characterization tests for sse/pilot/terminals HTTP peel wave."""
from __future__ import annotations

import io
import json
import threading

from types import SimpleNamespace

from harness.api.pilot import PilotServices, get_pilot_swap
from harness.api.sse import (
    SseEventRing,
    SseServices,
    stream_chat_events,
)
from harness.api.streams import validate_upload_image_paths
from harness.api.terminals import TerminalServices, stream_terminal


# ---------------------------------------------------------------------------
# GET /api/chat/events
# ---------------------------------------------------------------------------


def _sse_svc(rings=None, gens=None, default_sid=""):
    rings = {} if rings is None else rings
    gens = {} if gens is None else gens

    def lookup(sid, generation=None):
        if generation is not None:
            return rings.get((sid, int(generation)))
        gen = gens.get(sid)
        if gen is None:
            return None
        return rings.get((sid, int(gen)))

    return SseServices(
        ring_lookup=lookup,
        current_generation=lambda sid: gens.get(sid),
        default_session_id=lambda: default_sid,
    )



def test_stream_chat_events_replays_then_terminals():
    """Watch emits retained frames as SSE and closes after a terminal kind."""
    ring = SseEventRing("s1", 1)
    ring.pinned = True
    ring.append("message_delta", {"text": "a"})
    ring.append("assistant_done", {})
    svc = _sse_svc(rings={("s1", 1): ring}, gens={"s1": 1})
    chunks: list[bytes] = []

    class _WFile:
        def write(self, data):
            chunks.append(data)

        def flush(self):
            pass

    class _Handler:
        def __init__(self):
            self.wfile = _WFile()
            self.headers = []

        def send_response(self, code):
            self.code = code

        def send_header(self, k, v):
            self.headers.append((k, v))

        def _cors(self):
            pass

        def end_headers(self):
            pass

        def _send(self, status, body):
            raise AssertionError(f"unexpected JSON send {status}")

    stream_chat_events(_Handler(), svc, "s1", 0, 1)
    blob = b"".join(chunks).decode()
    assert "message_delta" in blob
    assert "assistant_done" in blob
    # Framing done after non-done terminal (Wave 3 transport settle).
    assert '"kind": "done"' in blob or '"kind":"done"' in blob
    # Cursors start again at each turn, so each frame names its turn.
    frames = [json.loads(line[6:]) for line in blob.splitlines() if line.startswith("data: ")]
    assert [(f["cursor"], f["generation"]) for f in frames if "cursor" in f] == [(1, 1), (2, 1)]


def test_stream_chat_events_mid_watch_gap_emits_ring_miss_then_closes():
    """Mid-watch cursor gap emits one ring_miss SSE frame, then closes."""
    ring = SseEventRing("s1", 1)
    ring.pinned = True
    ring.append("message_delta", {"text": "a"})
    original_since = ring.since
    calls = {"n": 0}

    def since_then_gap(cursor=0):
        calls["n"] += 1
        if calls["n"] == 1:
            return original_since(cursor)
        return {
            "session_id": "s1",
            "generation": 1,
            "cursor": 9,
            "events": [],
            "retained": 1,
            "gap": True,
        }

    ring.since = since_then_gap
    svc = _sse_svc(rings={("s1", 1): ring}, gens={"s1": 1})
    chunks: list[bytes] = []

    class _WFile:
        def write(self, data):
            chunks.append(data)

        def flush(self):
            pass

    class _Handler:
        def __init__(self):
            self.wfile = _WFile()
            self.headers = []
            self.code = None

        def send_response(self, code):
            self.code = code

        def send_header(self, k, v):
            self.headers.append((k, v))

        def _cors(self):
            pass

        def end_headers(self):
            pass

        def _send(self, status, body):
            raise AssertionError(f"unexpected JSON send {status}")

    stream_chat_events(_Handler(), svc, "s1", 0, 1)
    blob = b"".join(chunks).decode()
    assert "message_delta" in blob
    assert blob.count("ring_miss") == 1
    assert "cursor_gap" in blob
    assert '"missed": true' in blob or '"missed":true' in blob
    assert '"available": false' in blob or '"available":false' in blob



# ---------------------------------------------------------------------------
# GET /api/pilot
# ---------------------------------------------------------------------------


def _pilot_svc(*, busy=False, swap_err=None, repo="/r"):
    lock = threading.Lock()
    if busy:
        lock.acquire()
    calls = {"swap": [], "window": 0, "save": []}
    cfg = SimpleNamespace(driver="old", repo=repo)

    def perform(model):
        if swap_err is not None:
            raise swap_err
        calls["swap"].append(model)
        cfg.driver = model

    svc = PilotServices(
        cfg=cfg,
        get_pilot=lambda: SimpleNamespace(_busy=lock),
        apply_model_context_window=lambda: calls.__setitem__(
            "window", calls["window"] + 1
        ),
        save_workspace_driver=lambda r, m: calls["save"].append((r, m)),
        perform_pilot_swap=perform,
    )
    return svc, cfg, calls, lock



def test_swap_pilot_defers_when_busy():
    svc, cfg, calls, lock = _pilot_svc(busy=True)
    try:
        code, payload = get_pilot_swap("new-model", svc)
        assert code == 200
        assert payload == {"ok": True, "driver": "new-model", "deferred": True}
        assert cfg.driver == "new-model"
        assert calls["window"] == 1
        # Persistence is owned by the session-scoped HTTP wrapper; the peeled
        # route body only stages the live config.
        assert calls["save"] == []
        assert calls["swap"] == []
    finally:
        lock.release()



# ---------------------------------------------------------------------------
# GET /api/terminal/stream
# ---------------------------------------------------------------------------


class _FakeWfile(io.BytesIO):
    def flush(self):
        pass


class _FakeHandler:
    def __init__(self):
        self.wfile = _FakeWfile()
        self.headers_sent = []
        self.status = None

    def send_response(self, code):
        self.status = code

    def send_header(self, k, v):
        self.headers_sent.append((k, v))

    def _cors(self):
        pass

    def end_headers(self):
        pass


def _sse_frames(handler):
    """Decode the JSON payload from each data-only SSE frame."""
    frames = []
    for frame in handler.wfile.getvalue().decode().split("\n\n"):
        if frame.startswith("data: "):
            frames.append(json.loads(frame[6:]))
    return frames


def _terminal_svc(sess):
    return TerminalServices(cfg=SimpleNamespace(repo=None), pty=SimpleNamespace(get=lambda sid: sess))



def test_stream_terminal_natural_exit_flushes_final_data_once():
    class _Sess:
        def __init__(self):
            self.calls = 0

        def alive(self):
            self.calls += 1
            return self.calls == 1

        def read_since(self, offset):
            return (b"hi", 2) if offset == 0 else ((b"!", 3) if offset == 2 else (b"", offset))

    h = _FakeHandler()
    stream_terminal(h, "t1", _terminal_svc(_Sess()))
    frames = _sse_frames(h)
    assert [f["kind"] for f in frames] == ["data", "data", "exit"]
    assert [f["offset"] for f in frames] == [2, 3, 3]
    assert frames[-1]["reason"] == "process_exit"



def test_stream_terminal_internal_exception_redacts_and_bounds_error():
    secret = "sk-SECRET_TOKEN_123456"

    class _Sess:
        def alive(self):
            raise RuntimeError(f"bad {secret} " + "x" * 300)

    h = _FakeHandler()
    stream_terminal(h, "t1", _terminal_svc(_Sess()))
    frames = _sse_frames(h)
    assert len(frames) == 1
    assert frames[0]["kind"] == "exit"
    assert frames[0]["reason"] == "stream_error"
    assert len(frames[0]["error"]) <= 160
    assert secret not in h.wfile.getvalue().decode()



def test_stream_terminal_broken_pipe_skips_exit_in_finally():
    """Client disconnect must not attempt a post-detach exit frame."""

    class _BoomWfile:
        def __init__(self):
            self.writes = []

        def write(self, data):
            self.writes.append(data)
            raise BrokenPipeError()

        def flush(self):
            pass

    class _Sess:
        def alive(self):
            return True

        def read_since(self, offset):
            return b"x", offset + 1

    boom = _BoomWfile()
    h = _FakeHandler()
    h.wfile = boom
    svc = TerminalServices(
        cfg=SimpleNamespace(repo=None),
        pty=SimpleNamespace(get=lambda sid: _Sess()),
    )
    stream_terminal(h, "t1", svc)
    # First write blows with BrokenPipe; finally must not retry exit.
    assert len(boom.writes) == 1
    assert b'"kind": "exit"' not in boom.writes[0]


# ---------------------------------------------------------------------------
# streams helpers (chat/run thinning)
# ---------------------------------------------------------------------------


def test_validate_upload_image_paths(tmp_path):
    good = tmp_path / "a.png"
    good.write_bytes(b"x")
    imgs, err = validate_upload_image_paths(str(good), str(tmp_path))
    assert err is None
    assert imgs == [str(good)]

    imgs, err = validate_upload_image_paths("/tmp/evil.png", str(tmp_path))
    assert imgs is None
    assert err[0] == 400
    assert "Invalid image path" in err[1]["error"]
