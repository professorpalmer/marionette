"""Spill registry: index spilled tool outputs and resolve them as spill:// URIs."""
import json
import os
import tempfile

from harness.context_budget import BudgetConfig, maybe_persist_result
from harness.internal_uri import (
    InternalUriContext,
    InternalUriError,
    is_internal_uri,
    parse_internal_uri,
    resolve_internal_uri,
    search_internal_uris,
)
from harness.spill_registry import (
    register_spill,
    resolve_spill,
    sweep_expired_spills,
)

import pytest

_GATE_FLOOR_CHARS = 12_500


def _seed_json_spill(tmpdir: str, session_id: str, tool_call_id: str, payload) -> str:
    results_dir = os.path.join(tmpdir, "pmharness-results")
    os.makedirs(results_dir, exist_ok=True)
    path = os.path.join(results_dir, f"{tool_call_id}.txt")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh)
    register_spill(tmpdir, session_id, tool_call_id, path, os.path.getsize(path))
    return path


    # TemporaryDirectory cleanup succeeding proves the handle is closed (Windows).



def test_spill_uri_resolves_full_content():
    with tempfile.TemporaryDirectory() as tmpdir:
        config = BudgetConfig(max_result_chars=10, turn_budget_chars=50)
        large = "line one\n" * 2000
        maybe_persist_result(large, "call_read", tmpdir, config, spill_session_id="sess1")

        ctx = InternalUriContext(state_dir=tmpdir)
        assert is_internal_uri("spill://sess1/call_read")
        resource = resolve_internal_uri("spill://sess1/call_read", ctx)
        assert resource.content == large

        sliced = resolve_internal_uri("spill://sess1/call_read:2-3", ctx)
        assert "[lines 2-3 of 2000]" in sliced.content



def test_spill_resolution_rejects_escaped_path():
    with tempfile.TemporaryDirectory() as tmpdir:
        outside = os.path.join(tmpdir, "secret.txt")
        with open(outside, "w", encoding="utf-8") as f:
            f.write("secret")
        # A poisoned db row pointing outside pmharness-results must not be served.
        register_spill(tmpdir, "sess1", "evil", outside, 6)
        ctx = InternalUriContext(state_dir=tmpdir)
        with pytest.raises(InternalUriError):
            resolve_internal_uri("spill://sess1/evil", ctx)



def test_search_state_finds_spills_without_store():
    with tempfile.TemporaryDirectory() as tmpdir:
        config = BudgetConfig(max_result_chars=10, turn_budget_chars=50)
        maybe_persist_result("q" * _GATE_FLOOR_CHARS, "call_find_me", tmpdir, config, spill_session_id="sess1")

        ctx = InternalUriContext(state_dir=tmpdir)
        # Scheme-scoped search must not require the Puppetmaster job store.
        out = search_internal_uris("find_me", ctx, scheme="spill")
        assert "spill://sess1/call_find_me" in out

        miss = search_internal_uris("no-such-spill", ctx, scheme="spill")
        assert "no internal URI matches" in miss


def test_sweep_removes_old_rows_and_files():
    import sqlite3
    import time as time_mod

    with tempfile.TemporaryDirectory() as tmpdir:
        results_dir = os.path.join(tmpdir, "pmharness-results")
        os.makedirs(results_dir, exist_ok=True)
        old_path = os.path.join(results_dir, "old.txt")
        with open(old_path, "w", encoding="utf-8") as f:
            f.write("old content")
        register_spill(tmpdir, "sess1", "old_call", old_path, 100)

        conn = sqlite3.connect(os.path.join(tmpdir, "spill_index.sqlite"))
        try:
            conn.execute(
                "UPDATE spills SET ts = ? WHERE tool_call_id = ?",
                (time_mod.time() - (86400 * 30), "old_call"),
            )
            conn.commit()
        finally:
            conn.close()

        new_path = os.path.join(results_dir, "new.txt")
        with open(new_path, "w", encoding="utf-8") as f:
            f.write("new content")
        register_spill(tmpdir, "sess1", "new_call", new_path, 50)

        removed = sweep_expired_spills(tmpdir, 7)
        assert removed == 1
        assert not os.path.isfile(old_path)
        assert os.path.isfile(new_path)
        assert resolve_spill(tmpdir, "sess1", "old_call") is None
        assert resolve_spill(tmpdir, "sess1", "new_call") is not None



