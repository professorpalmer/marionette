from __future__ import annotations

import os
import subprocess
import threading


from harness import nested_sessions as ns
from harness.headless_turn import HeadlessHandler
from harness.sessions import SessionStore
from harness.todo import (
    TodoItem,
    TodoPhase,
    apply_todo_op,
    link_task_session,
    phases_from_raw,
    phases_to_dicts,
)


class FakeRunner:
    def __init__(self, sid: str) -> None:
        self.harness_session_id = sid
        self._history: list = []
        self._display_transcript: list = []
        self._busy = threading.Lock()
        self._stop_holds_idle = False
        self.links: list = []
        self.steers: list = []

    def link_todo_session(self, task, sid, name):
        self.links.append((task, sid, name))
        return {"phases": [{"name": "Plan", "tasks": [
            {"content": task or "step", "status": "in_progress", "session": sid, "session_name": name},
        ]}]}

    def enqueue_steer(self, text):
        self.steers.append(text)


class Harness:
    """A supervisor over a real SessionStore with fake runners and turns."""

    def __init__(self, tmp_path) -> None:
        self.store = SessionStore(os.path.join(str(tmp_path), "sessions.json"))
        self.runners: dict = {}
        self.status: dict = {}
        self.turns: list = []
        self.persisted: list = []
        self.trees: list = []
        self.tokens: dict = {}
        self.sup = ns.NestedSupervisor(ns.NestServices(
            sessions=self.store,
            get_runner=self.runners.get,
            runner_status=lambda sid: self.status.get(sid, "idle" if sid in self.runners else "missing"),
            run_turn=self._run_turn,
            persist=lambda sid, runner: self.persisted.append(sid),
            diag=lambda *a, **k: None,
            add_worktree=self._add_worktree,
            ensure_runner=self._ensure_runner,
        ))

    def _run_turn(self, sid, message, *, resume=False, driver="", token=0):
        self.turns.append({"sid": sid, "message": message, "resume": resume, "driver": driver})
        self.tokens[sid] = token
        self.status[sid] = "running"

    def _add_worktree(self, repo, branch):
        path = os.path.join(repo, ".trees", branch.replace("/", "_"))
        self.trees.append((repo, branch))
        return {"path": path, "branch": branch}

    def _ensure_runner(self, sid):
        return self.runners.setdefault(sid, FakeRunner(sid))

    def restart(self) -> None:
        """The app starts again: a new supervisor over the same rows."""
        self.status.clear()
        self.sup = ns.NestedSupervisor(self.sup.svc)

    def parent(self, root="/work/proj") -> FakeRunner:
        row = self.store.create("Robotrek", repo=root, workspace_root=root)
        runner = FakeRunner(row["id"])
        self.runners[row["id"]] = runner
        return runner

    def end_turn(self, sid, *, reply="", outcome=""):
        runner = self.runners.setdefault(sid, FakeRunner(sid))
        if reply:
            runner._history.append({"role": "user", "content": "go"})
            runner._history.append({"role": "assistant", "content": reply})
        self.status[sid] = "idle"
        self.sup.on_turn_end(sid, runner, outcome=outcome)


# -- pure helpers ----------------------------------------------------------


def test_names_are_slugs_and_unique():
    assert ns.normalize_name("Vehicle Return!") == "vehicle-return"
    assert ns.valid_name("vehicle-return")
    assert not ns.valid_name("x")
    assert not ns.valid_name("-bad")
    assert ns.unique_name("a1", ["a1", "a1-2"]) == "a1-3"
    assert ns.branch_name("full-bag", "abcdef123456") == "nest/full-bag-abcdef"


def test_report_is_the_last_reply_cut_to_the_limit():
    history = [
        {"role": "assistant", "content": "old"},
        {"role": "user", "content": "q"},
        {"role": "assistant", "content": [{"type": "text", "text": "x" * 500}]},
        {"role": "assistant", "content": ""},
    ]
    report = ns.report_from_history(history)
    assert len(report) == ns.REPORT_CHARS
    assert report.endswith("...")
    assert ns.report_from_history([]) == ""


