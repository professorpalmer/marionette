"""Tests for mid-turn steering (out-of-band user messages) backend functionality."""
import json
import os
import threading
import tempfile
import urllib.request
import urllib.error
from http.server import ThreadingHTTPServer

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession



class _SteeringPilot:
    def __init__(self, session):
        self.session = session
        self.calls = 0

    def complete(self, prompt, *, system=None):
        from pmharness.drivers.openai_compat import DriverResponse
        self.calls += 1
        if self.calls == 1:
            # Enqueue a steer mid-turn
            self.session.enqueue_steer("Pay attention to the formatting rules please.")
            txt = '{"say":"Starting initial check...","actions":[{"kind":"read_file","path":"AGENTS.md"}]}'
        else:
            txt = '{"say":"Done checking files.","actions":[]}'
        return DriverResponse(text=txt, tokens_out=10, latency_ms=1.0)


def test_drive_turn_with_mid_turn_steer():
    cfg = HarnessConfig(driver="stub-oracle-v2", state_dir=tempfile.mkdtemp())
    s = ConversationalSession(cfg)
    s.pilot = _SteeringPilot(s)
    
    events = list(s.send("Let's audit the repository"))
    
    # Assert steer event was emitted
    kinds = [e.kind for e in events]
    assert "steer" in kinds
    assert kinds[-1] == "assistant_done"
    
    # Steer is a first-class user message (not piggybacked into tool output).
    found_steer = False
    for msg in s._history:
        if msg["role"] == "user" and "Pay attention to the formatting rules please." in (msg.get("content") or ""):
            assert "[OUT-OF-BAND USER MESSAGE" not in msg["content"]
            found_steer = True
            break
    assert found_steer, "first-class steer user message was not found in history"

    # Compatibility: legacy OUT-OF-BAND markers in old history remain readable
    # but are not written on the happy path.
    assert not any(
        "[OUT-OF-BAND USER MESSAGE" in str(m.get("content") or "")
        for m in s._history
    )


class _FinalizingPilot:
    """First call yields NO actions (the model is finalizing its answer). A steer
    is enqueued at that exact moment -- there is no tool result to piggyback on, so
    the finalization-time drain must deliver it as a next-turn user message and
    re-ask the model rather than terminating. The second call (after the steer is
    delivered) finishes cleanly."""
    def __init__(self, session):
        self.session = session
        self.calls = 0

    def complete(self, prompt, *, system=None):
        from pmharness.drivers.openai_compat import DriverResponse
        self.calls += 1
        if self.calls == 1:
            # The model is done talking and emits no actions; a steer arrives now.
            self.session.enqueue_steer("Actually, also check the README.")
            txt = '{"say":"Here is my answer.","actions":[]}'
        else:
            txt = '{"say":"Acknowledged, checked the README.","actions":[]}'
        return DriverResponse(text=txt, tokens_out=10, latency_ms=1.0)


def test_steer_during_finalization_reasks_model():
    cfg = HarnessConfig(driver="stub-oracle-v2", state_dir=tempfile.mkdtemp())
    s = ConversationalSession(cfg)
    s.pilot = _FinalizingPilot(s)

    events = list(s.send("Give me your final answer"))
    kinds = [e.kind for e in events]

    # The steer must surface and the model must be re-asked (two pilot calls),
    # not terminated on the first no-action turn.
    assert "steer" in kinds, "the steer must surface as an event"
    assert s.pilot.calls == 2, "the model must be re-asked after the finalization-time steer"
    assert kinds[-1] == "assistant_done", "the run must still end cleanly after delivery"

    # The steer must be delivered as a genuine next-turn user message.
    found_steer = False
    for msg in s._history:
        if msg["role"] == "user" and "Actually, also check the README." in msg.get("content", ""):
            assert "[OUT-OF-BAND USER MESSAGE" not in msg["content"]
            found_steer = True
    assert found_steer, "the finalization-time steer was not delivered as a user message"

    # No steer may be left stranded as pending.
    assert s.drain_steer() == [], "the steer must not remain pending"



def test_steer_defers_when_tool_pair_unanswered():
    """Mid-tool / unpaired calls must keep the steer pending — no user wedge."""
    cfg = HarnessConfig(driver="stub-oracle-v2", state_dir=tempfile.mkdtemp())
    s = ConversationalSession(cfg)
    s._history = [
        {"role": "system", "content": "sys"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "t1", "type": "function",
                 "function": {"name": "list_dir", "arguments": "{}"}},
                {"id": "t2", "type": "function",
                 "function": {"name": "list_dir", "arguments": "{}"}},
            ],
        },
        {"role": "tool", "tool_call_id": "t1", "content": "partial"},
    ]
    before = list(s._history)
    s.enqueue_steer("do not wedge me")
    events = list(s._check_and_inject_steer())
    assert events == []
    assert s._steer_pending is True
    assert s.drain_steer() == ["do not wedge me"]
    assert s._history == before
    assert not any(
        "do not wedge me" in str(m.get("content") or "") for m in s._history
    )



def test_api_session_steer_image_path_traversal_blocked(tmp_path, owned_server):
    """Steer image attachments must be validated like queue/chat/run."""
    import harness.server as srv
    import tempfile

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.Handler)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()


    try:
        bad_path = os.path.join(tempfile.gettempdir(), "steer_bad_outside.png")
        with open(bad_path, "wb") as f:
            f.write(b"fake png")

        req_bad = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/session/steer",
            data=json.dumps({"text": "look at this", "images": [bad_path]}).encode(),
            headers={"Content-Type": "application/json", "X-Harness-Token": srv._TOKEN},
            method="POST",
        )
        try:
            urllib.request.urlopen(req_bad, timeout=5)
            assert False, "should have been rejected with 400"
        except urllib.error.HTTPError as e:
            assert e.code == 400
            data = json.loads(e.read().decode())
            assert "Invalid image path" in data["error"]

        good_path = os.path.join(srv._UPLOAD_DIR, "steer_valid.png")
        os.makedirs(srv._UPLOAD_DIR, exist_ok=True)
        with open(good_path, "wb") as f:
            f.write(b"fake png")

        req_good = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/session/steer",
            data=json.dumps({"text": "adjust left", "images": [good_path]}).encode(),
            headers={"Content-Type": "application/json", "X-Harness-Token": srv._TOKEN},
            method="POST",
        )
        resp = urllib.request.urlopen(req_good, timeout=5)
        assert resp.status == 200
        assert json.loads(resp.read().decode())["ok"] is True
    finally:
        try:
            os.remove(bad_path)
        except OSError:
            pass
        try:
            os.remove(good_path)
        except OSError:
            pass
        httpd.shutdown()
