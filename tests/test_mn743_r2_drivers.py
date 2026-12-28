"""Confirmed faults of the drivers, round 2."""
from __future__ import annotations

import io
import json
import urllib.error
import urllib.request

import pytest

from harness import credential_pool, vision
from harness.providers import build_pilot


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path / "state"))
    credential_pool.clear_pools_for_tests()
    yield
    credential_pool.clear_pools_for_tests()



def test_a_colon_inside_a_model_id_stays(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    for spec in ("qwen/qwen3-coder:free", "openrouter:qwen/qwen3-coder:free"):
        assert build_pilot(spec).model == "qwen/qwen3-coder:free"


@pytest.mark.parametrize("content", ["", None, " \n", [], [{"type": "reasoning", "text": "let me think"}]])
def test_an_empty_reply_about_an_image_goes_to_the_next_sidecar(monkeypatch, tmp_path, content):
    image = tmp_path / "a.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n")
    monkeypatch.setenv("READER_KEY", "k")
    replies = {"empty": content, "good": "A cat."}

    def answer(req, **_k):
        text = replies[json.loads(req.data)["model"]]
        reply = {"choices": [{"message": {"content": text}}], "usage": {"completion_tokens": 7}}
        return io.BytesIO(json.dumps(reply).encode())

    monkeypatch.setattr(urllib.request, "urlopen", answer)
    empty, good = (vision.OpenAICompatVisionSidecar(
        model=model, base_url="https://example.invalid", api_key_env="READER_KEY") for model in replies)
    alone = empty.transcribe(str(image))
    assert (alone.error, alone.tokens_out) == ("the vision model sent no text", 7)
    monkeypatch.setattr(vision, "sidecar_candidates", lambda: [empty, good])
    [result] = vision.transcribe_images([str(image)])
    assert (result.text, result.error) == ("A cat.", None)



REQUEST_FAULT = "the address of the request is not valid"
PROXY_FAULT = "the proxy address in the environment is not valid"
