from __future__ import annotations

"""Faults of the turns group: sessions, compaction, guards, the server and the file tools."""

import io
import json
import os
from contextlib import nullcontext
from email.message import Message
from types import SimpleNamespace

import pytest

from harness import pilot_guards as guards
from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.pilot import PilotAction


@pytest.fixture
def session(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("HARNESS_REPO", "")
    repo = tmp_path / "repo"
    repo.mkdir()
    built = ConversationalSession(HarnessConfig(
        driver="stub-oracle-v2", state_dir=str(tmp_path / "state"), repo=str(repo), auto_verify=False))
    built.harness_session_id = "turns"
    return built


def link(path, target):
    try:
        path.symlink_to(target)
    except OSError:
        pytest.skip("symlinks not available")


# -- sessions ----------------------------------------------------------------


@pytest.fixture
def app(tmp_path, monkeypatch):
    """Session services on a real store. ``app.refuse`` makes each attach fail."""
    from harness.session_runners import LeaseExhaustedError
    from harness.sessions import SessionStore

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("HARNESS_REPO", "")
    root = tmp_path / "root"
    root.mkdir()
    box = SimpleNamespace(refuse=False, views=[], root=root)

    def attach(_sid, **kw):
        if box.refuse:
            raise LeaseExhaustedError("no free lease")
        box.views.append(kw.get("view_repo"))

    box.store = SessionStore(str(tmp_path / "sessions.json"))
    box.svc = SimpleNamespace(
        sessions=box.store, cfg=SimpleNamespace(repo=str(root)), pilot_swap_lock=nullcontext(),
        runners=SimpleNamespace(
            metadata_view=SimpleNamespace(invalidate=lambda: 1, restore=lambda _t: None),
            statuses=lambda: [], active_view_id=""),
        save_active_transcript=lambda: None, is_app_install_root=lambda _p: False, attach_view=attach,
        note_boot_repo=lambda _r: None, record_recent_workspace=lambda _r: None, diag=lambda *_a, **_k: None,
        puppetmaster_available=lambda: False, set_codegraph_status=lambda *_: None,
        index_codegraph_bg=lambda _r: None, get_codegraph_status=lambda _r: "none",
        get_pilot=lambda: None, attach_view_transcript_payload=lambda *_: {},
        lease_exhausted_body=lambda e: {"ok": False, "error": str(e)})
    return box


def test_an_attach_of_a_session_with_a_deleted_folder_uses_the_live_folder(app, tmp_path):
    from harness.api.sessions import post_sessions_attach

    sid = app.store.create("a", repo=str(tmp_path / "gone"))["id"]
    assert post_sessions_attach({"id": sid}, app.svc)[0] == 200
    assert app.views == [str(app.root)]


def test_a_move_to_a_folder_with_no_git_clears_the_branch(app, tmp_path):
    from harness.api.sessions import handle_session_relocate

    sid = app.store.create("a", repo=str(app.root), branch="feature-x")["id"]
    new = tmp_path / "new"
    new.mkdir()
    status, payload = handle_session_relocate({"session_id": sid, "workspace_root": str(new)}, app.svc)
    assert status == 200
    assert payload["session"]["branch"] == ""
    assert app.store.rows()[0]["branch"] == ""


@pytest.mark.parametrize("move", [False, True])
def test_a_refused_switch_with_no_open_session_opens_none(app, tmp_path, move):
    from harness.api.sessions import handle_session_relocate, post_sessions_switch

    sid = app.store.create("a", repo=str(app.root), branch="feature-x")["id"]
    app.store.clear_active()
    app.refuse = True
    if move:
        new = tmp_path / "new"
        new.mkdir()
        status, _ = handle_session_relocate({"session_id": sid, "workspace_root": str(new)}, app.svc)
    else:
        status, _ = post_sessions_switch({"id": sid}, app.svc)
    assert status == 409
    assert app.store.active is None
    assert app.store.rows()[0]["branch"] == "feature-x"


# -- compaction --------------------------------------------------------------


HEADINGS = ("## Historical Task Snapshot", "## Resolved",
            "## Pending / Open Questions", "## Key Facts / Decisions / Files")


@pytest.mark.parametrize("make", ["_make_fallback_summary", "_make_hybrid_residual"])
@pytest.mark.parametrize("budget", [2000, 800])
@pytest.mark.parametrize("story", [False, True])
def test_a_short_summary_keeps_its_headings_and_the_ask(session, make, budget, story):
    errors = "\n".join(f"Error: {n} " + "x" * 300 for n in range(8))
    middle = [{"role": "tool", "content": errors + "\nharness/a.py"}]
    if story:
        middle += [{"role": "user", "content": f"Decision: we must never use option{n} " + "y" * 200}
                   for n in range(12)]
    middle.append({"role": "user", "content": "please repair the login page"})
    text = getattr(session, make)(middle, char_budget=budget)
    assert len(text) <= budget
    assert [h for h in HEADINGS if h not in text] == []
    assert "- please repair the login page" in text


def test_an_error_in_the_summary_is_not_called_resolved(session):
    text = session._make_fallback_summary(
        [{"role": "tool", "content": "Error: boom in harness/a.py"}], char_budget=2000)
    resolved, pending = text.split("## Resolved")[1].split("## Pending / Open Questions")
    assert "boom" not in resolved
    assert "- Error: boom in harness/a.py" in pending.split("## Key Facts")[0]


# -- the check command -------------------------------------------------------


@pytest.mark.parametrize("command,passes", [
    ("echo a\nexit 1", False), ("cd nothing-here\necho a", False),
    ("echo a\necho b\n", True),
])
def test_each_line_of_a_check_must_pass(session, command, passes):
    session.config.verify_cmd = command
    passed, output = session._run_verification()
    assert passed is passes, output
    if command.endswith("b\n"):
        assert output.split() == ["a", "b"]


@pytest.mark.skipif(os.name == "nt", reason="sh syntax")
@pytest.mark.parametrize("command,passes", [
    ("false || false\necho b", False),
    ("for n in 1 2; do\n  test $n = 1\ndone\necho b", False),
    ("echo 'a\nb'\nfalse\necho b", False),
    ("echo a \\\n  b\necho b", True),
    ("[ -f .env ] && . ./.env\necho b", True),
    ("grep -rq FIXME . && exit 1\necho b", True),
    ("if [ -f x ]; then\n  false\nfi\necho b", True),
    ("cat <<END\na\nEND\nfalse", False),
    ("# only\n# comments", True),
])
def test_a_check_script_stops_as_in_a_ci_system(session, command, passes):
    session.config.verify_cmd = command
    passed, output = session._run_verification()
    assert passed is passes, output


# -- guards ------------------------------------------------------------------


def test_one_worker_does_not_end_the_wait_for_a_swarm():
    def blocked(dispatch):
        state = guards.TurnGuardState(explicit_swarm=True)
        guards.record_action_execution(state, dispatch, PilotAction(kind=dispatch, goal="a goal"))
        act = PilotAction(kind="run_command", command="git status")
        return guards.check_swarm_gate(state, "run_command", act).suppress

    assert blocked("run_implement") is True
    assert blocked("run_swarm") is False
    assert blocked("run_parallel") is False


def test_a_cut_character_does_not_make_a_text_binary(tmp_path):
    (tmp_path / "NOTES").write_bytes(b"a" * 8191 + "é\n".encode("utf-8"))
    assert guards.workspace_source_stats(str(tmp_path)) == (1, 1)
    # A short file that ends in half a character is still no text.
    (tmp_path / "NOTES").write_bytes(b"a\xc3")
    assert guards.workspace_source_stats(str(tmp_path)) == (0, 0)


def test_a_saved_result_can_be_read_after_much_exploration(monkeypatch):
    monkeypatch.setattr(guards, "delegate_gate_enabled", lambda: True)
    state = guards.TurnGuardState(exploration_count=1000)

    def refused(path):
        return guards.check_delegate_gate(state, "read_file", PilotAction(kind="read_file", path=path)).suppress

    assert [refused(p) for p in ("artifact://j/a", "job://j", "spill://s/c")] == [False] * 3
    assert refused("a.py") is True


# -- the turn ----------------------------------------------------------------


def test_praise_with_a_singular_word_is_no_correction(session):
    session._total_tool_calls = 1
    for praise in ("no bugs or mistake", "No error, bug or failure. Thanks", "no errors nor bug"):
        assert not session._is_correction(praise), praise
    for wrong in ("no errors, fix the title", "no bugs, change the color", "no bugs, error in line 3"):
        assert session._is_correction(wrong), wrong


def test_an_image_that_cannot_be_attached_gives_only_an_error(session, monkeypatch):
    from harness.send_loop_phases import dispatch_readonly_action

    def results(attach):
        monkeypatch.setattr("harness.vision.native_multimodal_user_content", attach)
        act = PilotAction(kind="view_image", path="a.png")
        events = dispatch_readonly_action(session, act, 0, "a1", {0: (True, "native_image", "a.png")}, False)
        return ["error" in e.data for e in events]

    def too_large(*_a):
        raise ValueError("too large")

    assert results(too_large) == [True]
    assert results(lambda *_a: [{"type": "text", "text": "pixels"}]) == [False]
    assert session._history[-1] == {"role": "user", "content": [{"type": "text", "text": "pixels"}]}


# -- the server --------------------------------------------------------------


@pytest.fixture
def srv():
    import harness.server

    return harness.server


def test_a_pilot_that_cannot_run_is_not_ready(srv, monkeypatch):
    from pmharness.drivers.unavailable import UnavailablePilotDriver

    gone = UnavailablePilotDriver("", "No model is picked")
    monkeypatch.setattr(srv._session, "driver", gone)
    monkeypatch.setattr(srv, "_pilot", SimpleNamespace(pilot=gone))
    assert srv._pilot_preflight() == "No model is picked"
    # A picked model replaces the live pilot, and _session keeps the old driver.
    monkeypatch.setattr(srv, "_pilot", SimpleNamespace(pilot=object()))
    assert srv._pilot_preflight() is None


@pytest.mark.parametrize("value,fixed", [("lots", False), ("", False), ("40000", True)])
def test_only_a_number_fixes_the_context_window(srv, monkeypatch, value, fixed):
    monkeypatch.setattr(srv, "_FILE_CONTEXT_WINDOW", False)
    monkeypatch.setenv("HARNESS_MAX_CONTEXT_TOKENS", value)
    assert srv._context_window_is_fixed() is fixed


def test_a_bad_window_size_does_not_keep_the_window_of_the_old_model(srv, monkeypatch):
    cfg = SimpleNamespace(driver="new", max_context_tokens=96000, max_context_tokens_pinned=False)
    monkeypatch.setattr(srv, "_cfg", cfg)
    monkeypatch.setattr(srv, "_FILE_CONTEXT_WINDOW", False)
    monkeypatch.setattr("harness.local_models.resolve_driver_context_window", lambda *_a, **_k: 400000)
    monkeypatch.setenv("HARNESS_MAX_CONTEXT_TOKENS", "lots")
    srv._apply_model_context_window()
    assert (cfg.max_context_tokens, cfg.max_context_tokens_pinned) == (400000, False)


def test_a_folder_beside_the_temp_folder_keeps_its_model(srv, tmp_path, monkeypatch):
    saved = tmp_path / "state" / "workspace_drivers.json"
    monkeypatch.setattr(srv, "_workspace_drivers_path", lambda: str(saved))
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path / "tmp"))
    work, inside = tmp_path / "tmp_work", tmp_path / "tmp" / "x"
    work.mkdir()
    inside.mkdir(parents=True)
    srv._save_workspace_driver(str(inside), "temp-model")
    assert not saved.exists()
    srv._save_workspace_driver(str(work), "a-model")
    assert json.loads(saved.read_text(encoding="utf-8"))[os.path.realpath(work)] == "a-model"


