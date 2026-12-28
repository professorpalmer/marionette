"""Vision sidecar wiring: image -> transcription -> prepended to driver context.
Offline-safe with a fake sidecar; the live VLM call is exercised separately.

Swarm execution is stubbed (execute_intent monkeypatched) so these tests verify
ONLY the vision-transcription wiring deterministically -- they must never spawn a
real in-process Puppetmaster worker (that blocks in _wait_for_worker on the demo
adapter and hangs the suite). The real swarm path is covered by the E2E tests.
"""
import base64
import tempfile
from pathlib import Path

import pytest
from harness.config import HarnessConfig
from harness.session import Session
from harness.vision import VisionResult
from harness.input_receipts import session_input_store


PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAEElEQVR4nGNocDgARAwQCgApDgYBH5bqCgAAAABJRU5ErkJggg=="
)


@pytest.fixture
def uploaded_image(tmp_path):
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    image = uploads / "shot.png"
    image.write_bytes(PNG)
    return image


class _FakeSidecar:
    name = "fake-vlm"
    def transcribe(self, path):
        return VisionResult(text="SCREENSHOT shows: AUTH_TOKEN field and a verify(jwt) function.",
                            tokens_out=12, model=self.name)


def _stub_execute_intent(monkeypatch):
    """Replace harness.session.execute_intent with a fake that returns a
    deterministic BridgeResult instead of driving real Puppetmaster."""
    from pmharness.bridge import BridgeResult
    import harness.session as sess

    def fake_execute_intent(intent, *, state_dir=None, worker_mode="subprocess", **_kwargs):
        # Accept cwd/repo/session_id/on_delta so per-runner workspace pinning
        # (and future kwargs) do not break this vision-only stub.
        return BridgeResult(
            job_id="job_fake", status="done", mode="analyze",
            num_artifacts=1, artifact_types=["finding"],
            summary="stub swarm result",
            artifacts=[{"type": "finding", "headline": "stub finding"}],
            adapter="demo",
        )
    monkeypatch.setattr(sess, "execute_intent", fake_execute_intent)


def test_session_transcribes_and_prepends(monkeypatch, uploaded_image):
    # patch transcribe_images to use the fake sidecar
    import harness.vision as v
    monkeypatch.setattr(v, "transcribe_images",
                        lambda paths, sidecar=None: [_FakeSidecar().transcribe(p) for p in paths])
    # stub swarm execution so we never spawn a real Puppetmaster worker
    _stub_execute_intent(monkeypatch)

    cfg = HarnessConfig(driver="stub-oracle-v2", reach="openrouter",
                        budget=3, state_dir=tempfile.mkdtemp(prefix="vh-"))
    s = Session(cfg)
    events = list(s.run("What secret is in this screenshot?", images=[str(uploaded_image)]))
    kinds = [e.kind for e in events]
    # a vision event was emitted
    assert "vision" in kinds
    vis = [e for e in events if e.kind == "vision" and "chars" in e.data]
    assert vis and vis[0].data["chars"] > 0
    # the loop still terminated
    assert kinds[-1] == "final"



def test_all_transcriptions_failed_stops_loudly(monkeypatch, uploaded_image):
    """Regression: if images were attached but EVERY transcription errors, the
    driver (text-only) must not silently answer as though no image was sent --
    that is a wrong answer dressed as a normal turn. The run must fail loudly and
    never reach the drive/swarm loop."""
    import harness.vision as v
    monkeypatch.setattr(v, "transcribe_images",
                        lambda paths, sidecar=None: [VisionResult(text="", error="vlm unavailable", model="fake") for _ in paths])
    # If we regressed and proceeded, this stub would let the swarm "succeed" --
    # so its absence from the event stream is what proves we bailed early.
    _stub_execute_intent(monkeypatch)

    cfg = HarnessConfig(driver="stub-oracle-v2", state_dir=tempfile.mkdtemp(prefix="vh-"))
    s = Session(cfg)
    events = list(s.run("What secret is in this screenshot?", images=[str(uploaded_image)]))
    kinds = [e.kind for e in events]

    assert "executing" not in kinds, "must not drive/swarm when all images failed"
    finals = [e for e in events if e.kind == "final"]
    assert finals and finals[-1].data.get("action") == "error"
    # the per-image error was still surfaced
    assert any(e.kind == "vision" and e.data.get("error") for e in events)


