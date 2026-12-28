"""Faults that the port of the backend to another language found in v0.9.767."""
from __future__ import annotations

import io
import json
import logging
import os
import sys
import threading
import time
import urllib.error

import pytest

from harness import credential_pool as cp
from harness import diag, keys, seal
from harness.api.session_control import post_session_queue, post_session_steer
from harness.mcp_client import McpError
from harness.pilot_replacement import input_admission
from harness.project_command import run_project_command
from harness.session_actions import ActionKind
from harness.sessions import SessionStore
from harness.verify import STOPPED, run_verify
from pmharness.drivers.abort import RequestAbort, request_scope
from test_nested_sessions import FakeRunner, Harness
from test_sealed_stores import sealed  # noqa: F401 - a fixture
from test_send_now import _session

KEY = "sk-ant-api03-" + "Zq7Lk2Vw9Xb4" * 4


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path))
    cp.clear_pools_for_tests()
    yield tmp_path
    cp.clear_pools_for_tests()


@pytest.fixture
def log(monkeypatch):
    out = io.StringIO()
    logger = logging.Logger("t")
    logger.addHandler(logging.StreamHandler(out))
    monkeypatch.setattr(diag, "_logger", logger)
    return out


def test_the_log_has_no_key_of_a_file_that_does_not_decode(log):
    try:
        (json.dumps({"openrouter": KEY}).encode() + b"\xff").decode("utf-8")
    except UnicodeDecodeError as exc:
        diag.note("keys.read", exc)
    diag.note("keys.write", ValueError(f"bad value {KEY}"))
    diag.note("plain", msg="Read 12 rows of harness/sessions.py")
    text = log.getvalue()
    assert KEY not in text and "sk-ant" not in text
    assert "keys.read: UnicodeDecodeError" in text and "position" in text
    assert "plain: Read 12 rows of harness/sessions.py" in text


@pytest.mark.parametrize("damage", [
    {"pools": ["x"]}, {"pools": {"zai": "x"}}, {"pools": {"zai": [{"id": ["a"], "access_token": "t"}]}, "removed": {}},
])
def test_a_damaged_pool_file_takes_a_new_key(state, damage):
    (state / "auth_pool.json").write_text(json.dumps(damage), encoding="utf-8")
    entry = cp.add_api_key("openrouter", KEY)
    cp.clear_pools_for_tests()
    assert cp.resolve_entry("openrouter").id == entry.id


def test_a_pool_entry_whose_id_is_a_list_does_not_stop_the_merge():
    entry = {"id": ["a"], "access_token": "t"}
    assert cp.merge_stores({}, {"pools": {"zai": [entry]}})["pools"] == {"zai": [entry]}


def test_a_stored_key_that_is_a_number_is_no_key(state):
    (state / "keys.json").write_text(json.dumps({"zai": 5, "openrouter": KEY}), encoding="utf-8")
    assert keys._read_keys() == {"openrouter": KEY}


def test_a_space_after_the_state_folder_makes_no_second_folder(state, monkeypatch):
    monkeypatch.setenv("HARNESS_STATE_DIR", f"{state} ")
    keys._write_keys({"openrouter": KEY})
    assert (state / "keys.json").exists()
    # Windows takes the space off by itself, so count the folders.
    assert [name for name in os.listdir(state.parent) if name.startswith(state.name)] == [state.name]


# -- encrypted sessions -----------------------------------------------------


def _child(state_dir, sid="sealedsid", **nest):
    store = SessionStore(os.path.join(state_dir, "harness_sessions.json"))
    row = store.create("t", repo="/work", workspace_root="/work")
    with store._lock:
        saved = next(r for r in store._sessions if r["id"] == row["id"])
        saved.update(id=sid, sealed=True, nest={"parent_id": "p", "name": "kid", **nest})
    return store


def test_a_report_that_starts_like_sealed_text_is_sealed(sealed):  # noqa: F811
    store = _child(sealed[0], report=seal.TEXT_PREFIX + " the save room is north")
    store._save()
    raw = open(store.path, encoding="utf-8").read()
    assert "save room" not in raw
    again = SessionStore(store.path)
    row = next(r for r in again.rows() if r["id"] == "sealedsid")
    assert row["nest"]["report"].endswith("the save room is north")


