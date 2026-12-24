"""Records, usage, encrypted sessions, devices and secret cards: faults that a port of the backend found."""
from __future__ import annotations

import io
import json
import os
import secrets
import tempfile
from email.message import Message
from types import SimpleNamespace

import pytest

from harness import seal
from harness.stream_performance import StreamTimingAccumulator, timed_phase
from harness.stream_performance_store import StreamPerformanceReceiptStore, build_receipt

TOKEN = "zq7-Submitted!Value"
posix_storage = pytest.mark.skipif(os.name != "posix", reason="device storage requires POSIX permission proof")


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path))
    seal.lock()
    seal._sealed_ids.clear()
    yield tmp_path
    seal.lock()
    seal._sealed_ids.clear()


def _set_up_sealing(key_id=None):
    master = secrets.token_bytes(32)
    os.makedirs(seal.seal_dir(), exist_ok=True)
    with open(seal.config_path(), "w", encoding="utf-8") as fh:
        json.dump({"enabled": True, "key_id": key_id or seal.key_id(master).hex()}, fh)
    return master


# ---- secrets that the user submitted ----------------------------------------

def _submit(value=TOKEN):
    from harness.api.secrets import SecretServices, post_secrets_submit

    return post_secrets_submit(
        {"session_id": "s", "connector": "pypi", "field": "token", "value": value},
        SecretServices(get_runners=dict),
    )


@pytest.fixture
def clean_env(state, monkeypatch):
    for name in ("TWINE_USERNAME", "TWINE_PASSWORD", "PYPI_TOKEN"):
        # setenv first, so the end of the test also removes what a submit sets.
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    return state


def test_command_output_has_no_submitted_secret(clean_env):
    from harness.command_jobs import _bound_or_spill_output
    from harness.tool_dispatch import _recoverable_command_output

    assert _submit()[0] == 200
    session = SimpleNamespace(state_dir=str(clean_env), harness_session_id="s")
    printed = f"the value is {TOKEN} here\n"
    assert _recoverable_command_output(session, printed) == ("the value is REDACTED here\n", {})
    assert TOKEN not in _bound_or_spill_output(session, "job", printed)[0]
    # A long output also goes to a file.
    _recoverable_command_output(session, printed + "x" * 400_000 + printed)
    for path in clean_env.rglob("*"):
        assert not path.is_file() or TOKEN.encode() not in path.read_bytes(), path


def test_secret_of_an_earlier_start_is_masked(clean_env, monkeypatch):
    from harness import secret_vault
    from harness.api.redaction import redact_key_shapes

    _submit()
    # A new process has the list of the secrets, and the app gives it the values.
    monkeypatch.setattr(secret_vault, "_VALUES", {})
    assert redact_key_shapes(f"a {TOKEN} b __token__") == "a REDACTED b __token__"


# The environment of Windows can hold half of a surrogate pair.
@pytest.mark.parametrize("value", [
    "a\0b-long-enough",
    pytest.param("half \ud800 emoji", marks=pytest.mark.skipif(os.name == "nt", reason="POSIX only")),
])
def test_secret_that_no_environment_takes_is_not_marked_present(clean_env, value):
    from harness.secret_vault import presence

    assert _submit(value)[0] == 400
    assert presence("s", "pypi", "token")["present"] is False
    assert "TWINE_USERNAME" not in os.environ


def test_answer_keeps_the_card_and_sends_no_internal_mark(state):
    from harness.secret_request import decide_secret_request

    card = {"type": "secret_request", "connector": "pypi", "field": "token",
            "label": "Token of PyPI", "description": "For one project", "status": "pending"}
    session = SimpleNamespace(harness_session_id="s", _display_transcript=[card], _history=[])
    decide_secret_request(session, connector="pypi", field="token", provided=True)
    row = session._display_transcript[0]
    assert (row["label"], row["description"], row["status"]) == ("Token of PyPI", "For one project", "saved")
    assert set(session._history[0]) == {"role", "content"}


# ---- encrypted sessions -----------------------------------------------------

def _trace_session(state, sid):
    goal = SimpleNamespace(to_dict=lambda: {"text": "My private plan"})
    return SimpleNamespace(state_dir=str(state), harness_session_id=sid, _session_goal=goal, _history=[])


