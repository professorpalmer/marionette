"""A plain 429 cools one key for one model, not for every model."""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.request

import pytest

from harness import credential_pool as cp
from pmharness.drivers.openai_compat import OpenAICompatDriver


@pytest.fixture
def pool_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path))
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    cp.clear_pools_for_tests()
    yield tmp_path
    cp.clear_pools_for_tests()


def _two_keys():
    a = cp.add_api_key("openrouter", "sk-aaa-1111111111", label="a")
    b = cp.add_api_key("openrouter", "sk-bbb-2222222222", label="b")
    return a, b



class _FakeHTTPError(urllib.error.HTTPError):
    def __init__(self, code: int, body: str):
        super().__init__("https://example.test/v1/chat/completions", code, "err",
                         hdrs=None, fp=io.BytesIO(body.encode("utf-8")))


def test_driver_429_on_one_model_leaves_the_key_for_another(pool_dir, monkeypatch):
    a, b = _two_keys()
    ok_body = json.dumps({
        "choices": [{"message": {"content": "hi"}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1},
    }).encode("utf-8")

    class _Ok:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return ok_body

    seen = []

    def fake_urlopen(req, timeout=None):
        body = json.loads(req.data.decode("utf-8"))
        auth = req.get_header("Authorization") or ""
        seen.append((body["model"], auth.split()[-1]))
        if body["model"] == "kimi-k3" and a.access_token in auth:
            raise _FakeHTTPError(429, "rate limited for this model, retry after 7 seconds")
        return _Ok()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    def drv(model):
        return OpenAICompatDriver(name="or", model=model, base_url="https://example.test/v1",
                                  api_key_env="OPENROUTER_API_KEY")

    first = drv("kimi-k3").complete("ping")
    assert first.text == "hi", (first.error, seen)
    assert drv("deepseek-v4-pro").complete("ping").text == "hi"
    assert seen == [
        ("kimi-k3", a.access_token),
        ("kimi-k3", b.access_token),
        ("deepseek-v4-pro", a.access_token),
    ]
