"""Durable stream-performance receipts + GET /api/session/performance."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.api.session_control import SessionControlServices
from harness.api.session_performance import get_session_performance
from harness.api.sessions import handle_session_delete
from harness.stream_performance import (
    FIRST_CONTENT_CALLBACK_MS,
    PROVIDER_CALL_TOTAL_MS,
    PROVIDER_OUTPUT_TPS,
    STREAM_PERFORMANCE_KEY,
    THROUGHPUT_BASIS,
    THROUGHPUT_BASIS_KEY,
)
from harness.stream_performance_store import (
    MAX_RECEIPTS_PER_SESSION,
    RECEIPT_SCHEMA_VERSION,
    StreamPerformanceReceiptStore,
    build_receipt,
    copy_stream_performance,
    receipt_file_path,
)
from harness.sessions import SessionStore
from pmharness.drivers.base import DriverResponse


def _receipt(session_id: str, **kwargs):
    kwargs.setdefault("status", "success")
    kwargs.setdefault("stream_performance", {"content_delta_count": 1})
    return build_receipt(session_id=session_id, **kwargs)


def _perf_svc(*, state_dir, sessions=None, pilot=None, repo=""):
    return SessionControlServices(
        cfg=SimpleNamespace(
            driver="openai/gpt-test",
            state_dir=str(state_dir),
            repo=repo,
        ),
        get_pilot=lambda: pilot or SimpleNamespace(harness_session_id=""),
        get_runners=lambda: SimpleNamespace(get=lambda sid: None, statuses=lambda: {}, active_view_id=""),
        gate_active_pilot_ready=lambda: None,
        stash_put=lambda msg, imgs: "mid",
        save_active_transcript=lambda: None,
        upload_dir="/uploads",
        diag=lambda *a, **k: None,
        get_sessions=lambda: sessions or SimpleNamespace(active=None, rows=lambda: []),
    )



def test_corrupt_file_fails_soft_and_next_write_repairs(tmp_path):
    store = StreamPerformanceReceiptStore(str(tmp_path))
    sid = "sess-corrupt"
    path = Path(receipt_file_path(str(tmp_path), sid))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not-json", encoding="utf-8")
    assert store.list_receipts(sid) == []
    store.record(sid, _receipt(sid, provider_step=3))
    rows = store.list_receipts(sid)
    assert len(rows) == 1
    assert rows[0]["provider_step"] == 3
    json.loads(path.read_text(encoding="utf-8"))



def test_handle_session_delete_clears_performance(tmp_path):
    from threading import RLock
    from harness.session_runners import SessionRunnerRegistry
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    store = SessionStore(str(tmp_path / "harness_sessions.json"))
    meta = store.create("Doomed", repo=str(tmp_path), workspace_root=str(tmp_path))
    sid = meta["id"]
    StreamPerformanceReceiptStore(str(state_dir)).record(sid, _receipt(sid))
    path = Path(receipt_file_path(str(state_dir), sid))
    assert path.is_file()
    svc = SimpleNamespace(
        sessions=store,
        runners=SessionRunnerRegistry(),
        pilot_swap_lock=RLock(),
        sessions_state_dir=lambda: str(state_dir),
        get_pilot=lambda: SimpleNamespace(load_history=lambda _h: None),
        attach_view=lambda *_a, **_k: None,
        clear_active_pilot=lambda: None,
        sync_pilot_session_id=lambda: None,
        diag=lambda *_a, **_k: None,
    )
    code, body = handle_session_delete(sid, svc)
    assert code == 200 and body["ok"] is True
    assert not path.exists()



def test_receipt_persists_requested_served_identity_and_tokens(tmp_path):
    from harness.send_loop_phases import record_provider_stream_receipt
    from harness.stream_performance_store import sanitize_receipt

    meta = {
        STREAM_PERFORMANCE_KEY: {PROVIDER_CALL_TOTAL_MS: 8.0},
        "requested_model": "claude-fable-5-high",
        "served_model": "Claude Fable 5 High (200K)",
        "identity_status": "verified",
        "token_basis": "provider",
        "cache_read_tokens": 40,
        "cache_write_tokens": 2,
        "secret_prompt": "do-not-persist",
    }
    resp = DriverResponse(
        text="ok",
        tokens_in=120,
        tokens_out=9,
        latency_ms=1.0,
        meta=meta,
    )
    session = SimpleNamespace(
        harness_session_id="sess-id",
        state_dir=str(tmp_path),
        config=SimpleNamespace(driver="cursor-cli:claude-fable-5-high"),
        _current_user_ordinal=lambda: 0,
    )
    record_provider_stream_receipt(session, resp, provider_step=1, provider_attempt=0)
    rows = StreamPerformanceReceiptStore(str(tmp_path)).list_receipts("sess-id")
    assert len(rows) == 1
    row = rows[0]
    assert row["requested_model"] == "claude-fable-5-high"
    assert row["served_model"] == "Claude Fable 5 High (200K)"
    assert row["identity_status"] == "verified"
    assert row["tokens_in"] == 120
    assert row["tokens_out"] == 9
    assert row["cache_read_tokens"] == 40
    assert row["cache_write_tokens"] == 2
    assert row["token_basis"] == "provider"
    assert "secret_prompt" not in row
    cleaned = sanitize_receipt({
        **row,
        "identity_status": "forged",
        "token_basis": "invented",
        "nested": {"leak": 1},
    })
    assert cleaned is not None
    assert "identity_status" not in cleaned
    assert "token_basis" not in cleaned
    assert "nested" not in cleaned
    assert cleaned["requested_model"] == "claude-fable-5-high"
    assert cleaned["tokens_in"] == 120



def _send_session(tmp_path, monkeypatch, pilot, *, sid="sess-send"):
    from harness.config import HarnessConfig
    from harness.conversation import ConversationalSession

    monkeypatch.setattr(
        "harness.send_loop.profile_skips_auto_inject",
        lambda session, user_message="": (True, True),
    )
    cfg = HarnessConfig(
        driver="stub-oracle-v2",
        state_dir=str(tmp_path),
        repo=str(tmp_path),
    )
    session = ConversationalSession(cfg)
    session.harness_session_id = sid
    session.pilot = pilot
    monkeypatch.setattr(session, "_resolve_append_only", lambda: False)
    monkeypatch.setattr(session, "_get_codegraph_context", lambda msg: "")
    monkeypatch.setattr(session, "_maybe_compact_history", lambda **k: iter(()))
    return session


class _OncePilot:
    """Pilot whose every chat call returns one fixed say and no actions."""

    def __init__(self, name: str, say: str) -> None:
        self.name = name
        self.say = say
        self.calls = 0

    def chat(self, messages, tools=None, system=None):
        self.calls += 1
        return DriverResponse(
            text=json.dumps({"say": self.say, "actions": []}),
            tokens_out=2,
            latency_ms=1.0,
            meta={"finish_reason": "stop"},
        )

    def complete(self, prompt, system=None):
        return DriverResponse(text="summary", tokens_out=1, latency_ms=1.0)



class FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self._ms = int(round(start * 1000.0))

    def __call__(self) -> float:
        return self._ms / 1000.0

    def advance(self, seconds: float) -> None:
        self._ms += int(round(seconds * 1000.0))


def test_overflow_failed_and_retry_are_separate_attempts(monkeypatch, tmp_path):
    from harness.stream_performance import StreamTimingAccumulator

    clock = FakeClock()
    acc = StreamTimingAccumulator(clock=clock)
    monkeypatch.setattr(
        "harness.send_loop.make_stream_timing_accumulator",
        lambda clock=None: acc,
    )

    class OverflowThenOk:
        name = "overflow-then-ok"
        calls = 0

        def chat(self, messages, tools=None, system=None):
            self.calls += 1
            clock.advance(0.040 if self.calls == 1 else 0.020)
            if self.calls == 1:
                return DriverResponse(
                    text="",
                    error="HTTP 400: maximum context length exceeded",
                    tokens_out=1,
                    latency_ms=4.0,
                )
            return DriverResponse(
                text='{"say": "recovered", "actions": []}',
                tokens_out=2,
                latency_ms=2.0,
                meta={"finish_reason": "stop"},
            )

        def complete(self, prompt, system=None):
            return DriverResponse(text="summary", tokens_out=1, latency_ms=1.0)

    compact_calls = []
    _pad = {"role": "user", "content": "X" * 1000}

    def _spy_compact(force=False, emergency=False):
        compact_calls.append({"force": force, "emergency": emergency})
        if emergency and _pad in session._history:
            session._history.remove(_pad)
        if False:
            yield None

    session = _send_session(tmp_path, monkeypatch, OverflowThenOk(), sid="sess-ovf")
    session._history.append(_pad)
    monkeypatch.setattr(session, "_maybe_compact_history", _spy_compact)
    events = list(session.send("audit overflow receipts"))
    assert not any(getattr(e, "kind", None) == "error" for e in events)
    assert session.pilot.calls == 2
    assert any(c.get("emergency") for c in compact_calls)
    rows = StreamPerformanceReceiptStore(str(tmp_path)).list_receipts("sess-ovf")
    assert len(rows) == 2
    first, retry = rows
    assert first["provider_step"] == retry["provider_step"] == 0
    assert first["provider_attempt"] == 0
    assert retry["provider_attempt"] == 1
    assert first["status"] == "context_overflow"
    assert retry["status"] == "success"
    assert first["stream_performance"].get(PROVIDER_CALL_TOTAL_MS) == 40.0
    assert retry["stream_performance"].get(PROVIDER_CALL_TOTAL_MS) == 20.0
    assert FIRST_CONTENT_CALLBACK_MS not in retry["stream_performance"]
    assert PROVIDER_OUTPUT_TPS not in first["stream_performance"]
    assert PROVIDER_OUTPUT_TPS not in retry["stream_performance"]



def test_receipts_never_enter_history_display_or_transcript(monkeypatch, tmp_path):
    session = _send_session(
        tmp_path, monkeypatch, _OncePilot("once-leak", "visible"), sid="sess-leak",
    )
    list(session.send("do not leak receipts"))
    history_blob = json.dumps(session._history, default=str)
    display_blob = json.dumps(session._display_transcript, default=str)
    outbound = json.dumps(session._messages_for_provider(), default=str)
    assert '"provider_attempt"' not in history_blob
    assert '"provider_step"' not in history_blob
    assert '"captured_at"' not in history_blob
    assert "schema_version" not in history_blob
    assert "schema_version" not in display_blob
    assert "provider_attempt" not in outbound
    exported = session.export_transcript_data()
    export_blob = json.dumps(exported, default=str)
    assert "stream_performance" not in export_blob or STREAM_PERFORMANCE_KEY not in (
        json.dumps(exported.get("history") or [], default=str)
    )
    assert "provider_attempt" not in json.dumps(exported.get("history") or [], default=str)
    assert "provider_attempt" not in json.dumps(exported.get("display") or [], default=str)
    rows = StreamPerformanceReceiptStore(str(tmp_path)).list_receipts("sess-leak")
    assert len(rows) == 1



def test_account_provider_attempt_records_before_meter_raise(tmp_path, monkeypatch):
    from harness.send_loop_phases import account_provider_attempt

    def boom(session, resp, prompt):
        raise TypeError("tokens_out")

    monkeypatch.setattr("harness.send_loop_phases.meter_pilot_step", boom)
    resp = DriverResponse(
        text="ok",
        tokens_out="nope",
        latency_ms=1.0,
        meta={
            STREAM_PERFORMANCE_KEY: {PROVIDER_CALL_TOTAL_MS: 9.0},
            "finish_reason": "stop",
            "omitted_provider_controls": [
                "reasoning_budget_tokens", "thinking", "Bearer secret value",
            ],
        },
    )
    session = SimpleNamespace(
        harness_session_id="sess-order",
        state_dir=str(tmp_path),
        config=SimpleNamespace(driver="stub/model-x"),
        _current_user_ordinal=lambda: 0,
    )
    with pytest.raises(TypeError):
        account_provider_attempt(session, resp, "prompt", provider_step=2, provider_attempt=1)
    rows = StreamPerformanceReceiptStore(str(tmp_path)).list_receipts("sess-order")
    assert len(rows) == 1
    assert rows[0]["status"] == "success"
    assert rows[0]["provider_step"] == 2
    assert rows[0]["provider_attempt"] == 1
    assert rows[0]["stream_performance"][PROVIDER_CALL_TOTAL_MS] == 9.0
    assert rows[0]["omitted_provider_controls"] == [
        "reasoning_budget_tokens", "thinking",
    ]
    assert "Bearer secret value" not in json.dumps(rows[0])
    assert resp.meta[STREAM_PERFORMANCE_KEY][PROVIDER_CALL_TOTAL_MS] == 9.0



def test_api_unknown_and_missing_session(tmp_path):
    sessions = SimpleNamespace(active="sess-a", rows=lambda: [{"id": "sess-a"}])
    svc = _perf_svc(state_dir=tmp_path, sessions=sessions)
    code, payload = get_session_performance({"session_id": [""]}, svc)
    assert code == 200
    assert payload["ok"] is True
    assert payload["session_id"] == "sess-a"
    assert payload["receipts"] == []
    assert payload["count"] == 0
    code, payload = get_session_performance({"session_id": ["nope"]}, svc)
    assert code == 404
    code, payload = get_session_performance(
        {"session_id": ["../../etc/passwd"]}, svc,
    )
    assert code == 404
    empty = _perf_svc(state_dir=tmp_path, sessions=SimpleNamespace(active=None, rows=lambda: []))
    code, payload = get_session_performance({}, empty)
    assert code == 400


def test_api_limit_and_known_session_scope(tmp_path):
    sessions = SimpleNamespace(
        active="sess-a",
        rows=lambda: [{"id": "sess-a"}, {"id": "sess-b"}],
    )
    store = StreamPerformanceReceiptStore(str(tmp_path))
    for i in range(4):
        store.record("sess-a", _receipt("sess-a", provider_step=i, captured_at=10.0 + i))
    store.record("sess-b", _receipt("sess-b", provider_step=99, captured_at=1.0))
    svc = _perf_svc(state_dir=tmp_path, sessions=sessions)
    code, payload = get_session_performance(
        {"session_id": ["sess-a"], "limit": ["2"]}, svc,
    )
    assert code == 200
    assert payload["ok"] is True
    assert payload["count"] == 2
    assert [r["provider_step"] for r in payload["receipts"]] == [2, 3]
    code, payload = get_session_performance(
        {"session_id": ["sess-b"], "limit": ["9999"]}, svc,
    )
    assert code == 200
    assert payload["count"] == 1
    assert payload["receipts"][0]["provider_step"] == 99
    code, payload = get_session_performance(
        {"session_id": ["sess-a"], "limit": ["-3"]}, svc,
    )
    assert code == 200
    assert payload["count"] == 1
    code, payload = get_session_performance(
        {"session_id": ["sess-a"], "limit": ["nope"]}, svc,
    )
    assert code == 200
    assert payload["count"] == 4
    assert payload["count"] <= MAX_RECEIPTS_PER_SESSION



def test_never_writes_live_pmharness_under_pytest(tmp_path, monkeypatch):
    live = Path.home() / ".pmharness" / "stream_performance"
    store = StreamPerformanceReceiptStore(str(Path.home() / ".pmharness"))
    store.record("pytest-must-not-write", _receipt("pytest-must-not-write"))
    # If the live tree already had a file, we still must not create this sid.
    target = live / "pytest-must-not-write.json"
    assert not target.exists()



def test_blank_state_dir_never_uses_tempdir(tmp_path, monkeypatch):
    sentinel = tmp_path / "fake-tmp"
    sentinel.mkdir()
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(sentinel))
    for raw in ("", None, "   "):
        store = StreamPerformanceReceiptStore(raw)
        store.record("sess", _receipt("sess"))
        assert store.list_receipts("sess") == []
        store.delete_session("sess")
    assert list(sentinel.iterdir()) == []
    sessions = SimpleNamespace(active="sess-a", rows=lambda: [{"id": "sess-a"}])
    svc = _perf_svc(state_dir="", sessions=sessions)
    code, payload = get_session_performance({"session_id": ["sess-a"]}, svc)
    assert code == 200
    assert payload["receipts"] == []
    assert payload["count"] == 0
    assert list(sentinel.iterdir()) == []



def test_atomic_replace_retries_windows_sharing_errors(tmp_path, monkeypatch):
    """WinError 5/32 on os.replace must not drop a receipt (store retries)."""
    import harness.stream_performance_store as store_mod

    real_replace = store_mod.os.replace
    calls = {"n": 0}

    def flaky_replace(src, dest):
        calls["n"] += 1
        if calls["n"] < 3:
            err = PermissionError(13, "Access is denied")
            err.winerror = 5
            raise err
        return real_replace(src, dest)

    monkeypatch.setattr(store_mod.os, "replace", flaky_replace)
    sid = "sess-win-replace"
    store = StreamPerformanceReceiptStore(str(tmp_path))
    store.record(sid, _receipt(sid, provider_step=1))
    store.record(sid, _receipt(sid, provider_step=2))
    rows = store.list_receipts(sid)
    assert [r["provider_step"] for r in rows] == [1, 2]
    assert calls["n"] >= 3



def test_copy_stream_performance_rejects_string_numbers_and_unlisted_basis():
    copied = copy_stream_performance({
        PROVIDER_CALL_TOTAL_MS: "12.5",
        FIRST_CONTENT_CALLBACK_MS: "80",
        PROVIDER_OUTPUT_TPS: "30.0",
        "decode_window_ms": "400",
        "content_delta_count": "3",
        THROUGHPUT_BASIS_KEY: "tokens/sec",
        "pre_request_total_ms": True,
    })
    assert copied == {}
    accepted = copy_stream_performance({
        PROVIDER_CALL_TOTAL_MS: 12.5,
        "content_delta_count": 3,
        THROUGHPUT_BASIS_KEY: THROUGHPUT_BASIS,
    })
    assert accepted[PROVIDER_CALL_TOTAL_MS] == 12.5
    assert accepted["content_delta_count"] == 3
    assert accepted[THROUGHPUT_BASIS_KEY] == THROUGHPUT_BASIS
    rejected_counts = copy_stream_performance({
        "content_delta_count": -1,
        PROVIDER_CALL_TOTAL_MS: 1.0,
    })
    assert "content_delta_count" not in rejected_counts
    huge = copy_stream_performance({"content_delta_count": 1_000_000_001})
    assert huge == {}



def test_api_workspace_cross_session_denied(tmp_path):
    ws_a = tmp_path / "ws_a"
    ws_b = tmp_path / "ws_b"
    ws_a.mkdir()
    ws_b.mkdir()
    row_a = {"id": "sess-a", "workspace_root": str(ws_a)}
    row_b = {"id": "sess-b", "workspace_root": str(ws_b)}
    sessions = SimpleNamespace(active="sess-a", rows=lambda: [row_a, row_b])
    store = StreamPerformanceReceiptStore(str(tmp_path))
    store.record("sess-a", _receipt("sess-a", provider_step=1))
    store.record("sess-b", _receipt("sess-b", provider_step=2))
    svc = _perf_svc(state_dir=tmp_path, sessions=sessions, repo=str(ws_a))
    code, payload = get_session_performance({"session_id": ["sess-b"]}, svc)
    assert code == 403
    assert payload["error"] == "session not visible in active workspace"
    code, payload = get_session_performance({"session_id": ["sess-a"]}, svc)
    assert code == 200
    assert payload["count"] == 1
    assert payload["receipts"][0]["provider_step"] == 1
    current = _perf_svc(
        state_dir=tmp_path,
        sessions=sessions,
        repo=str(ws_a),
        pilot=SimpleNamespace(harness_session_id="sess-b"),
    )
    code, payload = get_session_performance({"session_id": ["sess-b"]}, current)
    assert code == 200
    assert payload["count"] == 1


def test_receipt_schema_v2_fields_persist_and_old_v1_reads(tmp_path):
    from harness.send_loop_phases import record_provider_stream_receipt
    from harness.stream_performance_store import RECEIPT_SCHEMA_VERSION_V1

    meta = {
        STREAM_PERFORMANCE_KEY: {PROVIDER_CALL_TOTAL_MS: 9.0},
        "finish_reason": "stop",
        "stream_terminal": "stop",
        "stream_started": True,
        "incomplete_reason": "",
        "api_mode": "chat_completions",
        "malformed_sse_chunks": 2,
        "max_tokens": 1500,
        "requested_model": "gpt-test",
        "served_model": "gpt-test",
    }
    resp = DriverResponse(
        text="ok", tokens_in=14, tokens_out=3, latency_ms=1.0, meta=meta,
    )
    session = SimpleNamespace(
        harness_session_id="sess-v2",
        state_dir=str(tmp_path),
        config=SimpleNamespace(driver="openai/gpt-test"),
        _current_user_ordinal=lambda: 0,
        pilot=SimpleNamespace(max_tokens=1500),
    )
    record_provider_stream_receipt(session, resp, provider_step=3, provider_attempt=1)
    rows = StreamPerformanceReceiptStore(str(tmp_path)).list_receipts("sess-v2")
    assert len(rows) == 1
    row = rows[0]
    assert row["schema_version"] == RECEIPT_SCHEMA_VERSION
    assert row["terminal_cause"] == "natural"
    assert row["finish_reason"] == "stop"
    assert row["stream_terminal"] == "stop"
    assert row["stream_started"] is True
    assert row["malformed_chunk_count"] == 2
    assert row["requested_output_cap"] == 1500
    assert row["api_mode"] == "chat_completions"
    assert row["provider_step"] == 3
    assert row["provider_attempt"] == 1
    assert row["requested_model"] == "gpt-test"
    assert row["served_model"] == "gpt-test"
    assert row["assistant_done_emitted"] is False

    StreamPerformanceReceiptStore(str(tmp_path)).patch_latest_receipt(
        "sess-v2", assistant_done_emitted=True, terminal_cause="natural",
    )
    patched = StreamPerformanceReceiptStore(str(tmp_path)).list_receipts("sess-v2")[0]
    assert patched["assistant_done_emitted"] is True

    old_path = Path(receipt_file_path(str(tmp_path), "sess-old"))
    old_path.parent.mkdir(parents=True, exist_ok=True)
    old_path.write_text(json.dumps({
        "schema_version": RECEIPT_SCHEMA_VERSION_V1,
        "session_id": "sess-old",
        "receipts": [{
            "schema_version": RECEIPT_SCHEMA_VERSION_V1,
            "session_id": "sess-old",
            "turn_index": 1,
            "provider_step": 4,
            "provider_attempt": 0,
            "driver": "openai/gpt-test",
            "model": "gpt-test",
            "status": "success",
            "captured_at": 1000.0,
            "stream_performance": {"content_delta_count": 1},
        }],
    }), encoding="utf-8")
    old_rows = StreamPerformanceReceiptStore(str(tmp_path)).list_receipts("sess-old")
    assert len(old_rows) == 1
    assert old_rows[0]["session_id"] == "sess-old"
    assert old_rows[0]["provider_step"] == 4
    assert old_rows[0]["status"] == "success"
    assert old_rows[0]["stream_performance"]["content_delta_count"] == 1
    assert "terminal_cause" not in old_rows[0] or old_rows[0].get("terminal_cause") in (
        None, "",
    )



def test_receipt_status_follows_terminal_cause_not_only_error(tmp_path):
    from harness.send_loop_phases import (
        classify_provider_receipt_status,
        record_provider_stream_receipt,
    )

    length = DriverResponse(
        text="cut",
        tokens_out=4,
        latency_ms=1.0,
        meta={"finish_reason": "length", "stream_terminal": "length"},
    )
    assert classify_provider_receipt_status(length) == "error"
    session = SimpleNamespace(
        harness_session_id="sess-status",
        state_dir=str(tmp_path),
        config=SimpleNamespace(driver="openai/gpt-test"),
        _current_user_ordinal=lambda: 0,
    )
    record_provider_stream_receipt(session, length, provider_step=0, provider_attempt=0)
    row = StreamPerformanceReceiptStore(str(tmp_path)).list_receipts("sess-status")[0]
    assert row["status"] == "error"
    assert row["terminal_cause"] == "length"
    assert row["finish_reason"] == "length"

    truncated = DriverResponse(
        text="",
        tokens_out=2,
        latency_ms=1.0,
        meta={
            "finish_reason": "tool_calls",
            "stream_terminal": "tool_calls",
            "tool_calls": [],
            "incomplete_tool_calls": [{
                "id": "c1",
                "function": {"name": "read_file", "arguments": '{"path":'},
            }],
        },
    )
    assert classify_provider_receipt_status(truncated) == "error"
    record_provider_stream_receipt(
        SimpleNamespace(
            harness_session_id="sess-trunc",
            state_dir=str(tmp_path),
            config=SimpleNamespace(driver="openai/gpt-test"),
            _current_user_ordinal=lambda: 0,
        ),
        truncated,
        provider_step=0,
        provider_attempt=0,
    )
    trunc_row = StreamPerformanceReceiptStore(str(tmp_path)).list_receipts("sess-trunc")[0]
    assert trunc_row["status"] == "error"
    assert trunc_row["terminal_cause"] == "incomplete"

    unspecified = DriverResponse(text="sync only", tokens_out=1, latency_ms=1.0, meta={})
    assert classify_provider_receipt_status(unspecified) == "error"
