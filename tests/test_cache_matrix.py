"""Hermetic coverage for bench.cache_matrix (no live provider calls)."""
from __future__ import annotations

import json


from bench.cache_matrix import (
    build_protocol,
    run_dry,
)


# ---------------------------------------------------------------------------
# Dry-run protocol
# ---------------------------------------------------------------------------



# ---------------------------------------------------------------------------
# Model mismatch
# ---------------------------------------------------------------------------



# ---------------------------------------------------------------------------
# Native Codex JSONL parser + command shape
# ---------------------------------------------------------------------------



# ---------------------------------------------------------------------------
# Warmup-excluded hit rate
# ---------------------------------------------------------------------------



# ---------------------------------------------------------------------------
# Cost source / claim hygiene
# ---------------------------------------------------------------------------



# ---------------------------------------------------------------------------
# Negative control env restore + wire markers
# ---------------------------------------------------------------------------



# ---------------------------------------------------------------------------
# Fake Marionette driver arm receipt fields
# ---------------------------------------------------------------------------



def test_run_dry_helper_includes_fingerprint():
    protocol = build_protocol(
        turns=2, content_tokens=8, stable_prefix_tokens=96,
    )
    models = {
        "codex": "gpt-5.6-luna",
        "openrouter": "openai/gpt-5.6-luna",
        "cursor": "gpt-5.6-luna",
        "native_codex": "gpt-5.6-luna",
    }
    payload = run_dry(
        protocol=protocol,
        models=models,
        arms=["codex", "openrouter"],
        warmup_turns=1,
        allow_mismatch=False,
        cursor_agent_bin=None,
        native_codex_bin="codex",
    )
    assert payload["protocol_fingerprint"]["tools_count"] == 2
    assert payload["protocol_fingerprint"]["stable_prefix_tokens"] == 96
    assert payload["stable_prefix_tokens"] == 96
    assert payload["dry_protocol"]["stable_prefix_tokens"] == 96
    assert payload["dry_protocol"]["system"] == protocol["system"]
    assert "openrouter_api_key" in payload["preflight"]
    # Preflight must not expose secret values.
    assert "sk-" not in json.dumps(payload["preflight"])


# ---------------------------------------------------------------------------
# Live arm env forcing + Cursor fair protocol + error cache evidence
# ---------------------------------------------------------------------------