def test_a_body_with_a_negative_length_is_not_read(srv, monkeypatch):
    handler = object.__new__(srv.Handler)
    handler.headers = Message()
    handler.headers["Content-Length"] = "-1"
    handler.path = "/api/x"
    handler.rfile = io.BytesIO(b'{"a": 1}')
    sent, routed = [], []
    handler._send = lambda status, *_a: sent.append(status)
    monkeypatch.setattr(srv, "_post_json_routes", lambda: {"/api/x": lambda _h, body: routed.append(body)})
    handler._handle_post_json("/api/x")
    assert (sent, routed, handler.rfile.tell()) == ([400], [], 0)


# -- file tools --------------------------------------------------------------


@pytest.mark.parametrize("kind", ["write_file", "edit_file"])
def test_a_write_through_a_link_keeps_the_link(session, tmp_path, kind):
    repo = tmp_path / "repo"
    (repo / "docs").mkdir()
    real, name = repo / "docs" / "AGENTS.md", repo / "CLAUDE.md"
    real.write_text("old\n", encoding="utf-8")
    link(name, os.path.join("docs", "AGENTS.md"))
    act = {
        "write_file": PilotAction(kind=kind, path="CLAUDE.md", content="new\n"),
        "edit_file": PilotAction(kind=kind, path="CLAUDE.md", old_str="old", new_str="new"),    }[kind]
    ok, status, val = getattr(session, f"_do_{kind}")(act)
    assert (ok, status) == (True, "success"), val
    assert name.is_symlink()
    assert real.read_text(encoding="utf-8") == "new\n"