class TestSpillJsonQuery:

    def test_resolve_object_slice_compact_json(self):
        payload = {"items": [{"id": "alpha", "n": 1}, {"id": "beta", "n": 2}]}
        with tempfile.TemporaryDirectory() as tmpdir:
            _seed_json_spill(tmpdir, "sess1", "call_json", payload)
            ctx = InternalUriContext(state_dir=tmpdir)
            resource = resolve_internal_uri(
                "spill://sess1/call_json?json=/items/0", ctx
            )
            assert resource.content_type == "application/json"
            assert resource.content == '{"id":"alpha","n":1}'

    def test_resolve_scalar_number_and_bool(self):
        payload = {"count": 42, "ok": True, "missing": None}
        with tempfile.TemporaryDirectory() as tmpdir:
            _seed_json_spill(tmpdir, "sess1", "call_json", payload)
            ctx = InternalUriContext(state_dir=tmpdir)
            assert resolve_internal_uri(
                "spill://sess1/call_json?json=/count", ctx
            ).content == "42"
            assert resolve_internal_uri(
                "spill://sess1/call_json?json=/ok", ctx
            ).content == "true"
            assert resolve_internal_uri(
                "spill://sess1/call_json?json=/missing", ctx
            ).content == "null"

    def test_empty_pointer_returns_whole_document(self):
        payload = {"items": []}
        with tempfile.TemporaryDirectory() as tmpdir:
            _seed_json_spill(tmpdir, "sess1", "call_json", payload)
            ctx = InternalUriContext(state_dir=tmpdir)
            resource = resolve_internal_uri("spill://sess1/call_json?json=", ctx)
            assert resource.content == '{"items":[]}'

    def test_rejects_missing_key_and_bad_index(self):
        payload = {"items": [{"id": "only"}]}
        with tempfile.TemporaryDirectory() as tmpdir:
            _seed_json_spill(tmpdir, "sess1", "call_json", payload)
            ctx = InternalUriContext(state_dir=tmpdir)
            with pytest.raises(InternalUriError, match="key not found"):
                resolve_internal_uri("spill://sess1/call_json?json=/nope", ctx)
            with pytest.raises(InternalUriError, match="out of range"):
                resolve_internal_uri("spill://sess1/call_json?json=/items/9", ctx)
            with pytest.raises(InternalUriError, match="invalid json pointer array index"):
                resolve_internal_uri("spill://sess1/call_json?json=/items/01", ctx)

    def test_rejects_malformed_pointer_and_unknown_query(self):
        with pytest.raises(InternalUriError, match="must start with"):
            parse_internal_uri("spill://sess1/call_a?json=items/0")
        with pytest.raises(InternalUriError, match="unsupported spill query"):
            parse_internal_uri("spill://sess1/call_a?foo=bar")
        with pytest.raises(InternalUriError, match="json query is only supported"):
            parse_internal_uri("job://job_ok?json=/goal")

    def test_json_pointer_escape_sequences(self):
        payload = {"a/b": {"~tilde": "value"}}
        with tempfile.TemporaryDirectory() as tmpdir:
            _seed_json_spill(tmpdir, "sess1", "call_json", payload)
            ctx = InternalUriContext(state_dir=tmpdir)
            resource = resolve_internal_uri(
                "spill://sess1/call_json?json=/a~1b/~0tilde", ctx
            )
            assert resource.content == "value"