def test_conversational_send_all_transcriptions_failed_stops_loudly(monkeypatch, uploaded_image):
    """Parity with Session.run: ConversationalSession.send must fail loudly when
    every sidecar transcription errors (never continue as bare text-only)."""
    import harness.vision as v
    from harness.conversation import ConversationalSession

    transcribed = []
    def transcribe(paths, sidecar=None):
        transcribed.extend(paths)
        assert len(paths) == 1
        assert paths[0] != str(uploaded_image)
        assert Path(paths[0]).read_bytes() == PNG
        return [VisionResult(text="", error="vlm unavailable", model="fake")]
    monkeypatch.setattr(v, "transcribe_images", transcribe)
    monkeypatch.setattr(v, "pilot_supports_native_images", lambda *a, **k: False)

    cfg = HarnessConfig(driver="stub-oracle-v2", state_dir=tempfile.mkdtemp(prefix="vh-"))
    session = ConversationalSession(cfg)
    session._input_upload_root = str(uploaded_image.parent)
    class NoModel:
        def chat(self, *_a, **_k):
            pytest.fail("model must not run when all transcriptions fail")
        complete = chat
    session.pilot = NoModel()
    events = list(session.send("What is in this screenshot?", images=[str(uploaded_image)]))
    assert transcribed
    receipt, = session.input_receipts()
    assert receipt["original_text"] == "What is in this screenshot?"
    assert session_input_store(session).attachment(receipt["attachments"][0]["ref"]) == PNG
    kinds = [e.kind for e in events]

    assert "error" in kinds
    assert any(
        e.kind == "error" and "transcription" in (e.data.get("error") or "").lower()
        for e in events
    )
    assert "assistant_done" not in kinds
    assert not any(
        m.get("role") == "user" and "screenshot" in str(m.get("content") or "").lower()
        for m in session._history[1:]
    )



def test_conversational_send_native_multimodal_skips_sidecar(monkeypatch, uploaded_image):
    """Vision-capable pilots receive pixels in history, not transcription preamble."""
    import harness.vision as v
    from harness.conversation import ConversationalSession
    from pmharness.drivers.base import DriverResponse

    img = uploaded_image

    monkeypatch.setattr(v, "pilot_supports_native_images", lambda *a, **k: True)
    called = {"transcribe": 0}
    model_messages = []

    def _boom(*_a, **_k):
        called["transcribe"] += 1
        raise AssertionError("sidecar must not run on native path")

    monkeypatch.setattr(v, "transcribe_images", _boom)

    class _Pilot:
        model = "gpt-5.6-luna"
        supports_streaming = False

        def chat(self, messages, *, tools=None, system=None, **_k):
            model_messages.extend(messages)
            return DriverResponse(
                text='{"say":"ok","actions":[]}',
                tokens_in=1, tokens_out=1, latency_ms=1.0,
            )

        def complete(self, prompt, *, system=None, **_k):
            return self.chat([{"role": "user", "content": prompt}], system=system)

    cfg = HarnessConfig(driver="stub-oracle-v2", state_dir=tempfile.mkdtemp(prefix="vh-"))
    session = ConversationalSession(cfg)
    session._input_upload_root = str(img.parent)
    session.pilot = _Pilot()
    session._build_visible_tools_schema = lambda: []
    session._maybe_compact_history = lambda *a, **k: iter(())
    session._submit_housekeeping = lambda *a, **k: None

    events = list(session.send("describe", images=[str(img)]))
    assert called["transcribe"] == 0
    assert any(e.kind == "vision" and e.data.get("status") == "native" for e in events)
    user_msgs = [m for m in session._history if m.get("role") == "user"]
    assert user_msgs
    content = user_msgs[0]["content"]
    assert isinstance(content, list)
    assert content[0]["type"] == "text"
    assert "cannot see the image" not in content[0]["text"]
    image_part, = [p for p in content if p.get("type") == "image_url"]
    assert base64.b64decode(image_part["image_url"]["url"].split(",", 1)[1]) == PNG
    receipt, = session.input_receipts()
    assert receipt["status"] == "injected"
    assert user_msgs[0]["input_ids"] == [receipt["id"]]
    assert session_input_store(session).attachment(receipt["attachments"][0]["ref"]) == PNG
    assert any(m.get("role") == "user" and m["content"] == content for m in model_messages)


def test_anthropic_driver_maps_image_url_parts():
    from pmharness.drivers.anthropic import AnthropicDriver

    d = AnthropicDriver(name="t", model="claude-haiku-4-5", api_key_env="ANTHROPIC_API_KEY")
    body = d._build_body(
        [{
            "role": "user",
            "content": [
                {"type": "text", "text": "see"},
                {"type": "image_url", "image_url": {
                    "url": "data:image/jpeg;base64,xyz",
                }},
            ],
        }],
        tools=None,
        system=None,
    )
    blocks = body["messages"][0]["content"]
    assert blocks[0] == {"type": "text", "text": "see"}
    assert blocks[1]["type"] == "image"
    assert blocks[1]["source"]["media_type"] == "image/jpeg"
    assert blocks[1]["source"]["data"] == "xyz"