@pytest.mark.parametrize("path", ["a/b/", "a/b/."])
def test_a_folder_name_is_refused_before_the_write(session, tmp_path, path):
    act = PilotAction(kind="write_file", path=path, content="x")
    assert session._do_write_file(act, write=False)[:2] == (False, "is_directory")
    assert session._do_write_file(act)[:2] == (False, "is_directory")
    assert not (tmp_path / "repo" / "a").exists()


def test_a_wrong_name_of_a_binding_is_told(session, request):
    from harness.session_repl import bind_text

    bind_text(session, "log", "shown")
    request.addfinalizer(session._ipython_kernel.close)

    def show(path):
        return session._do_show_kernel(PilotAction(kind="show_kernel", path=path))

    ok, status, text = show("lgo")
    assert (ok, status) == (False, "not_found")
    assert "lgo" in text and "log" in text
    ok, _status, text = show("log,lgo")
    assert ok and "shown" in text and "no kernel binding named lgo" in text
    assert text.count("lgo") == 1
    ok, _status, text = show("log")
    assert ok and "shown" in text and "no kernel binding" not in text


def test_a_pdf_that_cannot_be_read_is_a_failure(session, tmp_path, monkeypatch):
    pytest.importorskip("pypdf")
    (tmp_path / "repo" / "bad.pdf").write_bytes(b"this is no pdf")
    (tmp_path / "repo" / "dir.pdf").mkdir()

    def read(**target):
        return session._do_read_pdf(PilotAction(kind="read_pdf", **target))

    for target in ({"path": "bad.pdf"}, {"path": "dir.pdf"}, {"url": "http://127.0.0.1/a.pdf"}):
        ok, status, text = read(**target)
        assert (ok, status) == (False, "error"), text
    monkeypatch.setattr("harness.web_tools.read_pdf", lambda *_a: "Error: a list of codes")
    assert read(path="bad.pdf") == (True, "success", "Error: a list of codes")
