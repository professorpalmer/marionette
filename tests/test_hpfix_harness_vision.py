"""Regression tests: the Anthropic vision sidecar fits an image before it sends it."""
import base64
import io
import json

from harness import image_fit
from harness import vision as v

PNG = b"\x89PNG\r\n\x1a\n"


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _capture(monkeypatch):
    sent = []

    def fake_urlopen(req, timeout=None):
        sent.append(json.loads(req.data))
        return _Resp(json.dumps({"content": [{"type": "text", "text": "ok"}],
                                 "usage": {"output_tokens": 1}}).encode())

    monkeypatch.setattr(v.http_pool, "urlopen", fake_urlopen)
    monkeypatch.setattr(v, "report_usage", lambda **k: None)
    monkeypatch.setattr(v.AnthropicVisionSidecar, "_key", lambda self: "sk-test")
    return sent


def _image_block(body):
    return body["messages"][0]["content"][1]["source"]


def _write(tmp_path, size):
    p = tmp_path / "shot.png"
    p.write_bytes(PNG + b"\0" * (size - len(PNG)))
    return str(p)


def test_large_image_is_downscaled_before_send(monkeypatch, tmp_path):
    sent = _capture(monkeypatch)
    monkeypatch.setattr(image_fit, "_fit_with_sips", lambda data: b"\xff\xd8small")
    path = _write(tmp_path, image_fit.MAX_INLINE_IMAGE_BYTES + 1024)
    res = v.AnthropicVisionSidecar(model="claude-x").transcribe(path)
    assert res.error is None
    src = _image_block(sent[0])
    assert base64.b64decode(src["data"]) == b"\xff\xd8small"
    assert src["media_type"] == "image/jpeg"


def test_large_image_without_resize_tool_is_refused(monkeypatch, tmp_path):
    sent = _capture(monkeypatch)
    monkeypatch.setattr(image_fit, "_fit_with_sips", lambda data: None)
    monkeypatch.setattr(image_fit, "_fit_with_pillow", lambda data: None)
    size = image_fit.MAX_INLINE_IMAGE_BYTES + 1024
    path = _write(tmp_path, size)
    res = v.AnthropicVisionSidecar(model="claude-x").transcribe(path)
    assert sent == []
    assert res.text == ""
    assert res.error == image_fit.image_too_large_text(size, "shot.png")


def test_small_image_is_sent_unchanged(monkeypatch, tmp_path):
    sent = _capture(monkeypatch)
    path = _write(tmp_path, 2048)
    res = v.AnthropicVisionSidecar(model="claude-x").transcribe(path)
    assert res.error is None and res.text == "ok"
    src = _image_block(sent[0])
    with open(path, "rb") as f:
        assert base64.b64decode(src["data"]) == f.read()
    assert src["media_type"] == "image/png"