def test_trace_names_its_session_and_skips_an_encrypted_one(state, monkeypatch):
    from harness.session_trace import TRACE_FILENAME, export_session_trace

    monkeypatch.setenv("HARNESS_SESSION_TRACE_EXPORT", "1")
    monkeypatch.delenv("HARNESS_SESSION_TRACE_UPLOAD", raising=False)
    seal.mark_sealed("locked")
    assert export_session_trace(_trace_session(state, "locked")) is None
    assert not (state / TRACE_FILENAME).exists()
    assert export_session_trace(_trace_session(state, "plain"))["ok"] is True
    assert json.loads((state / TRACE_FILENAME).read_text(encoding="utf-8"))["session_id"] == "plain"


def test_encrypted_session_writes_no_task_receipt(state):
    from harness.task_receipt import append_receipt, build_receipt as task_receipt, load_receipts, prompt_hash

    seal.mark_sealed("locked")
    for sid in ("locked", "plain"):
        append_receipt(str(state), task_receipt(task_id=sid, prompt_hash=prompt_hash("yes")))
    assert [row["task_id"] for row in load_receipts(str(state))] == ["plain"]


def test_mcp_error_text_is_not_kept_with_encrypted_sessions(state, tmp_path):
    from harness.mcp_manager import McpManager

    error = "HTTP 401 Unauthorized: no page 'My private plan'"
    config = str(tmp_path / "mcp.json")
    path = state / "mcp_invocations.json"
    manager = McpManager(config_path=config)
    manager._record_invocation("wiki", "read", ok=False, error=error)
    assert "My private plan" in path.read_text(encoding="utf-8")

    _set_up_sealing()
    # The text that is there from before does not come back, and leaves the disk.
    manager = McpManager(config_path=config)
    assert "My private plan" not in path.read_text(encoding="utf-8")
    assert "My private plan" not in json.dumps(manager._last_invocations)
    manager._record_invocation("wiki", "read", ok=False, error=error)
    assert "My private plan" not in path.read_text(encoding="utf-8")
    row = manager._last_invocations["wiki"]
    assert row["error"] and row["auth"]["http_status"] == 401
    manager._record_invocation("wiki", "read", ok=True)
    assert manager._last_invocations["wiki"]["error"] == ""


@pytest.mark.parametrize("body", [[1], "x", None])
def test_unlock_refuses_a_body_that_is_no_object(state, body):
    from harness.api.seal import SealServices, post_seal_unlock

    assert post_seal_unlock(body, SealServices(get_sessions=lambda: None))[0] == 400


def test_unlock_with_an_odd_key_id_is_a_refusal(state):
    import base64

    from harness.api.seal import SealServices, post_seal_unlock

    master = _set_up_sealing(key_id="é")
    body = {"master_key": base64.b64encode(master).decode("ascii")}
    assert post_seal_unlock(body, SealServices(get_sessions=lambda: None))[0] == 403
    assert not seal.unlocked()


# ---- the receipts of the model calls ----------------------------------------

def test_a_second_try_does_not_count_the_first_one():
    now = [0.0]
    acc = StreamTimingAccumulator(clock=lambda: now[0])

    def attempt(parts):
        with timed_phase(acc, "prompt_tools"):
            now[0] += 1.0
        with timed_phase(acc, "prompt_tools"):
            now[0] += 1.0
        acc.mark_request_start()
        for _ in range(parts):
            now[0] += 0.5
            acc.note("delta", "word")
        acc.finish()
        return acc.snapshot(tokens_out=10)

    with timed_phase(acc, "user_append"):
        now[0] += 3.0
    assert attempt(4)["content_delta_count"] == 4
    now[0] += 60.0  # The wait before the second try.
    second = attempt(1)
    assert second["content_delta_count"] == 1
    assert second["request_to_first_content_callback_ms"] == 500.0
    assert second["prompt_tools_ms"] == 2000.0
    assert second["pre_request_total_ms"] == 2000.0
    assert second["user_append_ms"] == 3000.0


