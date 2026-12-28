from __future__ import annotations

"""Faults of turns, inputs, sessions and settings that the port comparison found."""

import json
import os
import threading
from types import SimpleNamespace

import pytest

from harness.api.session_control import (
    SessionControlServices,
    post_session_steer,
)
from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.pilot import PilotAction
from harness.session_actions import ActionKind
from pmharness.drivers.base import DriverResponse


# -- a session with a scripted model -----------------------------------------


def call(name, args=None, cid="c1"):
    return {"id": cid, "type": "function",
            "function": {"name": name, "arguments": json.dumps(args or {})}}


class Scripted:
    """Gives the replies in order: a text, or a list of tool calls."""

    name = "scripted"

    def __init__(self, *replies):
        self.replies = list(replies)
        self.requests = []

    def chat(self, messages, tools=None, system=None, **_kw):
        self.requests.append(json.loads(json.dumps(messages)))
        reply = self.replies.pop(0) if self.replies else "Done."
        calls = reply if isinstance(reply, list) else []
        return DriverResponse(
            text="" if calls else reply, tokens_out=5, latency_ms=1.0,
            meta={"tool_calls": calls, "reasoning": "",
                  "finish_reason": "tool_calls" if calls else "stop"})

    def result_of(self, cid):
        """The text of a tool result in the last request."""
        return next(m["content"] for m in reversed(self.requests[-1])
                    if m.get("role") == "tool" and m.get("tool_call_id") == cid)


