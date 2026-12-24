from __future__ import annotations

from types import SimpleNamespace

import pytest

from harness import billing_envelope, vision
from harness.api.usage import post_usage
from harness.send_image_prep import prepare_turn_images


@pytest.fixture(autouse=True)
def _scratch_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path / "state"))


@pytest.mark.parametrize("body", [
    {"cap_usd": -5},
    {"auto_reload": {"enabled": True, "amount_usd": -5}},
])
def test_negative_amount_is_refused_and_nothing_is_stored(body):
    assert post_usage({"cap_usd": 20, "auto_reload_amount_usd": 3})[0] == 200
    before = billing_envelope.load_envelope()

    status, reply = post_usage(body)

    assert status == 400
    assert "zero or more" in reply["error"]
    assert billing_envelope.load_envelope() == before


def test_zero_cap_is_still_allowed():
    status, reply = post_usage({"cap_usd": 0})
    assert status == 200
    assert reply["envelope"]["cap"] == 0.0


@pytest.mark.parametrize("month", [None, "2001-01"])
def test_negative_cap_from_an_old_file_does_not_block(month):
    billing_envelope.save_envelope({
        "month": month or billing_envelope.month_key(),
        "cap_usd": -5.0,
        "auto_reload": {"enabled": True, "amount_usd": -5.0},
    })
    snap = billing_envelope.observe_spend(1.0)
    assert snap["cap"] is None
    assert snap["blocked"] is False
    assert snap["auto_reload"]["amount"] == 0.0
    assert snap["last_reload"] is None


@pytest.mark.parametrize("bad", [-1.0, float("nan"), None])
def test_bad_spend_reading_keeps_the_recorded_spend(bad):
    billing_envelope.observe_spend(4.0)
    assert billing_envelope.observe_spend(bad)["spent_usd"] == 4.0


def _prepare(monkeypatch, texts):
    """Run the sidecar path; return (events, result)."""
    monkeypatch.setattr(vision, "pilot_supports_native_images", lambda *a, **k: False)
    monkeypatch.setattr(vision, "transcribe_images",
                        lambda paths: [vision.VisionResult(text, model="fake") for text in texts])
    session = SimpleNamespace(config=SimpleNamespace(driver=""), pilot=SimpleNamespace(model="m"))
    images = [f"{n}.png" for n in range(len(texts))]
    events = []
    steps = prepare_turn_images(session, "what is this?", images)
    while True:
        try:
            events.append(next(steps))
        except StopIteration as stop:
            return events, stop.value


@pytest.mark.parametrize("text", ["", " \n", None])
def test_empty_transcription_stops_the_turn(monkeypatch, text):
    events, result = _prepare(monkeypatch, [text])
    assert result is None
    assert events[-1].kind == "error"
    assert "transcription(s) failed" in events[-1].data["error"]
    assert events[-2].data == {"path": "0.png", "error": "the vision model returned no text"}


def test_empty_transcription_beside_a_good_one_is_reported(monkeypatch):
    events, (message, native) = _prepare(monkeypatch, ["", "a red square"])
    assert native == []
    assert "[Image: 1.png]\na red square" in message
    assert "0.png" not in message
    assert [e.data["path"] for e in events if e.data.get("error")] == ["0.png"]
