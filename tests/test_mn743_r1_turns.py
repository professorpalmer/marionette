from __future__ import annotations

"""Faults of the turns group: sessions, compaction, guards, the server and the file tools."""

import os
from contextlib import nullcontext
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



# -- guards ------------------------------------------------------------------



def test_a_saved_result_can_be_read_after_much_exploration(monkeypatch):
    monkeypatch.setattr(guards, "delegate_gate_enabled", lambda: True)
    state = guards.TurnGuardState(exploration_count=1000)

    def refused(path):
        return guards.check_delegate_gate(state, "read_file", PilotAction(kind="read_file", path=path)).suppress

    assert [refused(p) for p in ("artifact://j/a", "job://j", "spill://s/c")] == [False] * 3
    assert refused("a.py") is True


# -- the turn ----------------------------------------------------------------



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
