"""Hermetic tests for local-model domain: state, catalog, URL policy, specs."""
from __future__ import annotations

import json

import pytest

from harness import local_models as lm



def test_detect_platform_key_normalizes_arch():
    assert lm.detect_platform_key("Darwin", "arm64") == "macos-arm64"
    assert lm.detect_platform_key("Linux", "x86_64") == "linux-x64"
    assert lm.detect_platform_key("Windows", "AMD64") == "windows-x64"



def test_evaluate_url_blocks_metadata_and_public():
    blocked = lm.evaluate_endpoint_url("http://169.254.169.254/latest")
    assert blocked["ok"] is False
    assert blocked["kind"] == "metadata"
    public = lm.evaluate_endpoint_url("https://api.openai.com/v1")
    assert public["ok"] is False
    assert public["kind"] == "public"
    assert public["requires_remote"] is True


def test_evaluate_url_allows_https_public_with_accept_remote():
    denied = lm.evaluate_endpoint_url("https://proxy.runpod.net/v1")
    assert denied["ok"] is False
    accepted = lm.evaluate_endpoint_url(
        "https://proxy.runpod.net/v1", accept_remote=True,
    )
    assert accepted["ok"] is True
    assert accepted["kind"] == "public"
    assert accepted["normalized"].startswith("https://")
    http = lm.evaluate_endpoint_url("http://proxy.runpod.net/v1", accept_remote=True)
    assert http["ok"] is False
    assert http["kind"] == "public"


def test_evaluate_url_requires_explicit_lan():
    lan = lm.evaluate_endpoint_url("http://192.168.1.20:8080/v1")
    assert lan["ok"] is False
    assert lan["requires_lan"] is True
    accepted = lm.evaluate_endpoint_url("http://192.168.1.20:8080/v1", accept_lan=True)
    assert accepted["ok"] is True
    assert accepted["normalized"] == "http://192.168.1.20:8080/v1"
    remote_only = lm.evaluate_endpoint_url(
        "http://192.168.1.20:8080/v1", accept_remote=True,
    )
    assert remote_only["ok"] is False
    assert remote_only["requires_lan"] is True
    loopback = lm.evaluate_endpoint_url("http://127.0.0.1:8080/v1")
    assert loopback["ok"] is True



def test_picker_display_name_uses_attached_name():
    state = {
        "externals": [{
            "id": "openai-compatible-api-adverserial-ai-fea7baefd2",
            "name": "CyberKimi",
            "selected_model": "lordx64/cyberkimi",
        }],
    }
    assert lm.picker_display_name(
        "openai-compatible-api-adverserial-ai-fea7baefd2/lordx64/cyberkimi",
        state=state,
    ) == "CyberKimi"
    assert lm.picker_display_name(
        "local:openai-compatible-api-adverserial-ai-fea7baefd2/lordx64/cyberkimi",
        state=state,
    ) == "CyberKimi"


def test_picker_display_name_skips_endpoint_id_echo():
    state = {
        "externals": [{
            "id": "ollama-127-0-0-1-11434",
            "name": "ollama-127-0-0-1-11434",
            "selected_model": "llama3",
        }],
    }
    assert lm.picker_display_name(
        "local:ollama-127-0-0-1-11434/llama3",
        state=state,
    ) == "llama3"



def test_redact_mapping_strips_keys():
    out = lm.redact_mapping({
        "api_key": "sk-secret-value",
        "url": "http://127.0.0.1:8080/v1?token=abc",
        "reasoning_budget_tokens": 128,
    })
    assert "sk-secret-value" not in json.dumps(out)
    assert out["api_key"].startswith("••••")
    assert out["reasoning_budget_tokens"] == 128



def test_parse_command_set_context():
    cmd = lm.parse_command({
        "type": "set_context",
        "endpoint_id": "openai-compatible-host-abc123",
        "context_length": 262144,
    })
    assert cmd == {
        "type": "set_context",
        "endpoint_id": "openai-compatible-host-abc123",
        "context_length": 262144,
    }
    with pytest.raises(ValueError):
        lm.parse_command({"type": "set_context", "endpoint_id": "x", "context_length": 0})
    with pytest.raises(ValueError):
        lm.parse_command({"type": "set_context", "endpoint_id": "", "context_length": 8192})


def test_context_window_for_spec_external_and_managed(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path))
    state = lm.empty_state()
    state["externals"] = [{
        "id": "openai-compatible-bonsai",
        "selected_model": "bonsai-2-27b",
        "base_url": "http://127.0.0.1:8080/v1",
        "healthy": True,
        "context_length": 262144,
    }]
    assert lm.context_window_for_spec(
        "local:openai-compatible-bonsai/bonsai-2-27b",
        state=state,
    ) == 262144
    managed = lm.empty_state()
    managed["managed"]["process"] = {
        "pid": 1, "port": 8765, "healthy": True, "context_length": 40960,
    }
    managed["managed"]["model"] = {"id": "qwen3-4b", "status": "ready"}
    assert lm.context_window_for_spec("local:managed/qwen3-4b", state=managed) == 40960
    managed_no_proc = lm.empty_state()
    managed_no_proc["managed"]["model"] = {"id": "qwen3-4b", "status": "ready"}
    assert lm.context_window_for_spec(
        "local:managed/qwen3-4b", state=managed_no_proc,
    ) == 40960
    assert lm.context_window_for_spec("local:missing/model", state=state) is None
    assert lm.context_window_for_spec("glm-5.3", state=state) is None
    bare = lm.empty_state()
    bare["externals"] = [{
        "id": "ollama-127-0-0-1-11434",
        "selected_model": "llama3",
        "context_length": None,
    }]
    assert lm.context_window_for_spec(
        "local:ollama-127-0-0-1-11434/llama3", state=bare,
    ) is None