def test_a_turn_with_no_reply_has_no_report():
    """Live 2026-11-14: a child stopped before it replied reported its previous turn."""
    history = [
        {"role": "user", "content": "task one"},
        {"role": "assistant", "content": "All three steps ran."},
        {"role": "user", "content": "Run sleep 60."},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "1"}]},
        {"role": "tool", "content": "interrupted"},
    ]
    assert ns.report_from_history(history) == ""
    # A tool result in user role (Anthropic shape) is not a new user message.
    history.append({"role": "user", "content": [{"type": "tool_result", "content": "ok"}]})
    history.insert(3, {"role": "assistant", "content": "Starting the sleep."})
    assert ns.report_from_history(history) == "Starting the sleep."



# -- data model ------------------------------------------------------------



def test_start_refuses_bad_input_and_grandchildren(tmp_path):
    h = Harness(tmp_path)
    parent = h.parent()
    assert not h.sup.start(parent, name="x", brief="b")["ok"]
    assert not h.sup.start(parent, name="good-name", brief="  ")["ok"]
    child_id = h.sup.start(parent, name="kid", brief="b")["session_id"]
    again = h.sup.start(parent, name="kid", brief="b")
    assert again["name"] == "kid-2"
    grandchild = h.sup.start(FakeRunner(child_id), name="deep", brief="b")
    assert not grandchild["ok"] and "cannot start" in grandchild["error"]


def test_no_worktree_means_no_child(tmp_path):
    """Each child writes only in its own worktree, so two children never
    write the same files. A child never falls back to the project folder."""
    h = Harness(tmp_path)

    def broken(repo, branch):
        raise RuntimeError("not a git repository")

    h.sup.svc.add_worktree = broken
    parent = h.parent()
    res = h.sup.start(parent, name="no-git", brief="b")
    assert not res["ok"] and "not a git repository" in res["error"]
    assert h.store.children_of(parent.harness_session_id) == []
    assert h.turns == []


def _git_project(path, name="proj"):
    root = path / name
    root.mkdir(parents=True)
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    for args in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "first"]):
        subprocess.run(["git", "-C", str(root), *args], check=True, env=env)
    return root


def _same(a, b) -> bool:
    return os.path.realpath(str(a)) == os.path.realpath(str(b))


