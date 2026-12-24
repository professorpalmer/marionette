"""Confirmed faults of the drivers, round 2."""
from __future__ import annotations

import io
import itertools
import json
import time
import urllib.error
import urllib.request
from types import SimpleNamespace

import pytest

from harness import credential_pool, vision
from harness.pilot_replacement import prepare_replacement
from harness.providers import build_pilot
from pmharness.drivers import http_pool
from pmharness.drivers.base import http_error_excerpt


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


def test_a_new_pilot_knows_which_findings_the_wiki_has(tmp_path):
    old = SimpleNamespace(harness_session_id="s", _session_findings=["a", "b"], _wiki_prepared_hwm=2)
    new = SimpleNamespace(harness_session_id="s", _session_findings=[], _wiki_prepared_hwm=0)
    prepare_replacement(old, new, "s", str(tmp_path), None, actions_snapshot=None)
    assert (new._session_findings, new._wiki_prepared_hwm) == (["a", "b"], 2)


@pytest.mark.parametrize("spec", [
    "anthropic: claude-opus-4-8", "anthropic :claude-opus-4-8", " anthropic : claude-opus-4-8\n"])
def test_spaces_around_the_colon_of_a_spec_are_not_in_the_model(monkeypatch, spec):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    plain, spaced = build_pilot("anthropic:claude-opus-4-8"), build_pilot(spec)
    assert (type(spaced), spaced.model, spaced.name) == (type(plain), "claude-opus-4-8", plain.name)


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


def _http_error(body: str) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://example.invalid", 429, "limit", {}, io.BytesIO(body.encode()))


def test_a_reset_time_that_the_cut_keeps_is_not_said_twice(monkeypatch):
    # From 2027-01-15T08:00:00Z. Each call is a little later, as on a real clock.
    ticks = itertools.count()
    monkeypatch.setattr(time, "time", lambda: 1_800_000_000 + next(ticks) / 1000)
    reset = "Resets at 2027-01-15T10:00:00Z"
    assert http_error_excerpt(_http_error("Quota exceeded. " + reset)) == "Quota exceeded. " + reset
    # A reset that the cut loses still goes first.
    long = http_error_excerpt(_http_error("Quota exceeded. " + "x" * 600 + " " + reset))
    assert long.startswith("Resets in 7199s. Quota exceeded.")


REQUEST_FAULT = "the address of the request is not valid"
PROXY_FAULT = "the proxy address in the environment is not valid"


@pytest.mark.parametrize("address,proxy,message", [
    ("http://exämple.invalid/v1?key=secret", "http://127.0.0.1:9", REQUEST_FAULT),
    ("http://usér:pw@example.invalid/v1", "http://127.0.0.1:9", REQUEST_FAULT),
    # The proxy is the fault here: Python refuses its port before it reads the host.
    ("http://exämple.invalid/v1", "http://127.0.0.1:port", PROXY_FAULT),
    ("https://exämple.invalid/v1", "http://127.0.0.1:port", PROXY_FAULT),
])
def test_a_host_that_is_not_ascii_is_not_blamed_on_the_proxy(monkeypatch, address, proxy, message):
    proxies = {"http": proxy, "https": proxy}
    monkeypatch.setattr(urllib.request, "getproxies", lambda: proxies)
    monkeypatch.setattr(urllib.request, "proxy_bypass", lambda _h: False)
    # Python refuses each address before it connects to this proxy.
    monkeypatch.setattr(http_pool, "_redirect_safe_opener",
                        urllib.request.build_opener(urllib.request.ProxyHandler(proxies)))
    for call in (http_pool.urlopen, http_pool.urlopen_once):
        with pytest.raises(ValueError) as caught:
            call(urllib.request.Request(address), timeout=2)
        assert str(caught.value) == message
