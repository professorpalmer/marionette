"""Faults that a second implementation of the backend found (2026-12-23)."""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time

import pytest

from harness import command_live, compaction_vault, history_compaction_journal
from harness.api import sessions as sessions_api
from harness.api.session_control import _successful_compaction
from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.pilot import PilotAction


@pytest.fixture
def session(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_DELEGATE_GATE", "0")
    repo = tmp_path / "repo"
    repo.mkdir()
    state = tmp_path / "state"
    state.mkdir()
    return ConversationalSession(
        HarnessConfig(repo=os.path.realpath(repo), swarm_adapter="demo", state_dir=str(state)))


def _steps(*steps):
    """A pilot that gives each step in turn, then ends the turn."""
    class Pilot:
        n = 0

        def complete(self, prompt, system=None):
            from pmharness.drivers.openai_compat import DriverResponse
            actions = steps[self.n] if self.n < len(steps) else []
            Pilot.n += 1
            self.n = Pilot.n
            return DriverResponse(
                text=json.dumps({"say": "step", "actions": actions}), tokens_out=1, latency_ms=1.0)

    return Pilot()


def _history(session):
    return "\n".join(str(m.get("content") or "") for m in session._history[1:])


def test_a_read_after_an_edit_in_one_step_gives_the_new_text(session):
    path = os.path.join(session.config.repo, "a.txt")
    with open(path, "w", encoding="utf-8") as f:
        f.write("old words\n")
    read = {"kind": "read_file", "path": "a.txt"}
    session.pilot = _steps(
        [read],
        [{"kind": "edit_file", "path": "a.txt", "old_str": "old words", "new_str": "new words"}, read,
         {"kind": "list_dir", "path": "."}],
    )
    list(session.send("change it"))
    after = _history(session).split("successfully edited", 1)[1]
    assert "new words" in after
    assert "old words" not in after and "cached repeat" not in after


def test_reads_after_a_plan_call_still_run_early(session, monkeypatch):
    from harness import send_loop_actions

    seen = []
    real = send_loop_actions.run_parallel_prefetch
    monkeypatch.setattr(send_loop_actions, "run_parallel_prefetch",
                        lambda s, targets: seen.append(len(targets)) or real(s, targets))
    for name in ("a.txt", "b.txt"):
        with open(os.path.join(session.config.repo, name), "w", encoding="utf-8") as f:
            f.write(name)
    session.pilot = _steps([
        {"kind": "todo", "arguments": {"op": "init", "items": ["one"]}},
        {"kind": "read_file", "path": "a.txt"}, {"kind": "read_file", "path": "b.txt"},
    ])
    list(session.send("go"))
    assert seen == [2]


def test_an_edit_that_is_there_already_does_not_say_that_it_edited(session):
    path = os.path.join(session.config.repo, "a.txt")
    with open(path, "w", encoding="utf-8") as f:
        f.write("a long line that is the new text of the file\n")
    session.pilot = _steps([{
        "kind": "edit_file", "path": "a.txt", "old_str": "a long line that is the old text of the file",
        "new_str": "a long line that is the new text of the file"}])
    events = list(session.send("go"))
    text = _history(session)
    assert "already contains the target text" in text
    assert "successfully edited" not in text
    assert not [e for e in events if e.kind == "checkpoint"]


def test_a_queued_message_has_a_row_after_a_reload(session):
    session.pilot = _steps()
    session.enqueue_prompt("the second message")
    events = list(session.send("the first message"))
    assert [e.data["text"] for e in events if e.kind == "queued_prompt"] == ["the second message"]
    shown = [r["text"] for r in session.export_display_transcript()
             if r.get("type") == "message" and r.get("role") == "user"]
    assert shown == ["the first message", "the second message"]


@pytest.mark.parametrize("engine", ["rg", "python"])
def test_the_letter_case_hint_counts_only_files_of_the_glob(session, monkeypatch, engine):
    import shutil

    if engine == "python":
        monkeypatch.setattr(shutil, "which", lambda *a, **k: None)
    elif not shutil.which("rg"):
        pytest.skip("no ripgrep")
    repo = session.config.repo
    for name, text in (("a.md", "NEEDLE\n"), ("b.py", "nothing\n"), ("c.py", "Needle\n")):
        with open(os.path.join(repo, name), "w", encoding="utf-8") as f:
            f.write(text)

    def search(**args):
        ok, _status, text = session._do_search_files(
            PilotAction(kind="search_files", query="needle", arguments=args))
        assert ok
        return text

    assert "but 2 case-insensitive" in search()
    assert "but 1 case-insensitive" in search(glob="*.py")
    assert search(glob="b.*") == ""
    assert search(path="a.md", glob="*.py") == ""


def test_a_line_range_that_is_not_in_the_file_says_so(session):
    with open(os.path.join(session.config.repo, "a.txt"), "w", encoding="utf-8") as f:
        f.write("1\n2\n3\n")

    def read(**args):
        return session._do_read_file(PilotAction(kind="read_file", path="a.txt", **args))[2]

    assert read(start_line=9, limit=2).startswith("[lines none: start_line 9 is past the end of the file (3 lines)]\n")
    assert read(start_line=1, limit=-1).startswith("[lines 1-3 of 3]\n")
    assert read(start_line=2, limit=1).startswith("[lines 2-2 of 3; next start_line=3]\n")


def test_write_file_on_a_folder_names_the_folder(session):
    os.makedirs(os.path.join(session.config.repo, "docs"))
    ok, status, message = session._do_write_file(
        PilotAction(kind="write_file", path="docs", content="x"), write=False)
    assert (ok, status) == (False, "is_directory")
    assert message == "write_file: path is a directory: docs"


def test_an_error_text_that_ends_with_a_dot_gets_no_second_dot():
    from harness.pilot import parse_tool_calls

    actions = parse_tool_calls([{"id": "c1", "type": "function", "function": {
        "name": "run_command",
        "arguments": json.dumps({"command": "ls", "background": True, "timeout_s": 5})}}])
    assert "timeout_s. Re-issue" in actions[0].content


def test_compact_now_counts_a_commit_as_done_on_any_clock():
    grown = {"kind": "compaction", "data": {"before_tokens": 100, "after_tokens": 140}}
    aborted = {"kind": "compaction", "data": {"before_tokens": 100, "after_tokens": 90, "aborted": True}}
    assert _successful_compaction([grown])
    assert not _successful_compaction([aborted])
    assert not _successful_compaction([])


def test_a_compaction_that_would_grow_the_history_does_not_happen(session):
    session.harness_session_id = "s1"
    request = "please keep each word of this request " * 100
    session._history[1:] = [
        m for i in range(8) for m in (
            {"role": "user", "content": f"{i} {request}", "_user_request": True},
            {"role": "assistant", "content": "ok"})
    ]
    before = json.dumps(session._history)
    shrinks = session._shrinks_history(session._history[:3])
    assert shrinks and not session._shrinks_history(list(session._history))
    events = list(session._maybe_compact_history(force=True))
    changed = json.dumps(session._history) != before
    assert changed == _successful_compaction(events)
    estimate = session._estimate_context_tokens_for_list
    assert not changed or estimate(session._history) < estimate(json.loads(before))


def _compacted(state, sid, text):
    compaction_vault.index_elided_messages(state, sid, [
        {"role": "user", "content": f"{text} is what the user said about the billing module"},
        {"role": "assistant", "content": f"{text} is the decision for the billing module"}])
    history_compaction_journal.record_history_compaction(state, sid, 2, 200, 20, f"{text} summary")


def _bytes(state):
    out = b""
    for name in ("compaction_vault.sqlite", "history_compaction.sqlite"):
        with open(os.path.join(state, name), "rb") as f:
            out += f.read()
    return out


def test_a_deleted_session_leaves_no_compacted_text(tmp_path):
    state = str(tmp_path)
    _compacted(state, "gone", "zebrafish")
    _compacted(state, "stays", "armadillo")
    sessions_api.remove_session_transcript("gone", state_dir=state)
    assert compaction_vault.vault_session_ids(state) == ["stays"]
    db = sqlite3.connect(os.path.join(state, "history_compaction.sqlite"))
    rows = dict(db.execute("SELECT session_id, summary_preview FROM compactions"))
    db.close()
    assert rows["gone"] == "" and "armadillo" in rows["stays"]
    left = _bytes(state)
    assert b"zebrafish is" not in left and b"armadillo is" in left


def test_startup_removes_the_compacted_text_of_sessions_deleted_before(tmp_path):
    state = str(tmp_path)
    for sid in ("gone", "known", "filed", "default"):
        _compacted(state, sid, "zebrafish")
    os.makedirs(tmp_path / "transcripts")
    (tmp_path / "transcripts" / "filed.json").write_text("{}", encoding="utf-8")
    assert sessions_api.sweep_orphan_compacted_text(state, ["known"]) == 1
    assert sorted(compaction_vault.vault_session_ids(state)) == ["default", "filed", "known"]


def test_the_background_commands_of_a_deleted_session_stop():
    def live(job, sid, mode):
        return command_live.register(command_live.LiveCommand(
            job_id=job, session_id=sid, action_id=job, command_preview="sleep 9", cwd="", mode=mode,
            cancel_event=threading.Event(), timeout=None))

    try:
        gone = live("j1", "gone", command_live.BACKGROUND)
        other = live("j2", "stays", command_live.BACKGROUND)
        assert command_live.stop_session_commands("gone") == 1
        assert gone.cancel_event().is_set() and not other.cancel_event().is_set()
        assert command_live.stop_session_commands("") == 0
    finally:
        command_live.clear_for_tests()


def test_no_word_of_a_deleted_session_stays_in_the_index(tmp_path):
    state = str(tmp_path)
    _compacted(state, "stays", "armadillo")
    _compacted(state, "gone", "zebraquux")
    assert b"zebraquux" in _bytes(state)
    sessions_api.remove_session_transcript("gone", state_dir=state)
    assert b"zebraquux" not in _bytes(state)
    assert compaction_vault.retrieve_vault_result(state, "stays", "armadillo billing")


def test_startup_also_finds_a_deleted_session_that_only_the_journal_has(tmp_path):
    state = str(tmp_path)
    history_compaction_journal.record_history_compaction(state, "gone", 2, 200, 20, "zebrafish summary")
    assert sessions_api.sweep_orphan_compacted_text(state, []) == 1
    assert history_compaction_journal.sessions_with_text(state) == []
    assert sessions_api.sweep_orphan_compacted_text(state, []) == 0


def test_the_size_of_a_message_with_parts_counts_its_text(session):
    size = session._estimate_context_tokens_for_list
    parts = [{"type": "text", "text": "x" * 4000}, {"type": "image_url", "image_url": {"url": "data:"}}]
    assert size([{"role": "user", "content": parts}]) == 1010
    assert size([{"role": "user", "content": "x" * 4000}]) == 1010
    session._history[1:] = [{"role": "user", "content": parts}]
    assert session._shrinks_history(session._history[:1] + [{"role": "user", "content": "y" * 4400}])
    assert not session._shrinks_history(list(session._history))


def test_the_fallback_summary_keeps_its_caps_across_messages(session):
    rows = [{"role": "tool", "content": f"src/file_{i}.py\nerror: fault {i}"} for i in range(30)]
    facts = session._extract_task_facts(rows)
    assert (len(facts["paths"]), len(facts["errors"])) == (12, 8)


def test_a_slice_of_a_stored_text_counts_newlines_only():
    from harness.internal_uri import InternalResource, _apply_line_slice

    text = InternalResource(url="spill://s/1", content="a\x0cb\nc\nd", content_type="text/plain")
    assert _apply_line_slice(text, 2, 1).content == "[lines 2-2 of 3]\nc\n"
    assert _apply_line_slice(text, 9, 1).content == "[lines none: start_line 9 is past the end (3 lines)]\n"


def test_a_queued_message_starts_with_no_verify_state_of_the_turn_before(session):
    seen = []

    class Pilot:
        def complete(self, prompt, system=None):
            from pmharness.drivers.openai_compat import DriverResponse
            seen.append((session._turn_ran_command, session._verify_remind_count, session._turn_user_message))
            session._turn_ran_command, session._verify_remind_count = True, 1
            return DriverResponse(text=json.dumps({"say": "ok", "actions": []}), tokens_out=1, latency_ms=1.0)

    session.pilot = Pilot()
    session.enqueue_prompt("second")
    list(session.send("first"))
    assert seen == [(False, 0, "first"), (False, 0, "second")]


def test_the_hidden_file_hint_never_counts_git_files(session):
    import shutil

    from harness.search_hints import PROBE_HIDDEN

    rg = shutil.which("rg")
    if not rg:
        pytest.skip("no ripgrep")
    os.makedirs(os.path.join(session.config.repo, ".git"))
    for name in (".git/x", ".env.example"):
        with open(os.path.join(session.config.repo, name), "w", encoding="utf-8") as f:
            f.write("needle\n")
    assert session._ripgrep_probe_count(rg, "needle", ["."], PROBE_HIDDEN, "*") <= 1
    os.remove(os.path.join(session.config.repo, ".env.example"))
    assert session._ripgrep_probe_count(rg, "needle", ["."], PROBE_HIDDEN, "*") == 0


def test_a_search_for_files_leaves_a_named_binary_file_out(session):
    repo = session.config.repo
    with open(os.path.join(repo, "b.bin"), "wb") as f:
        f.write(b"needle\0\0needle\n")
    with open(os.path.join(repo, "a.txt"), "w", encoding="utf-8") as f:
        f.write("needle\n")

    def search(**args):
        return session._do_search_files(PilotAction(kind="search_files", query="needle", arguments=args))[2]

    assert "b.bin" not in search(path="b.bin", files_only=True)
    assert "a.txt" in search(path="a.txt", files_only=True)
    assert "a.txt" in search(max_results=0) and "truncated" not in search(max_results=-3)


def test_the_anchor_of_a_large_file_covers_the_lines_that_it_shows(session, monkeypatch):
    from harness.hash_edit import compute_range_hash

    monkeypatch.setenv("HARNESS_HASH_EDIT", "1")
    lines = [f"line {i}" for i in range(1, 2501)]
    with open(os.path.join(session.config.repo, "big.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    text = session._do_read_file(PilotAction(kind="read_file", path="big.txt"))[2]
    head, notes = text.split("\n", 1)[0], text.rsplit("\n", 3)[-3:]
    assert "range" in head and "lines=1-2000" in head
    assert compute_range_hash(lines, 1, 2000) in head
    assert "continue with start_line=2001" in "\n".join(notes)


def test_odd_tool_calls_do_not_stop_the_others():
    from harness.pilot import parse_tool_calls

    good = {"id": "c3", "type": "function", "function": {"name": "list_dir", "arguments": "{}"}}
    actions = parse_tool_calls([
        {"id": "c1", "function": "list_dir"},
        {"id": "c2", "function": {"name": "read_file", "arguments": "[1]"}}, good])
    assert [a.kind for a in actions][-1] == "list_dir"
    assert all(isinstance(a.arguments, dict) for a in actions)


@pytest.mark.parametrize("anchors", ["0", "1"])
def test_a_read_that_is_cut_names_the_lines_that_it_gives(session, monkeypatch, anchors):
    from harness.hash_edit import compute_range_hash

    monkeypatch.setenv("HARNESS_HASH_EDIT", anchors)
    lines = [f"{i} " + "x" * 90 for i in range(1, 5001)]
    with open(os.path.join(session.config.repo, "wide.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")

    def read(**args):
        return session._do_read_file(PilotAction(kind="read_file", path="wide.txt", **args))[2]

    text = read(start_line=3, limit=4000)
    last = int(text.split("]", 1)[0].split("-")[1].split(" ")[0])
    assert text.startswith(f"[lines 3-{last} of 5000; next start_line={last + 1}]\n") and 2000 < last < 3000
    assert lines[last - 1] + "\n" in text and lines[last] not in text
    assert "file truncated to 200KB" in text
    assert anchors == "0" or compute_range_hash(lines, 3, last) in text
    # Without a range the first 2000 lines are shorter than the limit.
    assert "continue with start_line=2001" in read()


def test_one_line_longer_than_the_read_limit_is_cut_and_has_no_anchor(session, monkeypatch):
    monkeypatch.setenv("HARNESS_HASH_EDIT", "1")
    with open(os.path.join(session.config.repo, "min.js"), "w", encoding="utf-8") as f:
        f.write("a" * 300_000 + "\nlast\n")
    text = session._do_read_file(PilotAction(kind="read_file", path="min.js"))[2]
    assert "file truncated to 200KB" in text and "continue with start_line=2" in text
    assert "@anchor" not in text


def test_a_search_limit_that_is_no_number_is_the_default():
    from harness.tool_dispatch import _result_limit

    assert [_result_limit(v) for v in (float("inf"), float("nan"), "x", None, 0, 7)] == [50, 50, 50, 50, 50, 7]


def test_a_named_binary_file_gives_no_hint(session):
    with open(os.path.join(session.config.repo, "b.bin"), "wb") as f:
        f.write(b"NEEDLE\0\0\n")
    ok, _status, text = session._do_search_files(
        PilotAction(kind="search_files", query="needle", arguments={"path": "b.bin"}))
    assert ok and not text


def test_an_escaped_backslash_before_r_is_not_a_carriage_return(session):
    from harness.tool_dispatch import _CR_IN_QUERY

    assert not _CR_IN_QUERY.search(r"\\root$")
    assert all(_CR_IN_QUERY.search(q) for q in (r"a\r", r"\\\r", "a\rb", r"\x0d"))
    with open(os.path.join(session.config.repo, "a.txt"), "wb") as f:
        f.write(b"x\\root\r\n")
    ok, _status, text = session._do_search_files(
        PilotAction(kind="search_files", query=r"\\root$", arguments={}))
    assert ok and "a.txt" in text


def test_the_last_request_of_a_summary_is_the_text_of_a_message_with_parts(session):
    rows = [{"role": "user", "content": [
        {"type": "text", "text": "fix the login bug"}, {"type": "image_url", "image_url": {"url": "data:"}}]},
        {"role": "user", "content": ""}]
    assert session._extract_task_facts(rows)["last_user"] == "fix the login bug"
    from harness.compaction_residual import extract_handle_index

    assert extract_handle_index(rows)["last_ask"] == "fix the login bug"


def test_an_error_line_of_the_summary_is_one_line(session):
    rows = [{"role": "tool", "content": "error\nall good here\n\n- Error: disk full\nfailed\tto start\n"}]
    assert session._extract_task_facts(rows)["errors"] == ["Error: disk full", "failed\tto start"]


def test_a_path_in_a_summary_keeps_its_root():
    from harness.compaction_residual import _ERROR_RE, _PATH_RE

    text = ("see /etc/app/conf.yaml, ~/notes/a.md, C:/proj/a.txt, src/x/y.py, ./b/c.rs, ../d/e.go "
            "and (/tmp/z.log) at https://example.com/a/b.html openrouter:x/y.z /top.txt "
            "$HOME/.config/app.toml ~me/n.md node_modules/@scope/p/i.js 'a/b.c' [d/e.f](g/h.i) 1/2.5, 3/4.5. 2024/01.log log/app.log.1")
    assert _PATH_RE.findall(text) == [
        "/etc/app/conf.yaml", "~/notes/a.md", "C:/proj/a.txt", "src/x/y.py", "./b/c.rs", "../d/e.go",
        "/tmp/z.log", "x/y.z", "/top.txt",
        "$HOME/.config/app.toml", "~me/n.md", "node_modules/@scope/p/i.js", "a/b.c", "d/e.f", "g/h.i",
        "2024/01.log", "log/app.log.1"]
    assert _ERROR_RE.findall("error\nall good here\n- Error: disk full") == ["- Error: disk full"]
    start = time.monotonic()
    assert _PATH_RE.findall("a/" * 20_000) == []
    assert time.monotonic() - start < 2.0


def test_the_later_line_of_one_message_wins(session):
    from harness.compaction_residual import extract_handle_index

    text = "Do not use redis for the cache\nDecision: use redis for the cache"
    assert extract_handle_index([{"role": "assistant", "content": text}])["stems"] == [
        "Decision: use redis for the cache"]
    index = extract_handle_index([{"role": "tool", "content":
        "failed: never use X\nConstraint: do not Y\nsee job://build-7. and artifact://r1/out.txt."}])
    assert index["stems"] == ["error: failed: never use X", "Constraint: do not Y"]
    assert index["handles"] == ["artifact://r1/out.txt", "job://build-7"]
    assert index["files"] == []
    index = extract_handle_index([{"role": "tool", "content": "host 192.168.1.5 runs v1.2.3 now"}])
    assert index["facts"] == ["192.168.1.5", "v1.2.3"]
    long = "error: " + "x" * 300
    rows = [{"role": "tool", "content": f"{long}1\n{long}2"}]
    assert len(session._extract_task_facts(rows)["errors"]) == 1


def test_the_stems_line_of_a_hybrid_summary_keeps_its_stems_apart():
    from harness.compaction_residual import _split_stem_list, _stem_line

    stems = ["Never use redis; it is slow", "we switched to postgres", "the cache is retired now"]
    assert _split_stem_list(_stem_line(stems)) == stems
    assert _split_stem_list(_stem_line(["fix it; never again"])) == ["fix it; never again"]
    assert _split_stem_list(_stem_line(["Never X;", "a;; b", "c"])) == ["Never X", "a; b", "c"]
    assert _split_stem_list("(none)") == []


def test_the_story_of_a_summary_has_words_and_no_picture_data():
    parts = [{"type": "text", "text": "Rotate the billing credentials every quarter"},
             {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]
    assert compaction_vault.select_story_lines([{"role": "user", "content": parts}]) == [
        "Rotate the billing credentials every quarter"]
    assert compaction_vault.select_story_lines([{"role": "user", "content": parts[1:]}]) == []
    prose = r"Use TCP/IP and/or Node.js for the bridge, match \d+ at 1/2.5 there"
    rows = [{"role": "user", "content": text} for text in (prose, "see src/a/b.py for it", "open C:\\work\\x now",
                                                          r"take \\server\share\report.txt")]
    assert compaction_vault.select_story_lines(rows) == [prose]
    names = ["billing", "harbor", "window", "carpet", "lantern", "marble", "garden", "copper", "velvet",
             "thunder", "pepper", "canyon", "ribbon", "saddle"]
    rows = [{"role": "user", "content": f"The {n} plan is ready for {n} review"} for n in names]
    assert compaction_vault.select_story_lines(rows + rows[:1])[-1] == rows[0]["content"]


def test_each_advance_of_the_plan_moves_it(session):
    session.pilot = _steps(
        [{"kind": "todo", "arguments": {"op": "init", "items": ["a", "b", "c", "d"]}}],
        *[[{"kind": "todo", "arguments": {"op": "advance"}}]] * 4)
    list(session.send("go"))
    assert "4/4" in _history(session) and "cached repeat" not in _history(session)


def _verdicts(kind, count, between=lambda state: None, **fields):
    from harness import pilot_guards as guards

    state, out = guards.TurnGuardState(), []
    for _ in range(count):
        act = PilotAction(kind=kind, **fields)
        verdict = guards.check_loop_guard(state, kind, act)
        out.append("replay" if verdict.replay else "refuse" if verdict.suppress else "run")
        if out[-1] != "refuse":
            guards.record_action_execution(state, kind, act)
        if out[-1] == "run":
            guards.record_successful_result(state, kind, act, "ok")
        between(state)
    return out


@pytest.mark.parametrize("kind", [
    "browser_click", "browser_scroll", "computer_use", "call_mcp", "nested_session", "todo", "load_scratch"])
def test_a_repeat_of_a_live_action_runs(kind):
    assert _verdicts(kind, 5, arguments={"direction": "down"}) == ["run"] * 5


@pytest.mark.parametrize("kind,fields", [
    ("run_ipython", {"content": "check()"}), ("run_command", {"command": "pytest -q"}),
    ("view_image", {"path": "chart.png"}), ("edit_file", {"path": "a", "old_str": "x", "new_str": "y"})])
def test_a_repeat_after_a_change_runs_and_a_plain_repeat_does_not(kind, fields):
    from harness.pilot_guards import record_native_workspace_mutation

    assert _verdicts(kind, 4, **fields) == ["run", "replay", "refuse", "refuse"]
    assert _verdicts(kind, 4, record_native_workspace_mutation, **fields) == ["run"] * 4


def test_a_live_action_in_an_endless_loop_still_ends_the_turn(session):
    session.pilot = _steps(*[[{"kind": "todo", "arguments": {"op": "view"}}]] * 30)
    events = list(session.send("go"))
    assert [e for e in events if e.kind == "notice" and e.data.get("kind") == "stagnation"]
    assert 10 <= session.pilot.n <= 12


@pytest.mark.parametrize("kind,field", [("run_command", "command"), ("search_files", "query")])
def test_spaces_inside_a_command_or_a_search_make_another_call(kind, field):
    from harness.pilot_guards import normalize_action_args

    keys = {normalize_action_args(kind, PilotAction(kind=kind, **{field: text})) for text in ("x 'a b'", "x 'a  b'")}
    assert len(keys) == 2
