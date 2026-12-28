"""Faults that the port of the backend to another language found in v0.9.767."""
from __future__ import annotations

import io
import json
import logging
import os

import pytest

from harness import diag, seal
from harness.api.session_control import post_session_queue, post_session_steer
from harness.pilot_replacement import input_admission
from harness.sessions import SessionStore
from test_sealed_stores import sealed  # noqa: F401 - a fixture
from test_send_now import _session
import sys
import threading
import time
from harness.project_command import run_project_command
from harness.verify import STOPPED, run_verify
from harness import credential_pool as cp
from harness import diag, keys, seal

KEY = "sk-ant-api03-" + "Zq7Lk2Vw9Xb4" * 4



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



# -- encrypted sessions -----------------------------------------------------


def _child(state_dir, sid="sealedsid", **nest):
    store = SessionStore(os.path.join(state_dir, "harness_sessions.json"))
    row = store.create("t", repo="/work", workspace_root="/work")
    with store._lock:
        saved = next(r for r in store._sessions if r["id"] == row["id"])
        saved.update(id=sid, sealed=True, nest={"parent_id": "p", "name": "kid", **nest})
    return store



def test_one_damaged_row_does_not_stop_the_save(sealed, monkeypatch):  # noqa: F811
    store = _child(sealed[0], report="north")
    store.create("another", repo="/work", workspace_root="/work")

    def broken(_sid):
        raise ValueError("damaged key file")

    monkeypatch.setattr(seal, "codec_for", broken)
    store._save()
    raw = open(store.path, encoding="utf-8").read()
    assert "north" not in raw and len(json.loads(raw)["sessions"]) == 2



# -- Send now ---------------------------------------------------------------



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



# -- requests ---------------------------------------------------------------



# -- workers ------------------------------------------------------------------



# -- found by the audit of these fixes ----------------------------------------



def test_encrypted_text_stays_when_its_key_file_is_gone(sealed, monkeypatch):  # noqa: F811
    text = seal.codec_for("sealedsid").seal_text("nest", "north")
    os.unlink(seal.session_key_path("sealedsid"))
    seal._codecs.clear()
    from harness.sessions import _disk_row
    row = {"id": "sealedsid", "sealed": True, "nest": {"parent_id": "p", "name": "kid", "report": text}}
    assert _disk_row(row)["nest"]["report"] == text
    assert _disk_row({**row, "nest": {**row["nest"], "report": "north"}})["nest"]["report"] == ""



def test_gate_commands_split_at_both_signs():
    from harness.quality_gate import _parse_cmds
    assert _parse_cmds("echo a;;;echo b\necho c; echo d") == ["echo a", "echo b", "echo c; echo d"]
    assert _parse_cmds([None, "make test", " "]) == ["make test"]



def test_a_provider_message_with_a_key_in_it_is_shown_masked(tmp_path):
    session, _svc = _session(tmp_path)
    body = json.dumps({"error": {"message": f"bad header Bearer {KEY}", "code": 1}})
    text = session._humanize_pilot_error(f"HTTP 400: {body}")
    assert text.startswith("pilot: the provider returned HTTP 400: bad header") and "Zq7L" not in text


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


def test_a_worker_with_an_empty_answer_has_no_finding():
    from types import SimpleNamespace

    from pmharness.bridge import _compact_artifact, rescue_analysis_compact
    task = "Look at the tests and name each file that has no test for the save room."
    row = SimpleNamespace(type="verification", confidence=0.9, payload={"check": task, "failure": None, "last_message": ""})
    assert [r["type"] for r in rescue_analysis_compact([_compact_artifact(row)])] == ["verification"]
    row.payload["stdout"] = "The file rooms.py has no test. The file doors.py has a test for each function."
    row.payload["check"] = "passed"
    assert [r["type"] for r in rescue_analysis_compact([_compact_artifact(row)])] == ["verification", "finding"]


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path))
    cp.clear_pools_for_tests()
    yield tmp_path
    cp.clear_pools_for_tests()


def test_an_inspect_run_does_not_use_the_real_list_of_disconnects(state, monkeypatch):
    real = state / "real.json"
    real.write_text("[]", encoding="utf-8")
    monkeypatch.setattr(keys, "_DISCONNECTED_FILE", str(real))
    monkeypatch.setattr(keys, "_state_dir_under_product_home", lambda _d: True)
    assert keys._disconnected_file_path() == str(real)
    monkeypatch.setattr(keys, "inspect_mode", lambda: True)
    assert keys._disconnected_file_path() == str(state / "disconnected.json")
