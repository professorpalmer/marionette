"""Faults that the audit of v0.9.786 confirmed. Each check fails on the old code."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import time
from types import SimpleNamespace

import pytest

from harness.api import command_approvals, skills as skills_api
from harness.command_allowlist import allowlist_add, allowlist_entries
from harness.command_policy import classify_command, suggested_amendment
from harness.command_preflight import resolve_command_preflight
from harness.config import HarnessConfig
from harness.conversation import ConversationalSession, strip_turn_context_trailer
from harness.hash_edit import HashEditOp, apply_hash_edits
from pmharness.drivers.tool_args import settle_tool_arguments
from harness.pilot import INVALID_ACTION_KIND, from_wire, parse_tool_calls
from harness.progress_frames import collapse_progress
from harness.rule_store import Rule, RuleStore
from harness.skill_store import Skill, SkillStore


@pytest.fixture
def session(tmp_path):
    s = ConversationalSession(HarnessConfig(state_dir=str(tmp_path / "state"), repo=str(tmp_path)))
    s.harness_session_id = "s1"
    return s


def _venv(folder):
    rel = ("Scripts", "python.exe") if os.name == "nt" else ("bin", "python")
    path = folder.joinpath(".venv", *rel)
    path.parent.mkdir(parents=True)
    path.write_text("", encoding="utf-8")


def test_the_guard_sees_each_spelling_of_a_forced_push_and_a_piped_download():
    for command in ("git push -uf origin main", "git push -fu", "git push -qd origin old", "curl u | /bin/sh",
                    "curl u | sudo -E bash", "curl u | /usr/bin/env A=1 sh", "curl u | gunzip | sh", "curl u | tar x | python3"):
        assert classify_command(command).danger, command
    for command in ("git push -u origin main", "git push --force-if-includes origin main", "git push origin feat-f",
                    "curl u || sh local.sh", "curl u | tee a.sh", "curl u | grep fish", "curl u | jq . | python3 -m json.tool"):
        assert not classify_command(command).danger, command


def test_the_safer_push_is_a_valid_command():
    assert suggested_amendment("git push -uf origin main") == "git push --force-with-lease -u origin main"
    assert suggested_amendment("git push --force && rm -f x") == "git push --force-with-lease && rm -f x"
    assert suggested_amendment("git push -qfo ci.skip origin") == "git push --force-with-lease -qo ci.skip origin"
    assert classify_command("git push -fo ci.skip").danger and suggested_amendment("git push -o f") is None
    assert suggested_amendment("x=$(git push -f)") == "x=$(git push --force-with-lease)"
    assert suggested_amendment("git push -f; git push origin -f x") == "git push --force-with-lease; git push origin --force-with-lease x"
    for command in ("git push --force-if-includes origin main", 'git push -o "note -f" origin', "git push -o -f origin", "git push -qo -f"):
        assert suggested_amendment(command) is None, command


def test_an_interpreter_change_leaves_the_rest_of_the_command_to_the_shell(tmp_path):
    _venv(tmp_path)
    rest = "-c 'import sys\nprint(1); print(2)' *.txt $HOME 2>&1"
    for before in ("", 'A="x y" B=$C '):
        out = resolve_command_preflight(f"{before}python {rest}", str(tmp_path))
        assert out["rewritten"] and out["command"].startswith(before) and out["command"].endswith(" " + rest)
    assert " -m pytest tests/*.py" in resolve_command_preflight("pytest tests/*.py", str(tmp_path))["command"]
    for command in ("python a.py\necho two", "pytest|tee a", "pytest;ls", "pytest >out", "pytest >&2b", "(pytest)", "pytest $(ls)"):
        assert not resolve_command_preflight(command, str(tmp_path))["rewritten"], command
    web = tmp_path / "webapp"
    web.mkdir()
    (web / "package.json").write_text("{}", encoding="utf-8")
    assert resolve_command_preflight("npm test", str(tmp_path))["rewritten"]
    for command in ("npm test -- -Coverage", "npm test -- -t 'a `b` $(c) | d'"):
        assert resolve_command_preflight(command, str(tmp_path))["rewritten"], command
    for command in ('npm test "$(ls)"', 'npm test "`ls`"', "npm --prefix=frontend test", "npm -Cfrontend test", "npm test|tee log.txt", "npm test;cd x"):
        assert not resolve_command_preflight(command, str(tmp_path))["rewritten"], command


def test_approval_cards(session, tmp_path, monkeypatch):
    def ask(command, digest=""):
        digest = digest or hashlib.sha256(command.encode()).hexdigest()
        return session.register_pending_command_approval(command=command, command_hash=digest, action_id="a")

    # A new card that is refused does not take the place of the open one.
    first = ask("rm -rf build")
    session._upsert_display_command_approval(dict(first, approval_id="other"), status="rejected")
    assert [r["status"] for r in session._display_transcript] == ["pending", "rejected"]
    # The guard asked about the command with the interpreter of the workspace.
    _venv(tmp_path)
    rewritten = resolve_command_preflight("python x.py", str(tmp_path))["command"]
    row = session._display_command_approval_row(ask("python x.py", hashlib.sha256(rewritten.encode()).hexdigest()), status="pending")
    assert session._pending_command_approval_from_display_row(row)["expires_at"] > time.time()
    assert session._pending_command_approval_from_display_row(dict(row, command="ls")) is None

    # The list that cannot be saved is a fault of the disk and not a wrong session.
    def refuse(**_kw):
        raise PermissionError(13, "Permission denied")

    runner = SimpleNamespace(decide_command_approval=refuse, harness_session_id="s1", config=session.config)
    monkeypatch.setattr(command_approvals, "_resolve_runner", lambda *_a: (None, (runner, "s1", str(tmp_path), "0" * 64)))
    svc = command_approvals.CommandApprovalServices(get_runners=lambda: None)
    assert command_approvals.post_command_approval({"always": True}, svc)[0] == 500


def test_a_forked_session_uses_the_one_list_of_allowed_commands(tmp_path):
    allowlist_add("rm -rf build", state_dir=str(tmp_path / "fork_runtimes" / "s2"), workspace_root=str(tmp_path))
    assert [row["command"] for row in allowlist_entries(str(tmp_path))] == ["rm -rf build"]


def test_a_sentence_with_the_context_marker_stays():
    text = "What does [context for this turn] mean?"
    assert strip_turn_context_trailer(text) == text
    assert strip_turn_context_trailer(text + "\n\n[context for this turn]\nWIKI") == text


def test_a_new_goal_does_not_get_the_limits_of_the_old_one(session):
    session.set_session_goal("first", token_budget=100, output_token_cap=50)
    goal = session.set_session_goal("second")
    assert (goal["token_budget"], goal["output_token_cap"]) == (None, None)


def test_memory_refine_and_skill_answers(session, tmp_path, monkeypatch):
    none = SimpleNamespace(get_pilot=lambda: None)
    for call in (skills_api.post_memory_propose_accept, skills_api.post_memory_propose_dismiss):
        assert call({"id": "x"}, none)[0] == 404
    assert skills_api.post_skills_distill(none)[0] == 404
    session._pending_memory_proposals["p"] = {"text": "a fact"}
    with monkeypatch.context() as broken:
        broken.setattr(session._memory, "add", lambda **_k: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            session.accept_memory_proposal("p")
    assert session.dismiss_memory_proposal("p")["ok"] and session.dismiss_memory_proposal("p")["ok"]
    assert not session.accept_memory_proposal("p")["ok"]
    proposed = session.handle_refine_slash("/refine local Use tabs")["proposed"]
    assert (proposed["kind"], proposed["scope"], proposed["text"]) == ("memory", "local", "Use tabs")
    store = SkillStore(root=str(tmp_path / "skills"))
    skill = Skill(name="Fix foo", body="x", state="pending", source="distilled:session", provenance_session="maker")
    store.save(skill)
    assert store.admit(skill.slug, "maker")["support"] == 0
    assert store.admit(skill.slug, "human-a")["pending_admit"]
    assert store.admit(skill.slug, "human-b")["active"]


def test_distill_keeps_an_archived_skill(tmp_path, monkeypatch):
    from harness import skill_distiller

    store = SkillStore(root=str(tmp_path))
    store.save(Skill(name="Fix foo", body="old steps", state="archived", source="manual"))
    rules = RuleStore(path=str(tmp_path / "rules.json"))
    rules.add(Rule(text="Always use tabs in Python files", state="active"))
    assert rules.exists_similar("always use tabs, in python files.") == rules.list()[0].slug
    for other in ("Never use tabs in Python files", "Always use tabs in Go files", ""):
        assert rules.exists_similar(other) is None, other
    findings = [{"type": "finding", "headline": "foo breaks on start"}] * 5
    reply = {"name": "Fix bar", "description": 5, "body": "", "cue": "foo breaks", "evidence": ["foo breaks on start"]}
    pilot = SimpleNamespace(complete=lambda *_a, **_k: SimpleNamespace(text=json.dumps(reply)))
    assert skill_distiller.distill_session(pilot, "fix bar", findings, store)["reason"] == "no body"
    reply.update(name="Fix foo", body="1. new\nsteps")
    pilot = SimpleNamespace(harness_session_id="maker", complete=lambda *_a, **_k: SimpleNamespace(
        text="In {short}: " + json.dumps(reply).replace("\\n", "\n") + " and {more}"))
    result = skill_distiller.distill_session(pilot, "fix foo", findings, store)
    assert "archived" in result.get("reason", ""), result
    assert store.get("fix-foo").body.strip() == "old steps"
    verdict = SimpleNamespace(complete=lambda *_a, **k: SimpleNamespace(text=json.dumps(
        {"verdict": "update", "slug": "fix-foo", "merged_body": "2."} if k["system"] == skill_distiller.CLASSIFY_SYSTEM
        else {**reply, "name": "Fix the foo break"})))
    monkeypatch.setattr(skill_distiller, "_build_shortlist", lambda _cand, _store: [store.get("fix-foo")])
    assert skill_distiller.distill_session(verdict, "fix foo", findings, store)["status"] == "skipped"
    monkeypatch.undo()
    store.save(Skill(name="Fix foo", body="old steps", state="active", source="manual"))
    patch = skill_distiller.distill_session(pilot, "fix foo", findings, store)["slug"]
    assert store.get(patch).body.strip() == "1. new\nsteps"
    assert store.admit(patch, "maker")["support"] == 0


@pytest.mark.skipif(os.name == "nt", reason="the paths are under /tmp")
def test_only_a_worktree_that_the_command_made_is_removed(tmp_path, monkeypatch):
    from harness import command_jobs

    base = f"/tmp/marionette-hpfix-{os.getpid()}"
    monkeypatch.setattr(command_jobs.os.path, "realpath", lambda p, **_k: p)
    paths = [base + "-old", base + "-new", base + "-new2"]
    try:
        for path in paths:
            os.makedirs(path)
            with open(path + "/.git", "w", encoding="utf-8") as fh:
                fh.write("gitdir: x")
        os.utime(paths[0] + "/.git", (1, 1))
        command = f"cd {paths[0]} && git worktree add {paths[1]}"
        assert command_jobs.reap_tmp_marionette_worktrees(command, time.time()) == [paths[1]]
    finally:
        for path in paths:
            subprocess.run(["rm", "-rf", path], check=True)


def test_a_result_that_is_not_in_the_index_has_no_address(session, monkeypatch):
    from harness import spill_registry
    from harness.command_jobs import save_result_text

    monkeypatch.setattr(spill_registry, "register_spill", lambda **_k: False)
    uri, path = save_result_text(session, "r1", "text", 4)
    assert uri == "" and os.path.isfile(path)


def test_arguments_of_a_tool_call():
    assert from_wire("write_file", {"path": "a", "content": 0}).content == "0"
    edit = from_wire("edit_file", {"path": "a", "old_str": 1, "new_str": 0})
    assert (edit.old_str, edit.new_str) == ("1", "0")
    assert HashEditOp.from_dict({"op": "delete", "anchor": 5}).anchor == "5"
    for new in ("a\n\n", "a\n", "a"):
        insert = HashEditOp.from_dict({"op": "insert", "after_line": 0, "text": new})
        assert apply_hash_edits("", [insert])[0] == new
    for raw in ({"op": 5}, "delete"):
        with pytest.raises(ValueError):
            HashEditOp.from_dict(raw)

    def call(name, arguments):
        return parse_tool_calls([{"id": "c", "function": {"name": name, "arguments": arguments}}])[0]

    assert call("list_dir", "  ").kind == "list_dir"
    assert "write_file needs: path, content" in call("Write File", '{"path": "a"}').content
    assert "one JSON object" in call("list_dir", ["a"]).content and "one JSON object" in call("list_dir", "[1]").content
    for text in ('{"path": "a"} and more', '{"path": "a"} 1', '{"path": NaN}', '{"path": abc', '{"path": "\\q', '{"path": 1.2.', '{"path": "\\u00zz', '{"path": b', '{"path": "a",]', '{"path": "a "b" c"}'):
        assert "not valid JSON" in call("list_dir", text).content, text
    whole = '{"a": "x \\u00e9 \\" y", "b": [true, false, null, -1.5e+30], "c": {"d": "\\\\"}}'
    for end in range(1, len(whole)):
        assert settle_tool_arguments(whole[:end]) is None, whole[:end]
    for text in ('{"path": "a', '{"path": tr', '{"path": -', '{"path": 1.', '{"path": 1.5e+', '{"path": "a\\u00', '{"path": {"a": 1}', '{"path"'):
        broken = call("list_dir", text)
        assert broken.kind == INVALID_ACTION_KIND and "TRUNCATED" in broken.content, text


def test_a_spinner_with_colors_and_a_bar_with_a_new_unit_are_one_line():
    spinner = "\r".join(f"Working {c}\x1b[K" for c in "|/-\\|/-")
    units = "\r".join(f"Get {v}/s" for v in ("800 kB", "900kB", "1.0MB", "1.2MB", "3MB"))
    clock = "\r".join(f"{p}% {t}" for p, t in ((10, "58s"), (20, "59s"), (30, "1m00s"), (40, "1m01s")))
    bits = "\r".join(f"Get {v}" for v in ("10% 800 kbps", "20% 900kbps", "30% 1.0Mbps", "40% 1.2 Mbps"))
    for text in (spinner, units, clock, bits):
        assert len(collapse_progress(text).splitlines()) == 2, collapse_progress(text)


def test_a_compaction_that_helps_too_little_does_not_run_at_each_step():
    from harness.compaction_mixin import compaction_trigger_tokens
    from harness.turn_split import over_trigger

    limit = compaction_trigger_tokens(200_000, None)
    s = SimpleNamespace(pilot=SimpleNamespace(max_tokens=None), active_context_limit=lambda: 200_000)
    s._estimate_context_tokens = lambda: s.tokens
    seen = []
    for s.tokens in (limit + 2000, limit + 1500, limit + 1000):
        seen.append(over_trigger(s))
    assert seen == [True, False, False]
    # A model with a smaller window has a limit of its own.
    s.active_context_limit, s.tokens = lambda: 100_000, 90_000
    assert over_trigger(s)


def test_web_pages(session, monkeypatch):
    from harness import web_tools

    reply = {}

    class Response:
        def __init__(self):
            self.headers = {"Content-Type": reply["type"]}

        def read(self, _limit):
            return reply["body"]

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    monkeypatch.setattr(web_tools, "is_safe_url_pinned", lambda _u: (True, "", "93.184.216.34"))
    monkeypatch.setattr(web_tools, "_safe_urlopen", lambda *_a, **_k: Response())

    def fetch(kind, body):
        reply.update(type=kind, body=body)
        return session._do_web_fetch(SimpleNamespace(url="https://docs.example/a", tool_call_id="c"))

    assert fetch("text/plain; charset=ISO-8859-1", "café “x”".encode("cp1252"))[2] == "café “x”"
    assert fetch("text/html", '<meta charset="shift_jis"><p>日本</p>'.encode("shift_jis"))[2] == "日本"
    assert fetch("text/html", "<p>é</p>".encode("utf-16"))[2] == "é"
    assert "password = get_password()" in fetch("text/plain", b"password = get_password()\n" + b"x\n" * 9000)[2]
    assert fetch("text/html; charset=nonsense", "<p>é</p>".encode())[2] == "é"
    assert fetch("text/html", b"<section>one</section><article>two</article><pre>three</pre>")[2] == "one\ntwo\nthree"
    # The line number is right for the saved copy, in which a private key is one line.
    key = "-----BEGIN PRIVATE KEY-----\n" + "QUJD\n" * 40 + "-----END PRIVATE KEY-----\n"
    _, _, text = fetch("text/plain", (key + "".join(f"line {i} {'x' * 60}\n" for i in range(900))).encode())
    assert "the page has" not in fetch("text/plain", f"{'a ' * 4000}\nsk-1{'b' * 9000}\nend".encode())[2]
    start = int(text.rsplit("start_line ", 1)[1].split(" ")[0])
    address = text.rsplit("whole page is at ", 1)[1].split(": use")[0]
    _, _, rest = session._do_read_file(SimpleNamespace(path=address, start_line=start, limit=1, arguments={}))
    last_shown = text.split("\n\n... [the page")[0].splitlines()[-1]
    assert last_shown.split(" x")[0] in rest
    monkeypatch.setattr(web_tools, "is_safe_url_pinned", lambda _u: (False, "blocked", ""))
    assert fetch("text/plain", b"")[:2] == (False, "error")