def test_a_child_starts_in_a_project_that_the_pilot_names(tmp_path):
    """A parent in Home (no git repository) starts a child in a project the
    user opened before: by folder name, by path, and by a path inside it."""
    from harness.worktrees import add_worktree
    h = Harness(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    proj = _git_project(tmp_path / "code", "Marionette")
    (proj / "webapp").mkdir()
    h.sup.svc.add_worktree = add_worktree
    h.sup.svc.recent_projects = lambda: [str(home), str(proj)]
    parent = h.parent(str(home))
    for name, project in (("one", "marionette"), ("two", str(proj)), ("three", str(proj / "webapp"))):
        res = h.sup.start(parent, name=name, brief="b", project=project)
        assert res["ok"], res
        assert _same(res["project"], proj)
        assert os.path.exists(os.path.join(res["worktree"], ".git"))
        row = next(r for r in h.store.rows() if r["id"] == res["session_id"])
        # The rail keeps the child under its parent.
        assert row["workspace_root"] == str(home)
        assert row["repo"] == res["worktree"]
        assert _same(ns.child_root(row), proj)
        assert "of the project" in h.turns[-1]["message"]
    assert len({t["worktree"] for t in h.sup.children(parent.harness_session_id)}) == 3


def test_a_project_the_user_never_opened_is_refused(tmp_path):
    h = Harness(tmp_path)
    home = tmp_path / "home"
    (home / "notes").mkdir(parents=True)
    known = _git_project(tmp_path / "code", "known")
    other = _git_project(tmp_path / "code", "other")
    h.sup.svc.recent_projects = lambda: [str(known)]
    parent = h.parent(str(home))
    for project, part in (
        (str(other), "has not opened"),
        ("other", "No project 'other'"),
        (str(tmp_path / "gone"), "does not exist"),
        ("notes", "not a git repository"),
        (str(known / ".git"), "not a git repository"),
    ):
        res = h.sup.start(parent, name="kid", brief="b", project=project)
        assert not res["ok"] and part in res["error"], res
    assert h.trees == [] and h.turns == []
    assert h.store.children_of(parent.harness_session_id) == []



def test_create_child_refuses_an_encrypted_parent(tmp_path, monkeypatch):
    h = Harness(tmp_path)
    parent = h.parent()
    monkeypatch.setattr("harness.sessions.seal.is_sealed", lambda sid: sid == parent.harness_session_id)
    res = h.sup.start(parent, name="kid", brief="b")
    assert not res["ok"] and "encrypted" in res["error"]



# -- report-back -----------------------------------------------------------


def test_child_report_lands_in_parent_and_wakes_it(tmp_path):
    h = Harness(tmp_path)
    parent = h.parent()
    pid = parent.harness_session_id
    child_id = h.sup.start(parent, name="full-bag", brief="b")["session_id"]
    h.end_turn(child_id, reply="Gifts drop when the bag is full. Commit abc123.")
    nest = h.store.nest_of(child_id)
    assert nest["status"] == "done"
    assert nest["report"].startswith("Gifts drop")
    assert parent._history[-1]["role"] == "user"
    assert "<nested-session-event>" in parent._history[-1]["content"]
    row = parent._display_transcript[-1]
    assert row["type"] == "session_note" and row["name"] == "full-bag" and row["status"] == "done"
    assert row["ts"] > 10**12  # milliseconds, as for every display row
    assert h.persisted == [pid]
    wake = h.turns[-1]
    assert wake == {"sid": pid, "message": "", "resume": True, "driver": "wake"}
    assert h.store.nest_parent_state(pid)["auto_wakes"] == 1
    assert h.store.peek_nest_notes(pid) == []



def test_failed_turn_and_refused_start_report_failed(tmp_path):
    h = Harness(tmp_path)
    parent = h.parent()
    pid = parent.harness_session_id
    child_id = h.sup.start(parent, name="kid", brief="b")["session_id"]
    h.status[child_id] = "missing"
    h.sup.refused(child_id, "No free session slot")
    assert h.store.nest_of(child_id) == {**h.store.nest_of(child_id), "status": "failed",
                                         "report": "No free session slot"}
    assert h.turns[-1]["sid"] == pid
    other = h.sup.start(parent, name="other", brief="b")["session_id"]
    h.end_turn(other, reply="tried", outcome="failed")
    assert h.store.nest_of(other)["status"] == "failed"


def test_auto_wakes_stop_at_the_cap_and_reset_on_a_user_turn(tmp_path):
    h = Harness(tmp_path)
    parent = h.parent()
    pid = parent.harness_session_id
    h.store.nest_parent_state(pid, auto_wakes=ns.MAX_AUTO_WAKES)
    child_id = h.sup.start(parent, name="kid", brief="b")["session_id"]
    h.end_turn(child_id, reply="r")
    assert not [t for t in h.turns if t["sid"] == pid]
    h.end_turn(pid)  # a turn the user drove
    assert h.store.nest_parent_state(pid)["auto_wakes"] == 0


def test_message_steers_a_busy_child_and_starts_a_turn_on_an_idle_one(tmp_path):
    h = Harness(tmp_path)
    parent = h.parent()
    child_id = h.sup.start(parent, name="kid", brief="b")["session_id"]
    runner = h.runners.setdefault(child_id, FakeRunner(child_id))
    res = h.sup.message(parent, "kid", "also check the shop")
    assert res["delivered"] == "steer" and runner.steers == ["also check the shop"]
    h.end_turn(child_id, reply="first part done")
    res = h.sup.message(parent, child_id, "next step")
    assert res["delivered"] == "turn" and h.turns[-1]["message"] == "next step"
    assert not h.sup.message(parent, "nobody", "x")["ok"]



# -- plan-step links ---------------------------------------------------------


def test_todo_link_round_trips_and_survives_init():
    phases = [TodoPhase("Plan", [TodoItem("Map story warps", "in_progress"), TodoItem("Test bag")])]
    assert link_task_session(phases, "", "c1", "vehicle-return").content == "Map story warps"
    assert link_task_session(phases, "test bag", "c2", "full-bag").content == "Test bag"
    assert link_task_session(phases, "nothing like it", "c3", "x") is None
    raw = phases_to_dicts(phases)
    assert raw[0]["tasks"][0]["session"] == "c1"
    again = phases_from_raw(raw)
    assert again[0]["tasks"][1].session_name == "full-bag" if isinstance(again[0], dict) else again[0].tasks[1].session_name == "full-bag"
    nxt, errors, _op = apply_todo_op(again, {"op": "init", "list": [
        {"phase": "Plan", "items": ["Map story warps", "New step"]},
    ]})
    assert not errors
    assert nxt[0].tasks[0].session == "c1"
    assert nxt[0].tasks[1].session is None


# -- headless driver ---------------------------------------------------------


def test_headless_handler_reads_the_turn_outcome():
    ok = HeadlessHandler()
    ok.wfile.write(b'data: {"kind": "assistant_done", "data": {}}\n\ndata: {"kind": "do')
    ok.wfile.write(b'ne"}\n\n')
    assert ok.outcome == "done"
    bad = HeadlessHandler()
    bad.wfile.write(b'data: {"kind": "error", "data": {"error": "provider 500"}}\n\n')
    assert bad.outcome == "failed" and bad.wfile.error == "provider 500"
    refused = HeadlessHandler()
    refused._send(409, '{"code": "lease_exhausted"}')
    assert refused.outcome == "failed"


# -- robustness --------------------------------------------------------------


def test_a_child_whose_turn_died_never_shows_working(tmp_path):
    h = Harness(tmp_path)
    parent = h.parent()
    pid = parent.harness_session_id
    child_id = h.sup.start(parent, name="kid", brief="b")["session_id"]
    # Started, runner not built yet: Working.
    h.status[child_id] = "missing"
    assert h.sup.children(pid)[0]["status"] == "working"
    # The turn thread ends with no finalize_turn (it died). The stored row
    # still says working, but the turn is gone.
    h.sup.turn_exited(child_id, h.tokens[child_id], "failed")
    assert h.sup.children(pid)[0]["status"] == "failed"
    assert parent._display_transcript[-1]["status"] == "failed"
    # A row left "working" by a crash shows stopped in the list.
    h.store.update_nest(child_id, status="working")
    rows = [{"id": child_id, "nest": h.store.nest_of(child_id)}]
    ns.set_supervisor(h.sup)
    try:
        assert ns.with_live_status(rows)[0]["nest"]["status"] == "stopped"
    finally:
        ns.set_supervisor(None)
    assert h.store.nest_of(child_id)["status"] == "working"  # the list copy changed, not the store



def test_a_report_arrives_once_when_the_save_fails(tmp_path):
    h = Harness(tmp_path)
    parent = h.parent()
    pid = parent.harness_session_id
    child_id = h.sup.start(parent, name="kid", brief="b")["session_id"]
    calls = {"n": 0}

    def flaky(sid, runner):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("disk full")
        h.persisted.append(sid)

    h.sup.svc.persist = flaky
    h.end_turn(child_id, reply="the report")
    # The save failed: the note stays in the inbox, the row is in memory once.
    assert len(h.store.peek_nest_notes(pid)) == 1
    assert sum(1 for r in parent._display_transcript if r["type"] == "session_note") == 1
    h.sup.deliver(pid)
    # The second delivery saves the rows that only memory held, then drops the note.
    assert h.persisted == [pid]
    assert h.store.peek_nest_notes(pid) == []
    assert sum(1 for r in parent._display_transcript if r["type"] == "session_note") == 1
    assert parent._history[-1]["content"].count("<nested-session-event>") == 1



def test_a_busy_parent_gets_the_report_when_it_frees(tmp_path, monkeypatch):
    monkeypatch.setattr(ns, "RETRY_SECONDS", 0.02)
    h = Harness(tmp_path)
    parent = h.parent()
    pid = parent.harness_session_id
    child_id = h.sup.start(parent, name="kid", brief="b")["session_id"]
    parent._busy.acquire()  # the parent's turn is closing and still holds its lock
    h.end_turn(child_id, reply="report")
    assert not parent._display_transcript
    parent._busy.release()
    for _ in range(1000):  # up to 10 s on a loaded machine; ends at the first row
        # The row lands first. The inbox drop follows on the same thread.
        if parent._display_transcript and not h.store.peek_nest_notes(pid):
            break
        threading.Event().wait(0.01)
    assert sum(1 for r in parent._display_transcript if r["type"] == "session_note") == 1
    assert h.store.peek_nest_notes(pid) == []


def test_a_child_worktree_starts_from_the_project_codegraph_index(tmp_path):
    project = tmp_path / "proj"
    (project / ".codegraph").mkdir(parents=True)
    (project / ".codegraph" / "codegraph.db").write_bytes(b"index")
    (project / ".codegraph" / "codegraph.lock").write_text("123")
    tree = tmp_path / "tree"
    tree.mkdir()
    assert ns.seed_codegraph(str(project), str(tree))
    assert (tree / ".codegraph" / "codegraph.db").read_bytes() == b"index"
    assert not (tree / ".codegraph" / "codegraph.lock").exists()
    # The first staleness check sees the copy as old and runs one incremental pass.
    assert os.path.getmtime(tree / ".codegraph") == 0
    assert not ns.seed_codegraph(str(tmp_path / "no-index"), str(tree))



# -- reports reach a parent whose turn runs --------------------------------



def test_the_send_loop_gives_the_report_to_the_next_model_call(tmp_path, monkeypatch):
    import json
    from unittest.mock import MagicMock

    from harness.config import HarnessConfig
    from harness.conversation import ConversationalSession

    import harness.server  # noqa: F401  send() imports it, and the import installs the app supervisor

    h = Harness(tmp_path)
    monkeypatch.setattr(ns, "_supervisor", h.sup)
    session = ConversationalSession(HarnessConfig(driver="stub-oracle-v2", state_dir=str(tmp_path / "state")))
    row = h.store.create("Parent", repo=str(tmp_path), workspace_root=str(tmp_path))
    session.harness_session_id = row["id"]
    h.runners[row["id"]] = session
    h.status[row["id"]] = "running"
    seen = []

    def fake_chat(*_a, **_k):
        seen.append(json.dumps(session._history))
        resp = MagicMock()
        resp.meta = {"finish_reason": "stop"}
        resp.error = None
        if len(seen) == 1:
            # A child ends its turn while the parent's first step runs.
            h.store.push_nest_note(row["id"], {
                "id": "n1", "child_id": "c1", "name": "kid", "status": "done",
                "report": "Bag fix done.", "driver": "parent", "at": 1.0, "wake": True,
            })
            resp.text = json.dumps({"say": "Looking.", "actions": [{"kind": "list_dir", "path": "."}]})
        else:
            resp.text = json.dumps({"say": "The child finished the bag fix.", "actions": []})
        return resp

    pilot = MagicMock()
    pilot.chat.side_effect = fake_chat
    pilot.chat_stream = None
    session.pilot = pilot
    monkeypatch.setattr("harness.send_loop_actions.dispatch_readonly_action", lambda *a, **k: iter(()))
    monkeypatch.setattr("harness.send_loop_actions.run_parallel_prefetch", lambda *a, **k: {})

    events = list(session.send("start work"))

    assert len(seen) >= 2
    assert "Bag fix done." not in seen[0]
    assert "Bag fix done." in seen[1]
    notes = [e for e in events if e.kind == "session_note"]
    assert len(notes) == 1 and notes[0].data["name"] == "kid"
    assert [r for r in session._display_transcript if r.get("type") == "session_note"][0]["note_id"] == "n1"


def test_boot_resume_is_counted_and_gives_up_after_the_limit(tmp_path):
    h = Harness(tmp_path)
    parent = h.parent()
    child_id = h.sup.start(parent, name="kid", brief="b")["session_id"]
    for attempt in range(1, ns.BOOT_RESUME_LIMIT + 1):
        h.turns.clear()
        h.restart()
        assert h.sup.reconcile_on_boot() == [child_id]
        assert h.store.nest_of(child_id)["boot_resumes"] == attempt
    h.turns.clear()
    h.restart()
    assert h.sup.reconcile_on_boot() == []
    assert h.turns == []
    nest = h.store.nest_of(child_id)
    assert nest["status"] == "failed" and "restarted" in nest["report"]
    notes = [n for r in h.store.rows() if r.get("id") == parent.harness_session_id
             for n in r.get("nest_inbox") or []]
    assert notes and notes[-1]["status"] == "failed" and notes[-1]["wake"] is False



def test_two_branches_with_one_safe_name_get_two_worktrees(tmp_path):
    from harness.worktrees import add_worktree
    proj = _git_project(tmp_path / "code")
    first = add_worktree(str(proj), "feat/a")["path"]
    second = add_worktree(str(proj), "feat_a")["path"]
    assert first != second and os.path.isdir(first) and os.path.isdir(second)
