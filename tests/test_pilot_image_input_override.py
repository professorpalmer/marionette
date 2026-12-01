from __future__ import annotations

from harness import vision
from harness.exec_cmd import _parse


class _OpenAICompat:
    model = "gemini-4-neon"


def test_unknown_endpoint_model_is_text_only_without_the_flag(monkeypatch):
    monkeypatch.delenv(vision.PILOT_IMAGE_INPUT_ENV, raising=False)
    monkeypatch.setattr(vision, "model_image_input", lambda *a, **k: None)
    assert vision.pilot_supports_native_images(None, model="gemini-4-neon", pilot=_OpenAICompat()) is False


def test_stated_image_input_sends_pixels(monkeypatch):
    monkeypatch.setenv(vision.PILOT_IMAGE_INPUT_ENV, "1")
    monkeypatch.setattr(vision, "model_image_input", lambda *a, **k: None)
    assert vision.pilot_supports_native_images(None, model="gemini-4-neon", pilot=_OpenAICompat()) is True


def test_stated_text_only_wins_over_catalog(monkeypatch):
    monkeypatch.setenv(vision.PILOT_IMAGE_INPUT_ENV, "0")
    monkeypatch.setattr(vision, "model_image_input", lambda *a, **k: True)
    assert vision.pilot_supports_native_images(None, model="x", pilot=_OpenAICompat()) is False


def test_stub_pilot_never_takes_pixels(monkeypatch):
    class StubDriver:
        model = "m"

    monkeypatch.setenv(vision.PILOT_IMAGE_INPUT_ENV, "1")
    assert vision.pilot_supports_native_images(None, model="m", pilot=StubDriver()) is False


def test_exec_flag_parses():
    assert _parse(["t", "--image-input"]).image_input is True
    assert _parse(["t"]).image_input is False