def test_one_damaged_row_does_not_stop_the_save(sealed, monkeypatch):  # noqa: F811
    store = _child(sealed[0], report="north")
    store.create("another", repo="/work", workspace_root="/work")

    def broken(_sid):
        raise ValueError("damaged key file")

    monkeypatch.setattr(seal, "codec_for", broken)
    store._save()
    raw = open(store.path, encoding="utf-8").read()
    assert "north" not in raw and len(json.loads(raw)["sessions"]) == 2


def test_a_child_that_does_not_start_leaves_no_key_file(sealed, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(seal, "strict", lambda: False)
    h = Harness(tmp_path)

    def no_tree(repo, branch):
        raise RuntimeError("no room")

    h.sup.svc.add_worktree = no_tree
    row = h.store.create("p", repo="/work", workspace_root="/work")
    folder = os.path.join(seal.seal_dir(), "sessions")
    before = sorted(os.listdir(folder))
    made = []
    real = h.store.create_child
    h.store.create_child = lambda *a, **k: made.append(real(*a, **k)) or made[-1]
    answer = h.sup.start(FakeRunner(row["id"]), name="kid-one", brief="b")
    assert not answer["ok"] and "no room" in answer["error"], answer
    assert seal.is_sealed(row["id"]) and made[0].get("sealed")
    assert sorted(os.listdir(folder)) == before


# -- Send now ---------------------------------------------------------------


def test_send_now_with_no_turn_keeps_a_recovery(tmp_path):
    session, svc = _session(tmp_path)
    sent = post_session_steer({"text": "wrong room"}, svc)[1]["input_id"]
    session.admit_session_action(ActionKind.RECOVER, "go on", expected_turn_id="t1")
    assert post_session_queue({"send_now": sent}, svc)[0] == 200
    assert [a.text for a in session._action_store()] == ["go on"]


def test_two_send_now_at_one_moment_both_answer_yes(tmp_path):
    session, svc = _session(tmp_path)
    first, second = (post_session_steer({"text": text}, svc)[1]["input_id"] for text in ("one", "two"))
    session.drop_queued_steers(keep_live=True)
    real = session.send_prompt_next

    def other_first(input_id):
        # The other request ends the turn between the check and the queue of this one.
        session.send_prompt_next = real
        with input_admission(session):
            session.retire_input_receipts_after_stop(first)
        from harness.input_receipts import InputReceiptError
        raise InputReceiptError("input_stopped", "Stop cancelled this input admission.")

    session.send_prompt_next = other_first
    code, reply = post_session_queue({"send_now": second}, svc)
    assert code == 200 and reply["item"]["text"] == "two"
    assert {row["id"] for row in session.list_prompts()} == {first, second}


def test_send_now_during_a_project_check_is_no_failed_check(tmp_path):
    from harness.command_policy import kill_owned_command_procs
    stop, out = threading.Event(), []
    command = f'"{sys.executable}" -c "import time; time.sleep(30)"'
    work = threading.Thread(target=lambda: out.append(run_verify(str(tmp_path), command, [], 30, stop)), daemon=True)
    work.start()
    end = time.monotonic() + 15
    while not kill_owned_command_procs([stop], cut=True)["killed"]:
        assert time.monotonic() < end
        time.sleep(0.01)
    work.join(15)
    assert out == [(False, STOPPED)]
    assert run_project_command([sys.executable, "-c", "raise SystemExit(3)"], shell=False, cwd=None, timeout=30)[::2] == (3, "ok")


# -- requests ---------------------------------------------------------------


def test_a_new_driver_knows_the_refused_beta(monkeypatch):
    from pmharness.drivers import anthropic
    from test_anthropic_streaming import _opus56
    monkeypatch.setattr(anthropic, "_TOKEN_COUNT_REFUSED", set())
    beta = anthropic._TOKEN_COUNT_BETA
    first = _opus56(monkeypatch)
    assert beta in first._headers()["anthropic-beta"]
    assert first._retry_after_http_error(400, f"Unexpected value `{beta}`")
    assert not first._retry_after_http_error(400, f"Unexpected value `{beta}`")
    assert beta not in _opus56(monkeypatch)._headers().get("anthropic-beta", "")


def test_a_key_that_rests_names_the_status_once(monkeypatch, tmp_path):
    session, _svc = _session(tmp_path)
    seen = []
    real = type(session)._humanize_pilot_error
    monkeypatch.setattr("harness.accounts.waiting_limit", lambda *_: ("HTTP 429: too many requests, retry after 9 seconds", 0))
    monkeypatch.setattr("harness.accounts.usage_limit_text", lambda *_: "")
    monkeypatch.setattr(type(session), "_humanize_pilot_error", lambda self, e, **k: seen.append(str(e)) or real(self, e, **k))
    text = session._humanize_pilot_error("HTTP 401: invalid api key")
    assert "HTTP 429: HTTP 429" not in text
    assert seen[1:] == ["HTTP 429: too many requests, retry after 9 seconds"]


@pytest.mark.parametrize("http", [False, True])
def test_a_call_after_a_stop_does_not_go_out(http, monkeypatch):
    from harness.mcp_client import StdioMcpClient
    from harness.mcp_http_client import HttpMcpClient
    if http:
        server = HttpMcpClient("s", "http://127.0.0.1:9/mcp")
        monkeypatch.setattr(server._opener, "open", lambda *a, **k: pytest.fail("the call went out"))
        call = lambda: server._post(server._call("tools/call", {}), 5)  # noqa: E731
    else:
        server = StdioMcpClient("s", "unused", [])
        monkeypatch.setattr(server, "_send", lambda _m: pytest.fail("the call went out"))
        call = lambda: server._request("tools/call", {})  # noqa: E731
    scope = RequestAbort()
    scope.abort()
    with request_scope(scope), pytest.raises(McpError) as caught:
        call()
    assert "stopped by the user" in str(caught.value) and not caught.value.outcome_unknown


def test_a_refused_worker_model_has_one_full_stop(monkeypatch):
    from types import SimpleNamespace

    from harness import flows
    monkeypatch.setattr("harness.swarm_model_pin.resolve_swarm_model_pin",
                        lambda *a, **k: {"demoted": True, "reason": "I do not know this name."})
    ctx = SimpleNamespace(problems=[], primary="agentic", allowed_adapters=None)
    assert flows._resolve_pin("no-such-model", "node a", ctx) is None
    assert ctx.problems == ["node a model 'no-such-model': I do not know this name. "
                            "Choose an exact Models-enabled live worker model."]


@pytest.mark.parametrize("secure", [False, True])
def test_a_stop_before_the_connection_is_open_sent_nothing(secure, monkeypatch):
    from harness.mcp_http_client import HttpMcpClient
    from pmharness.drivers import stoppable_net
    scope = RequestAbort()
    server = HttpMcpClient("s", f"http{'s' if secure else ''}://127.0.0.1:9/mcp")

    def stop_in_the_lookup(*_args):
        scope.abort()
        stoppable_net.check_aborted()

    monkeypatch.setattr("harness.web_tools._Pinned.dial", stop_in_the_lookup)
    with request_scope(scope), pytest.raises(McpError) as caught:
        server._post(server._call("tools/call", {}), 5)
    assert "stopped by the user" in str(caught.value) and not caught.value.outcome_unknown


# -- workers ------------------------------------------------------------------


def test_a_worker_with_an_empty_answer_has_no_finding():
    from types import SimpleNamespace

    from pmharness.bridge import _compact_artifact, rescue_analysis_compact
    task = "Look at the tests and name each file that has no test for the save room."
    row = SimpleNamespace(type="verification", confidence=0.9, payload={"check": task, "failure": None, "last_message": ""})
    assert [r["type"] for r in rescue_analysis_compact([_compact_artifact(row)])] == ["verification"]
    row.payload["stdout"] = "The file rooms.py has no test. The file doors.py has a test for each function."
    row.payload["check"] = "passed"
    assert [r["type"] for r in rescue_analysis_compact([_compact_artifact(row)])] == ["verification", "finding"]


def test_the_model_of_a_claude_worker_has_one_prefix():
    from harness.model_identity import envelope_model_id
    assert envelope_model_id("native", "claude-code/claude-opus-5-6") == "native/claude-opus-5-6"
    assert envelope_model_id("native", "claude-opus-5-6") == "native/claude-opus-5-6"
    assert envelope_model_id("agentic", "anthropic/claude-opus-5-6") == "agentic/anthropic/claude-opus-5-6"


# -- found by the audit of these fixes ----------------------------------------


@pytest.mark.parametrize("exit_code,look,limit", [(0, 0.5, 30), (3, 0.5, 30), (0, 60, 5)])
def test_a_check_that_leaves_a_program_behind_keeps_its_result(tmp_path, monkeypatch, exit_code, look, limit):
    monkeypatch.setattr("harness.project_command._LOOK_SECONDS", look)
    code = ("import subprocess, sys; print('checked', flush=True); "
            "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(20)'], start_new_session=True); "
            "sys.exit(int(sys.argv[1]))")
    begin = time.monotonic()
    out = run_project_command([sys.executable, "-c", code, str(exit_code)], shell=False, cwd=str(tmp_path), timeout=limit)
    assert (out[0], out[1].split(), out[2]) == (exit_code, ["checked"], "ok")
    assert time.monotonic() - begin < 18


def test_encrypted_text_stays_when_its_key_file_is_gone(sealed, monkeypatch):  # noqa: F811
    text = seal.codec_for("sealedsid").seal_text("nest", "north")
    os.unlink(seal.session_key_path("sealedsid"))
    seal._codecs.clear()
    from harness.sessions import _disk_row
    row = {"id": "sealedsid", "sealed": True, "nest": {"parent_id": "p", "name": "kid", "report": text}}
    assert _disk_row(row)["nest"]["report"] == text
    assert _disk_row({**row, "nest": {**row["nest"], "report": "north"}})["nest"]["report"] == ""


@pytest.mark.parametrize("line,found", [
    ("check: lint", "check"), ("check::", "check"), ("lint check:", "check"), ("check := 1", None), ("check ::= 1", None),
    ("check: X := 1", None), ("check: export X = 1", None), ("check: ; X=1 pytest", "check"),
    ("all:\n\tcheck: x", None), ("check = a:b", None),
])
def test_a_makefile_target_is_a_rule(tmp_path, line, found):
    from harness.verify import _makefile_has_target
    (tmp_path / "Makefile").write_text(line + "\n", encoding="utf-8")
    assert _makefile_has_target(str(tmp_path), "check") == found


def test_gate_commands_split_at_both_signs():
    from harness.quality_gate import _parse_cmds
    assert _parse_cmds("echo a;;;echo b\necho c; echo d") == ["echo a", "echo b", "echo c; echo d"]
    assert _parse_cmds([None, "make test", " "]) == ["make test"]


def test_an_inspect_run_does_not_use_the_real_list_of_disconnects(state, monkeypatch):
    real = state / "real.json"
    real.write_text("[]", encoding="utf-8")
    monkeypatch.setattr(keys, "_DISCONNECTED_FILE", str(real))
    monkeypatch.setattr(keys, "_state_dir_under_product_home", lambda _d: True)
    assert keys._disconnected_file_path() == str(real)
    monkeypatch.setattr(keys, "inspect_mode", lambda: True)
    assert keys._disconnected_file_path() == str(state / "disconnected.json")


@pytest.mark.parametrize("error,named", [
    ("HTTP 404: The model gpt-5 does not exist. Please try again with another model", True),
    ("HTTP 403: You do not have access to model gpt-5", True),
    ("HTTP 404: model gpt-5 is unavailable, try again later", False),
])
def test_a_model_that_the_key_cannot_use_is_named(tmp_path, error, named):
    session, _svc = _session(tmp_path)
    assert ("isn't available on your current" in session._humanize_pilot_error(error)) is named


def test_a_wrong_claude_name_gets_no_registry_row(monkeypatch, tmp_path):
    from harness.marionette_registry import ensure_claude_worker_row
    path = tmp_path / "models.json"
    monkeypatch.setenv("PUPPETMASTER_MODELS_PATH", str(path))
    path.write_text(json.dumps({"version": 1, "models": []}), encoding="utf-8")
    assert not ensure_claude_worker_row("claude-opus-4-foo")
    assert ensure_claude_worker_row("claude-sonnet-4-20250514")


def test_a_finding_about_an_auth_failure_is_no_dead_key():
    from pmharness.bridge import _is_auth_failure_tag
    assert not _is_auth_failure_tag(None, "Auth failure path leaks a token")
    assert _is_auth_failure_tag(None, "AUTH FAILURE: provider 'zai' rejected the API key")


def test_a_stream_that_timed_out_says_continue(tmp_path):
    session, _svc = _session(tmp_path)
    text = session._humanize_pilot_error("OpenCode Go Responses stream timed out (last event: response.created)")
    assert "timed out waiting for a stream finish (last event: response.created). Press Continue" in text


def test_a_provider_message_with_a_key_in_it_is_shown_masked(tmp_path):
    session, _svc = _session(tmp_path)
    body = json.dumps({"error": {"message": f"bad header Bearer {KEY}", "code": 1}})
    text = session._humanize_pilot_error(f"HTTP 400: {body}")
    assert text.startswith("pilot: the provider returned HTTP 400: bad header") and "Zq7L" not in text
