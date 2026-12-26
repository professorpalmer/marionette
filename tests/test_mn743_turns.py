from __future__ import annotations

"""Faults of turns, inputs, sessions and settings that the port comparison found."""

import http.client
import json
import os
import subprocess
import sys
import threading
from types import SimpleNamespace

import pytest

from harness import pilot_guards
from harness.api.session_control import (
    SessionControlServices,
    get_session_swarm_results,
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


def test_the_document_of_a_recover_gets_to_the_model(make):
    session = make("Done.")
    uploads = os.path.join(session.state_dir, "uploads")
    os.mkdir(uploads)
    path = os.path.join(uploads, "notes.txt")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("words of the document")
    svc = services(session)
    svc.upload_dir = uploads
    code, body = post_session_steer(
        {"text": "", "documents": [{"path": path}], "recover": True, "expected_turn_id": "t"}, svc)
    assert code == 200, body
    list(session.send("go on"))
    assert "words of the document" in json.dumps(session.pilot.requests)


def test_mail_over_the_limit_of_one_drain_comes_with_the_next(make):
    session = make()
    for n in range(23):
        session.admit_session_action(ActionKind.MAILBOX, f"mail {n}")
    first = session.drain_mailbox()
    assert len(first) == 20
    assert first + session.drain_mailbox() == [f"mail {n}" for n in range(23)]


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


def test_a_stop_does_not_count_a_queued_start_as_a_steer(make):
    session = make()
    assert post_session_steer({"text": "a start", "turn_input_mode": "start_if_idle"},
                              services(session))[0] == 200
    session.enqueue_steer("a steer")
    assert session.drop_queued_steers() == []
    assert [row["text"] for row in session.held_prompts()] == ["a steer"]


def test_a_start_leaves_the_list_when_its_turn_runs(make):
    session = make("Done.")
    post_session_steer({"text": "a start", "turn_input_mode": "start_if_idle"}, services(session))
    assert len(session._session_actions) == 1
    item = session.list_prompts()[0]
    list(session.send("a start", input_id=item["input_id"]))
    assert list(session._session_actions) == []


def test_each_call_of_a_step_runs_when_no_steer_waits(make):
    session = make([call("list_dir", {"path": "."}, "c1"), call("list_dir", {"path": "sub"}, "c2")], "Done.")
    os.mkdir(os.path.join(session.config.repo, "sub"))
    list(session.send("look"))
    assert "superseded" not in session.pilot.result_of("c2")


def test_an_open_tool_pair_is_no_steer(make):
    session = make()
    session._history.append({"role": "assistant", "content": "", "tool_calls": [call("list_dir")]})
    list(session._check_and_inject_steer())
    assert session._steer_pending is False
    session.enqueue_steer("stop that")
    list(session._check_and_inject_steer())
    assert session._steer_pending is True


# -- brakes ------------------------------------------------------------------


def test_a_limit_that_is_no_number_does_not_stop_the_start(tmp_path):
    env = {**os.environ, "HARNESS_LOOP_REPEAT_CAP": "x", "HARNESS_STAGNATION_STREAK_CAP": "x",
           "HOME": str(tmp_path)}
    done = subprocess.run([sys.executable, "-c", "import harness.pilot_guards"], env=env,
                          cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr


def test_a_limit_that_is_saved_counts_after_the_import(monkeypatch):
    act = PilotAction(kind="read_file", path="a.txt")
    state = pilot_guards.new_turn_guard_state("read it")
    pilot_guards.record_action_execution(state, "read_file", act)
    pilot_guards.record_successful_result(state, "read_file", act, "text")
    assert pilot_guards.check_loop_guard(state, "read_file", act).replay is True
    monkeypatch.setenv("HARNESS_LOOP_REPEAT_CAP", "1")
    verdict = pilot_guards.check_loop_guard(state, "read_file", act)
    assert verdict.reason == "loop" and "cap=1" in verdict.message


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no named pipes here")
def test_a_named_pipe_in_the_folder_does_not_block_the_turn(tmp_path):
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    pipe = tmp_path / "pipe"
    os.mkfifo(pipe)
    out = []
    worker = threading.Thread(
        target=lambda: out.append(pilot_guards.workspace_source_stats(str(tmp_path))), daemon=True)
    worker.start()
    worker.join(10)
    if worker.is_alive():
        os.close(os.open(pipe, os.O_WRONLY | os.O_NONBLOCK))
    assert out == [(1, 1)]


def test_two_reads_of_a_path_with_a_zero_byte_do_not_end_the_turn(make):
    bad = {"path": "x\0y"}
    session = make([call("read_file", bad, "c1")], [call("read_file", bad, "c2")], "All good.")
    events = list(session.send("read"))
    assert events[-1].kind == "assistant_done" or any(e.kind == "assistant_done" for e in events)
    assert not [e for e in events if e.kind == "error"]
    results = [m for m in session._history if m.get("role") == "tool"]
    assert [m["tool_call_id"] for m in results] == ["c1", "c2"]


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


def test_list_dir_of_an_internal_address_gives_the_list(make):
    session = make([call("list_dir", {"path": "job://"})], "Done.")
    events = list(session.send("list the jobs"))
    assert not [e for e in events if e.kind == "error"]
    assert "job://" in session.pilot.result_of("c1")
    assert "unpack" not in session.pilot.result_of("c1")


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


def test_half_of_a_surrogate_pair_does_not_break_the_session(make):
    session = make()
    session._history.append({"role": "assistant", "content": "", "tool_calls": [call("read_file")]})
    session._append_action_result(PilotAction(kind="read_file", path="a", tool_call_id="c1"),
                                  "c1", "\ud800x", True)
    assert session._history[-1]["content"] == "�x"
    # A session that an older version left with a half.
    session._history.append({"role": "user", "content": [{"type": "text", "text": "y\udc00 \U0001f600"}]})
    text = json.dumps(session._messages_for_provider(), ensure_ascii=False)
    text.encode("utf-8")
    assert "y� \U0001f600" in text


def test_the_check_of_autopilot_hides_a_secret_of_the_user(make, monkeypatch):
    monkeypatch.setattr("harness.secret_vault._values_locked", lambda: ["words-of-a-secret"])
    session = make()
    session.config.verify_cmd = "echo words-of-a-secret"
    passed, output = session._run_verification()
    assert passed and output.strip() == "REDACTED"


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


def test_a_move_of_another_session_leaves_this_turn_in_its_folder(moved):
    session = moved.make([call("relocate_session", {"workspace_root": moved.new, "session_id": "other"})], "Done.")
    before = session.config.repo
    list(session.send("move the other one"))
    assert moved.asked[0]["session_id"] == "other"
    assert session.config.repo == before


@pytest.mark.parametrize("name,args", [
    ("session_bank", {"session_id": 5}),
    ("relocate_session", {"session_id": 5, "title": 7}),
])
def test_a_name_that_is_no_text_does_not_end_the_turn(moved, name, args):
    if name == "relocate_session":
        args = {**args, "workspace_root": moved.new}
    session = moved.make([call(name, args)], "All good.")
    events = list(session.send("go"))
    assert not [e for e in events if e.kind == "error"]
    assert "(no result:" not in session.pilot.result_of("c1")


# -- an edit that the user takes back ----------------------------------------


def test_the_cancel_of_an_edit_keeps_the_thoughts(make):
    session = make("Done.")
    session.retain_reasoning = True
    list(session.send("one"))
    session._history[-1]["reasoning_envelope"] = {"kept": True}
    assert session.rewind_to_user_ordinal(0)["ok"]
    assert session.restore_rewind_stash()["ok"]
    assert session.retain_reasoning is True
    assert session._history[-1]["reasoning_envelope"] == {"kept": True}


def test_a_program_does_not_go_on_with_its_old_copy_after_an_edit(make):
    session = make("Done.")
    list(session.send("old words"))
    session.pilot._harness_session_id = "turns"
    assert session.rewind_to_user_ordinal(0)["ok"]
    assert session.pilot._harness_session_id is None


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


def test_the_gate_of_autopilot_runs_only_when_it_is_on(make):
    from harness.quality_gate import QualityGateRunner

    def outcomes(on_auto):
        session = make()
        session._quality_gate = QualityGateRunner(
            cmds=["exit 0"], max_attempts=3, max_seconds=60, on_auto=on_auto)
        return {e.data["outcome"] for e in session.run_auto("a small thing") if e.kind == "quality_gate"}

    assert outcomes(True) == {"passed"}
    assert outcomes(False) == set()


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


def test_auto_distill_can_be_off(make, monkeypatch):
    monkeypatch.setenv("HARNESS_AUTO_DISTILL", "off")
    assert make()._auto_distill is False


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


def test_an_option_beside_a_new_model_goes_to_the_new_session(settings):
    from harness.api.settings import post_settings

    assert post_settings({"driver": "new", "auto_distill": True}, settings.svc)[0] == 200
    assert settings.pilot.config.driver == "new"
    assert settings.pilot._auto_distill is True
    assert settings.old._auto_distill is False


def test_a_new_check_counts_in_the_open_session(settings):
    from harness.api.settings import post_settings

    assert post_settings({"verifyCommand": "echo a", "autoVerify": False}, settings.svc)[0] == 200
    config = settings.pilot.config
    assert (config.verify_command, config.auto_verify) == ("echo a", False)


def test_a_local_model_is_ready_with_no_key(monkeypatch):
    import harness.server as srv
    from pmharness.drivers.openai_compat import OpenAICompatDriver

    monkeypatch.delenv("LOCAL_MODEL_API_KEY", raising=False)
    monkeypatch.setattr(srv, "_available_pilots", lambda: [])

    def ready(base_url):
        monkeypatch.setattr(srv, "_pilot", SimpleNamespace(pilot=OpenAICompatDriver(
            name="local:a/b", model="b", base_url=base_url, api_key_env="LOCAL_MODEL_API_KEY")))
        return srv._get_settings_dict()["preflight_ok"]

    assert ready("http://127.0.0.1:9/v1") is True
    assert ready("https://models.example/v1") is False


def test_a_budget_of_infinity_is_a_bad_value(settings):
    from harness.api.settings import post_settings

    assert post_settings({"budget": float("inf")}, settings.svc)[0] == 400


# -- sessions ----------------------------------------------------------------


@pytest.fixture
def locked(tmp_path, monkeypatch):
    """Services with an open session and another one that is locked."""
    from contextlib import nullcontext

    from harness.seal import SealLocked
    from harness.sessions import SessionStore

    monkeypatch.setenv("HARNESS_REPO", "")
    store = SessionStore(str(tmp_path / "sessions.json"))
    target = store.create("locked", repo=str(tmp_path))["id"]
    opened = store.create("open", repo=str(tmp_path))["id"]

    def attach(*_a, **_k):
        raise SealLocked("locked")

    svc = SimpleNamespace(
        sessions=store, cfg=SimpleNamespace(repo=str(tmp_path)), pilot_swap_lock=nullcontext(),
        runners=SimpleNamespace(metadata_view=SimpleNamespace(invalidate=lambda: 1, restore=lambda _t: None)),
        save_active_transcript=lambda: None, is_app_install_root=lambda _p: False, attach_view=attach,
        note_boot_repo=lambda _r: None, record_recent_workspace=lambda _r: None, diag=lambda *_a, **_k: None,
        puppetmaster_available=lambda: False, set_codegraph_status=lambda *_: None,
        index_codegraph_bg=lambda _r: None)
    return SimpleNamespace(svc=svc, target=target, opened=opened)


def test_a_switch_to_a_locked_session_leaves_the_open_one_open(locked):
    from harness.api.sessions import post_sessions_switch
    from harness.seal import SealLocked

    assert locked.svc.sessions.active == locked.opened
    with pytest.raises(SealLocked):
        post_sessions_switch({"id": locked.target}, locked.svc)
    assert locked.svc.sessions.active == locked.opened


def test_a_move_of_a_locked_session_changes_nothing(locked, tmp_path):
    from harness.api.sessions import handle_session_relocate
    from harness.seal import SealLocked
    from harness.sessions import SessionStore

    def places(store):
        return [{k: row.get(k) for k in ("id", "workspace_root", "repo", "branch", "title")}
                for row in store.rows()]

    before = places(locked.svc.sessions)
    new = tmp_path / "new"
    new.mkdir()
    with pytest.raises(SealLocked):
        handle_session_relocate(
            {"session_id": locked.target, "workspace_root": str(new), "title": "Moved"}, locked.svc)
    assert locked.svc.sessions.active == locked.opened
    assert locked.svc.cfg.repo == str(tmp_path)
    assert places(locked.svc.sessions) == before
    assert places(SessionStore(str(tmp_path / "sessions.json"))) == before


def test_an_attach_of_a_locked_session_leaves_the_open_one_open(locked):
    from harness.api.sessions import post_sessions_attach
    from harness.seal import SealLocked

    with pytest.raises(SealLocked):
        post_sessions_attach({"id": locked.target}, locked.svc)
    assert locked.svc.sessions.active == locked.opened


def test_a_deleted_chat_leaves_no_second_opinion(tmp_path):
    from harness.advisor_consult import AdviceStore
    from harness.api.sessions import remove_session_transcript

    gone, kept = AdviceStore(str(tmp_path), "gone"), AdviceStore(str(tmp_path), "kept")
    remove_session_transcript("gone", state_dir=str(tmp_path))
    assert not gone.path.exists() and kept.path.exists()


def test_swarm_results_with_no_session():
    assert get_session_swarm_results(services(None)) == (200, {"results": []})


# -- the web server ----------------------------------------------------------


def test_a_bad_request_line_is_not_in_the_reply_and_the_log(monkeypatch):
    import harness.server as srv

    log = []
    monkeypatch.setattr("harness.diag.note", lambda *a, **k: log.append((a, k)))
    server = srv.ThreadingHTTPServer(("127.0.0.1", 0), srv.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=10)
        conn.connect()
        conn.sock.sendall(b"GET /api/x?a= b&token=SECRET HTTP/1.1\r\n\r\n")
        raw = b""
        while True:
            part = conn.sock.recv(65536)
            if not part:
                break
            raw += part
        conn.close()
    finally:
        server.shutdown()
        server.server_close()
    assert b"400" in raw
    assert b"SECRET" not in raw
    assert log and "SECRET" not in repr(log)
