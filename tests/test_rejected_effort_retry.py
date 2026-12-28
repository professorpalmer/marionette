"""A server that refuses the sent reasoning effort gets an accepted level.

llama-server, vLLM and OpenAI list the levels they take when they refuse one.
The turn retries once at the strongest listed level below the sent one, then
once with no effort field, and the pilot keeps what it learned.
"""

from __future__ import annotations

import json
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.reasoning_effort import rejected_effort_levels, weaker_listed_level
from pmharness.drivers.openai_compat import OpenAICompatDriver

LLAMA = "reasoning effort max is not supported; supported levels: low, high, xhigh"
OPENAI = ('{"error":{"message":"Unsupported value: \'reasoning_effort\' does not support \'max\' '
          'with this model. Supported values are: \'low\', \'medium\', and \'high\'.",'
          '"param":"reasoning_effort","code":"unsupported_value"}}')
VLLM = '{"object":"error","message":"reasoning_effort is invalid","supported": ["none", "low"]}'


@pytest.mark.parametrize("text,levels,target", [
    (LLAMA, ("low", "high", "xhigh"), "xhigh"),
    (OPENAI, ("low", "medium", "high"), "high"),
    (VLLM, ("none", "low"), "low"),
    # A refusal of the effort with no list: drop the field, no clamp.
    ("reasoning_effort values not supported: [max]", (), None),
    ("unsupported levels: max for reasoning_effort", (), None),
])
def test_the_listed_levels_are_read(text, levels, target):
    assert rejected_effort_levels("HTTP 400: " + text) == levels
    assert weaker_listed_level("max", levels) == target



class _Server(BaseHTTPRequestHandler):
    refuse: tuple = ()
    seen: list = []

    def log_message(self, *_a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
        type(self).seen.append(body)
        effort = body.get("reasoning_effort")
        if effort in self.refuse:
            data = json.dumps({"error": {"message": "reasoning effort %s is not supported; "
                                                    "supported levels: low, high, xhigh" % effort,
                                         "type": "invalid_request_error"}}).encode()
            self.send_response(400)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for frame in ({"choices": [{"index": 0, "delta": {"role": "assistant", "content": "Done."}}]},
                      {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                       "usage": {"prompt_tokens": 5, "completion_tokens": 1}}):
            self.wfile.write(b"data: " + json.dumps(frame).encode() + b"\n\n")
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()


@pytest.fixture
def server():
    _Server.refuse, _Server.seen = (), []
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Server)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        yield _Server, "http://127.0.0.1:%d/v1" % httpd.server_address[1]
    finally:
        httpd.shutdown()
        httpd.server_close()


def _session(url, tmp_path):
    s = ConversationalSession(HarnessConfig(driver="stub-oracle-v2", state_dir=tempfile.mkdtemp(),
                                            repo=str(tmp_path)))
    s.pilot = OpenAICompatDriver(name="local", model="m", base_url=url, api_key_env="",
                                 extra_body={"reasoning_effort": "max"}, allow_keyless=True)
    return s


@pytest.mark.parametrize("refuse,sent", [
    (("max",), ["max", "xhigh"]),
    (("max", "xhigh"), ["max", "xhigh", None]),
])
def test_the_turn_answers_at_an_accepted_level(server, tmp_path, refuse, sent):
    handler, url = server
    handler.refuse = refuse
    s = _session(url, tmp_path)
    events = list(s.send("Say done."))
    assert not [e for e in events if e.kind == "error"], [e.data for e in events if e.kind == "error"]
    assert [b.get("reasoning_effort") for b in handler.seen] == sent
    # The next turn sends the accepted form at once.
    list(s.send("Again."))
    assert handler.seen[-1].get("reasoning_effort") == sent[-1]