@pytest.fixture
def make(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("HARNESS_REPO", "")
    monkeypatch.setattr("harness.send_loop.profile_skips_auto_inject",
                        lambda session, user_message="": (True, True))
    monkeypatch.setattr("harness.hooks.run_hooks", lambda *_a, **_k: None)
    state, repo = tmp_path / "state", tmp_path / "repo"
    state.mkdir()
    repo.mkdir()

    def build(*replies, sid="turns"):
        session = ConversationalSession(HarnessConfig(
            driver="stub-oracle-v2", state_dir=str(state), repo=str(repo), auto_verify=False))
        session.harness_session_id = sid
        session.config.no_delegation = True
        session.pilot = Scripted(*replies)
        session._get_codegraph_context = lambda _msg: ""
        return session

    return build


def services(session):
    return SessionControlServices(
        cfg=getattr(session, "config", None), get_pilot=lambda: session,
        get_runners=lambda: {getattr(session, "harness_session_id", ""): session},
        gate_active_pilot_ready=lambda: None, stash_put=lambda *_: "",
        save_active_transcript=lambda: None, upload_dir=getattr(session, "state_dir", ""),
        diag=lambda *_a, **_k: None)


# -- recover, starts and steers ----------------------------------------------


def test_the_text_of_a_recover_gets_to_the_model(make):
    session = make("Done.")
    code, body = post_session_steer(
        {"text": "Words of a recovery", "recover": True, "expected_turn_id": "t"}, services(session))
    assert code == 200, body
    assert session.has_pending_steer()
    list(session.send("go on"))
    assert "Words of a recovery" in json.dumps(session.pilot.requests)
    assert [r["status"] for r in session.input_receipts()] == ["injected", "injected"]



@pytest.mark.parametrize("kind,drain", [(ActionKind.MAILBOX, "drain_mailbox"), (ActionKind.STEER, "drain_steer")])
def test_a_disk_that_fills_up_in_a_drain_loses_no_input(make, monkeypatch, kind, drain):
    import harness.input_receipts as receipts

    session = make()
    for n in range(3):
        session.admit_session_action(kind, f"text {n}")
    write, texts = receipts.write_json, ["text 0", "text 1", "text 2"]

    def fill_after(good_writes):
        def disk(*args, **kwargs):
            nonlocal good_writes
            if not good_writes:
                raise OSError("disk full")
            good_writes -= 1
            return write(*args, **kwargs)
        return disk

    drained = []
    # No write works, then only one: the batch must not be left half moved.
    for good_writes in (0, 1):
        with monkeypatch.context() as patch:
            patch.setattr(receipts, "write_json", fill_after(good_writes))
            try:
                drained = getattr(session, drain)()
            except receipts.InputReceiptError:
                assert [r["status"] for r in session.input_receipts()] == ["accepted"] * 3
    assert drained == texts



# -- brakes ------------------------------------------------------------------



# -- tools -------------------------------------------------------------------


def test_cancel_job_finds_a_job_of_the_session_store(make):
    from puppetmaster.models import JobStatus

    session = make()
    store = session.durable.store
    job = store.create_job("goal")
    store.update_job_status(job.id, JobStatus.RUNNING)
    ok, _status, text = session._do_cancel_job(
        PilotAction(kind="cancel_job", arguments={"job_id": job.id}))
    assert ok, text
    assert store.get_job(job.id).status == JobStatus.CANCELLED



def test_peek_history_shows_the_result_of_the_step_before(make):
    from harness.sessions import save_transcript

    session = make([call("read_file", {"path": "a.txt"}, "c1")],
                   [call("peek_history", {"limit": 20}, "c2")], "Done.")
    with open(os.path.join(session.config.repo, "a.txt"), "w", encoding="utf-8") as fh:
        fh.write("words of the file\n")
    for event in session.send("read, then peek"):
        # The app writes the transcript at each event.
        save_transcript(session.state_dir, "turns", session.export_transcript_data())
    text = session.pilot.result_of("c2")
    assert "words of the file" in text
    assert "(no result:" not in text


@pytest.mark.parametrize("kind", ["write_file", "edit_file"])
def test_a_closed_file_is_not_changed(make, kind):
    from harness.privacy_paths import save_forbidden_patterns

    session = make()
    save_forbidden_patterns(["*.pem"], state_dir=session.state_dir)
    path = os.path.join(session.config.repo, "k.pem")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("old key")
    act = PilotAction(kind=kind, path="k.pem", content="new", old_str="old", new_str="new")
    ok, status, _text = getattr(session, f"_do_{kind}")(act)
    assert (ok, status) == (False, "forbidden")
    with open(path, encoding="utf-8") as fh:
        assert fh.read() == "old key"


# -- what goes to the provider -----------------------------------------------


def test_our_own_fields_do_not_go_to_the_provider(make):
    session = make()
    session._history += [
        {"role": "user", "content": "a", "source": "requirement_check", "secret_request_resume": True},
        {"role": "system", "content": "b", "source": "goal_mode"},
    ]
    sent = session._messages_for_provider()
    assert [sorted(m) for m in sent] == [["content", "role"]] * 2
    assert sent[1]["role"] == "user"



# -- a move to another folder ------------------------------------------------


@pytest.fixture
def moved(make, tmp_path, monkeypatch):
    new = tmp_path / "new"
    new.mkdir()
    (new / "README.md").write_text("new text\n", encoding="utf-8")
    (tmp_path / "repo" / "README.md").write_text("old text\n", encoding="utf-8")
    asked = []

    def relocate(body):
        asked.append(body)
        return 200, {"ok": True, "active": body["session_id"]}

    monkeypatch.setattr("harness.server._handle_session_relocate", relocate)
    return SimpleNamespace(make=make, new=str(new), asked=asked)


def test_a_read_after_a_move_is_of_the_new_folder(moved):
    read = {"path": "README.md"}
    session = moved.make([call("read_file", read, "c1")],
                         [call("relocate_session", {"workspace_root": moved.new}, "c2")],
                         [call("read_file", read, "c3")], "Done.")
    list(session.send("read, move, read"))
    assert "new text" in session.pilot.result_of("c3")
    assert session._checkpoints.repo == session.config.repo == moved.new



# -- an edit that the user takes back ----------------------------------------



# -- goal, gate and compaction -----------------------------------------------


def test_the_end_of_a_goal_budget_is_saved(make):
    session = make("Done.")
    session.set_session_goal("a goal", token_budget=1)
    session._last_turn_tokens = 5
    session._session_goal.token_count = 1
    events = list(session.send("go"))
    assert "token_budget" in [(e.data or {}).get("reason") for e in events if e.kind == "notice"]
    assert session._session_goal.status == "paused"
    saved = session._goal_store.load()
    assert (saved.status, saved.budget_exceeded) == ("paused", True)



@pytest.mark.parametrize("summarizer", ["", "small-model"])
def test_a_secret_does_not_go_into_the_summary(make, monkeypatch, summarizer):
    monkeypatch.setenv("HARNESS_COMPACTION_RESIDUAL", "summary")
    monkeypatch.setattr("harness.compaction_mixin.MIN_COMPACTABLE_TOKENS", 0)
    monkeypatch.setattr("harness.compaction_mixin.compaction_summarizer_model", lambda *_a, **_k: summarizer)
    session = make()
    session.config.max_context_tokens = 4000
    text = ("## Historical Task Snapshot\nThe build of the app failed in the last step of the work.\n"
            "## Resolved\nERROR: refused token=abcdefg8\n## Pending / Open Questions\nNone.\n"
            "## Key Facts / Decisions / Files\na.py\n")

    class Small(Scripted):
        def complete(self, *_a, **_k):
            return DriverResponse(text=text, tokens_out=5, latency_ms=1.0)

        def chat(self, *_a, **_k):
            return self.complete()

        def fork_for_compaction(self, *, model):
            return self

    session.pilot = Small()
    session._history.append({"role": "user", "content": "ERROR: refused token=abcdefg8"})
    for n in range(12):
        session._history += [{"role": "user", "content": f"{n} " + "A" * 300},
                             {"role": "assistant", "content": f"{n} " + "B" * 300}]
    events = list(session._maybe_compact_history(force=True))
    assert not events[-1].data.get("aborted"), events[-1].data
    row = next(m for m in session._history if m.get("_compressed_summary"))
    assert "refused" in row["content"]
    assert "abcdefg8" not in row["content"]


# -- settings ----------------------------------------------------------------



def test_saved_settings_come_back_at_the_next_start(tmp_path, monkeypatch):
    import harness.server as srv

    path = tmp_path / "env_settings.json"
    path.write_text(json.dumps({
        "HARNESS_VERIFY_COMMAND": "echo a", "HARNESS_AUTO_VERIFY": "false",
        "PUPPETMASTER_OUTPUT_STYLE": "ste", "PATH_OF_OTHERS": "x"}), encoding="utf-8")
    monkeypatch.setattr(srv, "_env_settings_path", lambda: str(path))
    monkeypatch.setattr(srv, "_cfg", HarnessConfig())
    # setenv first, so that monkeypatch takes away what the load writes.
    for name in ("HARNESS_VERIFY_COMMAND", "HARNESS_AUTO_VERIFY", "PUPPETMASTER_OUTPUT_STYLE", "PATH_OF_OTHERS"):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    srv._load_env_settings()
    assert (srv._cfg.verify_command, srv._cfg.auto_verify) == ("echo a", False)
    assert os.environ["PUPPETMASTER_OUTPUT_STYLE"] == "ste"
    assert "PATH_OF_OTHERS" not in os.environ


@pytest.fixture
def settings(monkeypatch):
    from harness.api.settings import SettingsServices

    def pilot(driver):
        return SimpleNamespace(_busy=threading.Lock(), _auto_distill=False,
                               config=SimpleNamespace(driver=driver, auto_verify=True, verify_command=""))

    box = SimpleNamespace(pilot=pilot("old"), old=None)
    cfg = SimpleNamespace(driver="old", reach="", budget=3, repo="", auto_verify=True, verify_command="")

    def rebuild():
        box.old, box.pilot = box.pilot, pilot(cfg.driver)

    box.svc = SettingsServices(
        cfg=cfg, get_pilot=lambda: box.pilot, get_session=lambda: None, parse_bool=bool,
        set_api_key=lambda *_: None, clear_api_key=lambda *_: None, rebuild_pilot_and_session=rebuild,
        available_pilots=lambda: ["old", "new"], save_workspace_driver=lambda *_: None,
        persist_env_setting=lambda *_: None, get_settings_dict=lambda: {})
    monkeypatch.setattr("harness.model_visibility.catalog", lambda **_k: [])
    for name in ("HARNESS_AUTO_DISTILL", "HARNESS_VERIFY_COMMAND", "HARNESS_AUTO_VERIFY"):
        monkeypatch.setenv(name, "")
    return box



def test_a_new_check_counts_in_the_open_session(settings):
    from harness.api.settings import post_settings

    assert post_settings({"verifyCommand": "echo a", "autoVerify": False}, settings.svc)[0] == 200
    config = settings.pilot.config
    assert (config.verify_command, config.auto_verify) == ("echo a", False)



# -- sessions ----------------------------------------------------------------



# -- the web server ----------------------------------------------------------
