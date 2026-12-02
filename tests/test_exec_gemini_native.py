"""`harness exec --gemini-base-url`: a native Gemini API pilot.

A gateway in front of the Gemini API passes ``thinkingLevel`` through on
generateContent, but its OpenAI route turns xhigh into high. The native
route sends the exec effort as ``thinkingLevel``, echoes thought signatures
on tool calls, and keeps the headless 429 wait of the OpenAI route.
"""

from __future__ import annotations

import json
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from harness import exec_cmd
from harness import providers as prov
from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.send_loop_phases import StreamFaultWaits
from pmharness.drivers.gemini import GEMINI_BASE_URL_ENV
from pmharness.drivers.retry import RATE_LIMIT_WAIT_ENV

MODEL = "gemini-4-neon"
EFFORT_ENVS = ("HARNESS_CODEX_REASONING_EFFORT", "HARNESS_ENDPOINT_REASONING_EFFORT",
               "HARNESS_SWARM_REASONING_EFFORT", "PUPPETMASTER_WORKER_EFFORT")


def _text(text, finish="STOP"):
    return {"candidates": [{"content": {"role": "model", "parts": [{"text": text}]},
                            "finishReason": finish}],
            "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 2}}


def _call(name, args, sig):
    return {"candidates": [{"content": {"role": "model", "parts": [
        {"functionCall": {"name": name, "args": args}, "thoughtSignature": sig}]},
        "finishReason": "STOP"}],
        "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 3}}


RATE_LIMIT_FRAME = {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED",
                              "message": "Resource exhausted. Please try again later."}}


class _Gemini(BaseHTTPRequestHandler):
    """Replies with the next scripted reply: a list of SSE frames or an HTTP status."""

    script: list = []
    seen: list = []
    hold = threading.Event()

    def log_message(self, *_a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
        type(self).seen.append({"path": self.path, "key": self.headers.get("x-goog-api-key"),
                                "body": body})
        reply = self.script.pop(0) if self.script else [_text("Done.")]
        if isinstance(reply, int):
            data = json.dumps({"error": {"code": reply, "message": "Resource exhausted.",
                                         "status": "RESOURCE_EXHAUSTED"}}).encode()
            self.send_response(reply)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for frame in reply:
            self.wfile.write(b"data: " + json.dumps(frame).encode() + b"\r\n\r\n")
            self.wfile.flush()
        if reply and "error" in reply[-1]:
            # Keep the socket open: the driver must stop at the error frame.
            self.hold.wait(20)


@pytest.fixture
def gemini(monkeypatch, tmp_path):
    for name in EFFORT_ENVS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("GEMINI_API_KEY", "gw-key")
    _Gemini.script, _Gemini.seen, _Gemini.hold = [], [], threading.Event()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Gemini)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    # The gateway root as the kit gives it: no version segment.
    _Gemini.url = "http://127.0.0.1:%d" % server.server_address[1]
    monkeypatch.setenv(GEMINI_BASE_URL_ENV, _Gemini.url)
    try:
        yield _Gemini
    finally:
        _Gemini.hold.set()
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("effort,level", [
    ("low", "LOW"), ("medium", "MEDIUM"), ("high", "HIGH"), ("xhigh", "XHIGH"), ("max", "XHIGH"),
])
def test_effort_is_sent_as_thinking_level(gemini, monkeypatch, effort, level):
    monkeypatch.setenv("HARNESS_ENDPOINT_REASONING_EFFORT", effort)
    resp = prov.build_pilot("gemini:" + MODEL).chat_stream(
        [{"role": "user", "content": "hi"}], on_delta=lambda _t: None)
    assert resp.text == "Done." and not resp.error
    seen = gemini.seen[-1]
    assert seen["path"] == "/v1beta/models/%s:streamGenerateContent?alt=sse" % MODEL
    assert seen["key"] == "gw-key"
    assert seen["body"]["generationConfig"]["thinkingConfig"] == {
        "includeThoughts": True, "thinkingLevel": level}


def test_no_exec_effort_sends_no_thinking_level(gemini):
    prov.build_pilot("gemini:" + MODEL).chat_stream(
        [{"role": "user", "content": "hi"}], on_delta=lambda _t: None)
    assert gemini.seen[-1]["body"]["generationConfig"]["thinkingConfig"] == {"includeThoughts": True}


def _session(monkeypatch, tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "notes.txt").write_text("alpha\n", encoding="utf-8")
    s = ConversationalSession(HarnessConfig(driver="stub-oracle-v2", state_dir=tempfile.mkdtemp(),
                                            repo=str(repo)))
    s.pilot = prov.build_pilot("gemini:" + MODEL)
    return s


def test_tool_call_signature_round_trips(gemini, monkeypatch, tmp_path):
    gemini.script = [[_call("read_file", {"path": "notes.txt"}, "SIG-neon-1")], [_text("It says alpha.")]]
    s = _session(monkeypatch, tmp_path)
    events = list(s.send("Read notes.txt."))
    assert not [e for e in events if e.kind == "error"]
    assert len(gemini.seen) == 2
    calls = [p for c in gemini.seen[1]["body"]["contents"] if c["role"] == "model"
             for p in c["parts"] if "functionCall" in p]
    assert calls == [{"functionCall": {"name": "read_file", "args": {"path": "notes.txt"}},
                      "thoughtSignature": "SIG-neon-1"}]
    replies = [p["functionResponse"] for c in gemini.seen[1]["body"]["contents"]
               for p in c["parts"] if "functionResponse" in p]
    assert replies and replies[0]["name"] == "read_file"


def test_mid_stream_rate_limit_waits_and_retries_the_step(gemini, monkeypatch, tmp_path):
    monkeypatch.setenv(RATE_LIMIT_WAIT_ENV, "1800")
    waits = []
    monkeypatch.setattr(StreamFaultWaits, "pause", staticmethod(lambda _s, seconds: waits.append(seconds)))
    gemini.script = [[_text("Working on", finish=""), RATE_LIMIT_FRAME], [_text("Done.")]]
    s = _session(monkeypatch, tmp_path)
    events = list(s.send("Say done."))
    assert not [e for e in events if e.kind == "error"]
    assert len(gemini.seen) == 2 and waits == [15.0]
    assert [e for e in events if e.kind == "message"][-1].data["text"] == "Done."


def test_rate_limit_before_the_stream_waits_in_the_driver(gemini, monkeypatch):
    monkeypatch.setenv(RATE_LIMIT_WAIT_ENV, "1800")
    gemini.script = [429, 429, [_text("Done.")]]
    driver = prov.build_pilot("gemini:" + MODEL)
    sleeps = []
    driver._sleep = sleeps.append
    resp = driver.chat_stream([{"role": "user", "content": "hi"}], on_delta=lambda _t: None)
    assert resp.text == "Done." and not resp.error
    assert len(gemini.seen) == 3 and sum(sleeps) >= 45.0


def test_exec_flags_drive_the_native_route(gemini, monkeypatch, tmp_path):
    monkeypatch.setenv("KIT_GEMINI_KEY", "kit-key")
    monkeypatch.delenv(GEMINI_BASE_URL_ENV)
    monkeypatch.setenv("PUPPETMASTER_MODELS_PATH", str(tmp_path / "models.json"))
    gemini.script = [[_text("All done.")]]
    events = tmp_path / "events.jsonl"
    repo = tmp_path / "work"
    repo.mkdir()
    code = exec_cmd.run_exec([
        "--gemini-base-url", gemini.url, "--model", MODEL, "--api-key-env", "KIT_GEMINI_KEY",
        "--reasoning-effort", "xhigh", "--repo", str(repo), "--events", str(events), "Say all done."])
    assert code == 0
    seen = gemini.seen[-1]
    assert seen["key"] == "kit-key"
    assert seen["path"].startswith("/v1beta/models/%s:streamGenerateContent" % MODEL)
    assert seen["body"]["generationConfig"]["thinkingConfig"]["thinkingLevel"] == "XHIGH"
    assert "thinkingBudget" not in json.dumps(seen["body"])
    kinds = [json.loads(line)["kind"] for line in events.read_text(encoding="utf-8").splitlines()]
    assert "message" in kinds


def test_exec_refuses_both_routes(capsys):
    code = exec_cmd.run_exec(["--endpoint", "http://x/v1", "--gemini-base-url", "http://y",
                              "--model", MODEL, "task"])
    assert code == 2
    assert "not both" in capsys.readouterr().err
