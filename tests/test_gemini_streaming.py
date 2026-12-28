"""Hermetic tests for GeminiDriver.chat_stream (streamGenerateContent SSE)."""
import io
import json
from unittest.mock import patch

from pmharness.drivers.gemini import GeminiDriver


def _sse(chunks):
    """Encode a list of GenerateContent-shaped dicts as Gemini SSE bytes."""
    lines = []
    for chunk in chunks:
        lines.append(f"data: {json.dumps(chunk)}")
        lines.append("")
    return io.BytesIO(("\n".join(lines) + "\n").encode("utf-8"))


def _driver(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "fake-gemini-key")
    return GeminiDriver("gemini-3.5-flash", "gemini-3.5-flash")



def test_chat_stream_emits_reasoning_deltas(monkeypatch):
    d = _driver(monkeypatch)
    chunks = [
        {"candidates": [{"content": {"parts": [
            {"text": "Let me think…", "thought": True},
        ]}}]},
        {"candidates": [{"content": {"parts": [
            {"text": " more.", "thought": True},
            {"text": "Answer"},
        ], "role": "model"}, "finishReason": "STOP"}]},
    ]
    text_deltas = []
    reasoning = []
    with patch("urllib.request.urlopen", return_value=_sse(chunks)):
        resp = d.chat_stream(
            [{"role": "user", "content": "q"}],
            on_delta=lambda t: text_deltas.append(t),
            on_reasoning_delta=lambda t: reasoning.append(t),
        )

    assert reasoning == ["Let me think…", " more."]
    assert text_deltas == ["Answer"]
    assert resp.text == "Answer"
    assert resp.meta["reasoning"] == "Let me think… more."