def test_stop_does_not_change_the_receipt_of_the_turn_before(tmp_path):
    store = StreamPerformanceReceiptStore(str(tmp_path))
    store.record("s", build_receipt(session_id="s", turn_index=1, assistant_done_emitted=False))
    store.patch_latest_receipt("s", assistant_done_emitted=True, terminal_cause="natural")
    # The stopped call has no receipt yet, then it gets one.
    store.patch_latest_receipt("s", assistant_done_emitted=True, terminal_cause="cancelled")
    store.record("s", build_receipt(session_id="s", turn_index=2, assistant_done_emitted=False))
    store.patch_latest_receipt("s", assistant_done_emitted=True, terminal_cause="cancelled")
    assert [row["terminal_cause"] for row in store.list_receipts("s")] == ["natural", "cancelled"]


def test_one_odd_value_does_not_hide_the_receipts(tmp_path):
    store = StreamPerformanceReceiptStore(str(tmp_path))
    store.record("s", build_receipt(session_id="s", turn_index=1))
    path = tmp_path / "stream_performance" / "s.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    good = data["receipts"][0]
    data["receipts"] += [
        {**good, "turn_index": 2, "schema_version": float("inf")},
        {**good, "turn_index": 3, "captured_at": 10 ** 400},
        {**good, "turn_index": 4, "stream_performance": {"decode_window_ms": 10 ** 400}},
    ]
    path.write_text(json.dumps(data), encoding="utf-8")
    assert [row["turn_index"] for row in store.list_receipts("s")] == [1, 2, 3, 4]


# ---- usage and diagnostics --------------------------------------------------

@pytest.mark.parametrize("ts", ["x", [1], float("inf"), 10 ** 400])
def test_one_odd_line_does_not_hide_the_layers(tmp_path, ts):
    from harness.memory_layers import JOURNAL_FILENAME, latest_layer_snapshot

    rows = [{"session_id": "s", "ts": t, "snapshot": {"n": n}} for n, t in enumerate((1.0, ts, 2.0))]
    (tmp_path / JOURNAL_FILENAME).write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    assert latest_layer_snapshot(str(tmp_path), "s") == {"n": 2}


def test_old_compaction_advice_does_not_come_from_the_cache(state):
    from harness.api.usage import UsageServices, get_usage

    live = {"compaction_advice": {"level": "now"}, "spill_count": 1}
    cache: dict = {}
    svc = UsageServices(
        cfg=SimpleNamespace(driver="m", repo=""),
        boot_repos=set,
        boot_usage_meters=dict,
        usage_cache_get=cache.get,
        usage_cache_put=cache.__setitem__,
        boot_session_cost=lambda *a: 0.0,
        scoped_jobs_with_stores=lambda repo_root=None: ([], None, None),
        job_in_cost_window=lambda created: True,
        swarm_registry=list,
        job_swarm_accounting=lambda *a: (0, 0.0),
        tokens_cached_swarm=lambda arts: 0,
        active_session_total=lambda *a: None,
        sum_job_set_savings=lambda *a, **kw: (0.0, 0.0),
        sum_job_set_savings_detail=lambda *a, **kw: {},
        cache_savings=lambda *a: 0.0,
        cache_savings_gross=lambda *a: 0.0,
        boot_cost_source=lambda: "estimated",
        tool_output_savings_fields=lambda *a, **kw: dict(live),
        persist_boot_usage=lambda **kw: None,
        retry_on_locked=lambda fn: fn(),
        diag=lambda *a, **kw: None,
        get_pilot=lambda: None,
    )
    assert get_usage("", svc)[1]["session"]["compaction_advice"] == {"level": "now"}
    assert len(cache) == 1
    del live["compaction_advice"]
    live["spill_count"] = 2
    session = get_usage("", svc)[1]["session"]
    assert "compaction_advice" not in session
    assert session["spill_count"] == 2
    assert session["tokens_used"] == 0


def test_bundle_leaves_the_session_list_as_it_is(tmp_path, monkeypatch):
    from harness import sessions
    from harness.diag_bundle import collect_session_rows

    # The suite itself runs in the temporary folder, so the real check is off here.
    monkeypatch.setattr(sessions, "_is_ephemeral_root", lambda root: root == "/temporary")
    path = tmp_path / "harness_sessions.json"
    path.write_text(json.dumps({"active": "b", "sessions": [
        {"id": "a", "title": "A", "created": 1.0, "workspace_root": "/temporary"},
        {"id": "b", "title": "B", "created": 2.0, "workspace_root": "/project"},
    ]}), encoding="utf-8")
    before = path.read_bytes()
    rows = collect_session_rows(5, state_dir=str(tmp_path))
    assert path.read_bytes() == before
    assert [row["id"] for row in rows] == ["b", "a"]


