"""Regression tests: the Anthropic vision sidecar keeps every text block of a reply."""
import io
import json

from harness import vision as v

PNG = b"\x89PNG\r\n\x1a\n"


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _transcribe(monkeypatch, tmp_path, content):
    def fake_urlopen(req, timeout=None):
        return _Resp(json.dumps({"content": content,
                                 "usage": {"output_tokens": 3}}).encode())

    monkeypatch.setattr(v.http_pool, "urlopen", fake_urlopen)
    monkeypatch.setattr(v, "report_usage", lambda **k: None)
    monkeypatch.setattr(v.AnthropicVisionSidecar, "_key", lambda self: "sk-test")
    p = tmp_path / "shot.png"
    p.write_bytes(PNG + b"\0" * 20)
    return v.AnthropicVisionSidecar(model="claude-x").transcribe(str(p))


def test_all_text_blocks_are_joined(monkeypatch, tmp_path):
    res = _transcribe(monkeypatch, tmp_path, [
        {"type": "text", "text": "Part one."},
        {"type": "text", "text": " Part two."},
    ])
    assert res.error is None
    assert res.text == "Part one. Part two."


def test_thinking_block_is_still_skipped(monkeypatch, tmp_path):
    res = _transcribe(monkeypatch, tmp_path, [
        {"type": "thinking", "thinking": "hmm"},
        {"type": "text", "text": "Part one."},
        {"type": "text", "text": " Part two."},
    ])
    assert res.text == "Part one. Part two."


def test_single_text_block_is_unchanged(monkeypatch, tmp_path):
    res = _transcribe(monkeypatch, tmp_path, [
        {"type": "thinking", "thinking": "hmm"},
        {"type": "text", "text": "Only part."},
    ])
    assert res.error is None
    assert res.text == "Only part."
    assert res.tokens_out == 3


def test_no_text_block_gives_empty_text(monkeypatch, tmp_path):
    res = _transcribe(monkeypatch, tmp_path, [])
    assert res.error == "the vision model sent no text"
    assert res.text == ""
