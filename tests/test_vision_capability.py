"""One image-input rule for every provider, and a sidecar chain that falls back.

Every OpenCode Go and Zen pilot was text-only: the gate read the relay's
provider ``api_mode`` (``opencode_go``), not the protocol of the model. A
text-only pilot then had one sidecar and no fallback, so one failed VLM call
ended the turn as ``image_conversion_failed``.
"""
from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace

import pytest

import harness.vision as v
from harness import model_fetch, models_dev
from harness.providers import get_provider

REGISTRY = {
    "opencode-go": {"models": {
        "kimi-k3": {"modalities": {"input": ["text", "image"]}},
        "glm-5.3": {"modalities": {"input": ["text"]}},
        "qwen3.8-max": {"modalities": {"input": ["text", "image"]}},
        "gpt-5.6-luna": {"modalities": {"input": ["text", "image"]}},
    }},
    "openai": {"models": {"gpt-5.6-luna": {"modalities": {"input": ["text", "image"]}}}},
    "deepseek": {"models": {"deepseek-chat": {"modalities": {"input": ["text"]}}}},
}


@pytest.fixture
def sources(monkeypatch):
    """A fixed models.dev registry and an empty live catalog."""
    live = {}
    monkeypatch.setattr(models_dev, "_registry", lambda *, allow_network: REGISTRY)
    monkeypatch.setattr(model_fetch, "model_metadata",
                        lambda provider, slug: live.get((provider, slug)))
    return live



@pytest.mark.parametrize("model,native", [
    ("kimi-k3", True),
    ("qwen3.8-max", True),
    ("gpt-5.6-luna", True),
    ("glm-5.3", False),
])
def test_go_pilot_native_images_follow_the_model(sources, model, native):
    go = get_provider("opencode-go")
    assert v.pilot_supports_native_images(go, model=model) is native



def test_text_only_relay_mode_still_refuses(sources):
    provider = SimpleNamespace(name="opencode-go", api_mode="cli_only")
    assert v.pilot_supports_native_images(provider, model="kimi-k3") is False


@dataclass
class _Provider:
    name: str
    api_mode: str
    vision_model: str = ""
    base_url: str = "https://example.invalid/v1"

    def key_env(self):
        return f"{self.name.upper().replace('-', '_')}_KEY"


def test_go_only_setup_has_a_go_sidecar(monkeypatch):
    for env in ("HARNESS_VLM_REACH", "GEMINI_API_KEY", "OPENROUTER_API_KEY"):
        monkeypatch.delenv(env, raising=False)
    from harness import opencode_go
    monkeypatch.setattr("harness.providers.available_providers",
                        lambda: [_Provider("opencode-go", "opencode_go",
                                           base_url=opencode_go.BASE_URL)])
    sc = v.default_sidecar()
    assert isinstance(sc, v.OpenAICompatVisionSidecar)
    assert sc.model == opencode_go.VISION_SIDECAR_MODEL
    assert sc.base_url == opencode_go.driver_base_url()
    assert sc.extra_headers["User-Agent"] == opencode_go.USER_AGENT
    headers = sc._headers("k", {"messages": [{"role": "user", "content": "x"}]})
    assert headers["x-opencode-session"]




# The OpenCode Go live catalog lists image input as MIME types, not "image".
_GO_LIVE_MIMO = {
    "id": "mimo-v2.6-flash",
    "name": "MiMo-V2.6-Flash",
    "modalities": {"input": ["text", "image/jpeg", "image/png", "audio/mpeg"], "output": ["text"]},
}