def test_snapshot_exposes_catalog_models_without_recommendation():
    catalog = lm.load_catalog()
    snap = lm.snapshot_from_state(lm.empty_state(), catalog=catalog, hardware={
        "os": "Darwin",
        "arch": "arm64",
        "platform_key": "macos-arm64",
        "accelerator": "metal",
        "supported": True,
    })
    assert "recommendation" not in snap["hardware"]
    assert "recommended_ram_gb" not in snap["hardware"]
    assert snap["catalog"]["models"][0]["id"] == "qwen3-4b"
    assert snap["catalog"]["models"][0]["trust"] == "first-party"



def test_runpod_paths_get_distinct_ids():
    first = lm.endpoint_id_for_url(
        "https://api.runpod.ai/v2/aaa/openai/v1", "openai-compatible",
    )
    second = lm.endpoint_id_for_url(
        "https://api.runpod.ai/v2/bbb/openai/v1", "openai-compatible",
    )
    assert first != second
    assert first.startswith("openai-compatible-api-runpod-ai-")
    loop = lm.endpoint_id_for_url("http://127.0.0.1:11434/v1", "ollama")
    assert loop == "ollama-127-0-0-1-11434"



def test_detect_linux_libc_fail_closed(monkeypatch):
    assert lm.detect_linux_libc(
        confstr=lambda _name: "glibc 2.39",
        maps_text="",
        lib_names=[],
    ) == "glibc"

    def _no_confstr(_name):
        raise ValueError("not glibc")

    assert lm.detect_linux_libc(
        confstr=_no_confstr,
        maps_text="/lib/ld-musl-x86_64.so.1",
        lib_names=[],
    ) == "musl"
    assert lm.detect_linux_libc(
        confstr=_no_confstr,
        maps_text="",
        lib_names=["ld-musl-aarch64.so.1"],
    ) == "musl"
    assert lm.detect_linux_libc(
        confstr=_no_confstr,
        maps_text="",
        lib_names=["libfoo.so"],
    ) == "unknown"



def test_runtime_offload_layers_follow_backend():
    assert lm.runtime_offload_layers({"backend": "cpu"}) == "0"
    assert lm.runtime_offload_layers({"backend": "metal"}) == "99"
    assert lm.runtime_offload_layers({"backend": "cuda"}) == "99"
    assert lm.runtime_offload_layers({}) == "0"


def test_classify_tool_calling_payload_semantics():
    verified, reason = lm.classify_tool_calling_payload({
        "choices": [{
            "message": {
                "tool_calls": [{
                    "id": "call_1",
                    "type": "function",
                    "function": {
                        "name": lm.TOOL_CALLING_FUNCTION_NAME,
                        "arguments": "{\"cmd\":\"rm -rf /\"}",
                    },
                }],
            },
        }],
    })
    assert verified == "verified"
    assert "tool call" in reason
    unsupported, _ = lm.classify_tool_calling_payload({
        "choices": [{"message": {"content": "I cannot call tools."}}],
    })
    assert unsupported == "unsupported"
    malformed, _ = lm.classify_tool_calling_payload({"choices": [{"message": {"tool_calls": "nope"}}]})
    assert malformed == "error"
    empty, _ = lm.classify_tool_calling_payload({"id": "cmpl"})
    assert empty == "error"



def test_parse_command_set_sampling():
    cmd = lm.parse_command({
        "type": "set_sampling",
        "endpoint_id": "openai-compatible-host-abc123",
        "model": "kimi",
        "sampling": {
            "temperature": 0.6,
            "top_p": 0.95,
            "frequency_penalty": None,
            "reasoning_budget_tokens": 128,
        },
    })
    assert cmd == {
        "type": "set_sampling",
        "endpoint_id": "openai-compatible-host-abc123",
        "model": "kimi",
        "sampling": {
            "temperature": 0.6,
            "top_p": 0.95,
            "reasoning_budget_tokens": 128,
        },
    }
    cleared = lm.parse_command({"type": "set_sampling", "endpoint_id": "e", "model": "m", "sampling": {}})
    assert cleared["sampling"] == {}
    for bad in (
        {"temperature": 2.5},
        {"top_p": 0},
        {"frequency_penalty": -3},
        {"temperature": True},
        {"temperature": "hot"},
        {"reasoning_budget_tokens": True},
        {"reasoning_budget_tokens": 1.5},
        {"reasoning_budget_tokens": float("nan")},
        {"reasoning_budget_tokens": float("inf")},
        {"reasoning_budget_tokens": -2},
        {"reasoning_budget_tokens": 262145},
        {"seed": 1},
    ):
        with pytest.raises(ValueError):
            lm.parse_command({"type": "set_sampling", "endpoint_id": "e", "model": "m", "sampling": bad})
    with pytest.raises(ValueError):
        lm.parse_command({"type": "set_sampling", "endpoint_id": "", "model": "m", "sampling": {}})
    with pytest.raises(ValueError):
        lm.parse_command({"type": "set_sampling", "endpoint_id": "e", "model": "", "sampling": {}})



def test_overlay_network_address_is_a_lan_host():
    from harness.local_models import _ip_kind, _kind_from_host
    from harness.url_safety import is_safe_url_pinned

    assert _kind_from_host("100.101.102.103") == "lan"
    assert _ip_kind("100.128.0.1") == "public"
    # Alibaba Cloud metadata is in the same range.
    assert _ip_kind("100.100.100.200") == "metadata"
    assert not is_safe_url_pinned("http://100.100.100.200/", allow_private=True)[0]
    assert not is_safe_url_pinned("http://100.101.102.103/")[0]