def test_diagnostics_leave_no_folder(state, tmp_path, monkeypatch):
    from harness.api.doctor import DoctorServices, get_diagnostics
    from harness.doctor import run_doctor

    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("HARNESS_WIKI_URL", raising=False)
    monkeypatch.setenv("HARNESS_DRIVER", "stub-oracle-v2")
    svc = DoctorServices(get_driver=lambda: "stub-oracle-v2", get_reach=lambda: "", get_repo=lambda: "")
    checks = get_diagnostics(svc)[1]["checks"]
    assert {"status": "ok", "name": "durable state", "detail": "SQLite store read/write OK"} in checks
    run_doctor([])
    assert [p.name for p in scratch.iterdir() if p.name.startswith(("diag-", "doctor-"))] == []


# ---- devices ----------------------------------------------------------------

@pytest.fixture
def device(tmp_path):
    """``(store, token)`` of one pairing that can read the endpoint."""
    from harness.device_grants import DeviceGrantStore
    from harness.device_principal import Grant

    store = DeviceGrantStore(tmp_path / "devices", "endpoint")
    with store.transaction() as db:
        token = store.enroll(db, "phone", [Grant("endpoint.read", "endpoint", "endpoint")])["credential"]
    return store, token


@posix_storage
def test_a_wrong_token_does_not_learn_of_a_damaged_row(device):
    from harness.device_grants import DeviceDenied, DeviceUnavailable

    store, token = device
    wrong = token.rsplit(".", 1)[0] + "." + "0" * 64
    with store.transaction() as db:
        db.execute("UPDATE devices SET grants='{'")
    with store.transaction() as db:
        with pytest.raises(DeviceDenied):
            store.authenticate(db, wrong)
        with pytest.raises(DeviceUnavailable):
            store.authenticate(db, token)


@posix_storage
def test_an_unknown_device_gets_the_compare_too(device, monkeypatch):
    from harness import device_grants

    store, token = device
    seen = []
    real = device_grants.hmac.compare_digest
    monkeypatch.setattr(device_grants, "hmac", SimpleNamespace(
        compare_digest=lambda a, b: seen.append(1) or real(a, b)))
    unknown = "dev1.00000000-0000-0000-0000-000000000000." + token.rsplit(".", 1)[1]
    with store.transaction() as db:
        with pytest.raises(device_grants.DeviceDenied):
            store.authenticate(db, unknown)
        assert store.authenticate(db, token).grants
    assert len(seen) == 2


@posix_storage
@pytest.mark.parametrize("target,path,status", [
    ("/api/device/endpoint", "/api/device/endpoint", 200),
    ("//api/device/endpoint", "/api/device/endpoint", 403),
    ("/api/device/endpoint#", "/api/device/endpoint#", 403),
])
def test_only_the_exact_path_is_a_device_route(device, target, path, status):
    from harness.api.devices import handle

    store, token = device
    headers = Message()
    headers["X-Harness-Device-Token"] = token
    replies = []
    handler = SimpleNamespace(
        headers=headers, command="GET", path=path, requestline=f"GET {target} HTTP/1.1",
        connection=SimpleNamespace(settimeout=lambda seconds: None),
        _send=lambda code, body: replies.append(code))
    identity = SimpleNamespace(endpoint_id="endpoint", describe=dict, validate=lambda *a, **kw: None)
    assert handle(handler, lambda: store, lambda: identity, lambda: "", lambda *a: None) is True
    assert replies == [status]


def test_an_enrolment_that_nests_deep_is_a_bad_request():
    from harness.api.devices import _body

    raw = b"[" * 8000 + b"]" * 8000
    with pytest.raises(ValueError):
        _body(SimpleNamespace(headers={"Content-Length": str(len(raw))}, rfile=io.BytesIO(raw)))
