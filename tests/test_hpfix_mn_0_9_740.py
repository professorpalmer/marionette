"""Faults that the v0.9.740 release audit found."""
from __future__ import annotations

import io
import os
import random
import shlex
import subprocess
import time
import types

import pytest

from harness import model_fetch as mf
from harness.api.redaction import redact_key_shapes, redact_secret_text, redact_stored_output
from harness.checkpoint_hunks import _update_line_authorship
from harness.checkpoints import CheckpointStore
from harness.command_hints import command_failure_hint, is_informational_exit
from harness.command_jobs import _bound_or_spill_output, _bounded_preview
from harness.context_budget import generate_preview, hidden_error_lines
from harness.diffreview import parse_unified_diff, reconstruct_diff
from harness.local_models import _ip_kind, _is_metadata_host
from harness.tool_dispatch import _recoverable_command_output
from pmharness.drivers import http_pool


def _git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True).stdout


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path / "home" / "state"))
    path = tmp_path / "repo"
    path.mkdir()
    _git(path, "init", "-q")
    _git(path, "config", "user.name", "t")
    _git(path, "config", "user.email", "t@example.com")
    _git(path, "config", "core.autocrlf", "false")
    (path / "a.txt").write_bytes(b"".join(b"l%d\n" % i for i in range(40)))
    (path / "crlf.txt").write_bytes(b"a\r\nb\r\n\xff\r\nc")
    _git(path, "add", "-A")
    _git(path, "commit", "-qm", "i")
    return path


def _tracker(path):
    tracker = CheckpointStore(str(path), session_id="s").hunk_tracker()
    assert tracker.ensure_baseline()
    return tracker


def _hunks(tracker):
    live = tracker.recompute()
    assert live["ok"], live
    return {row["path"]: row["hunks"] for row in live["files"]}


# -- live hunks ---------------------------------------------------------------

def test_revert_of_added_lines_keeps_the_file(repo):
    before = (repo / "a.txt").read_bytes()
    tracker = _tracker(repo)
    (repo / "a.txt").write_bytes(before + b"new\n")
    [hunk] = _hunks(tracker)["a.txt"]
    assert tracker.revert_hunk(hunk["id"])["ok"]
    assert (repo / "a.txt").read_bytes() == before


def test_revert_of_removed_lines_keeps_the_other_edits(repo):
    before = (repo / "a.txt").read_bytes()
    tracker = _tracker(repo)
    (repo / "a.txt").write_bytes(before.replace(b"l2\n", b"").replace(b"l35\n", b"edit\n"))
    first, _second = _hunks(tracker)["a.txt"]
    assert first["kind"] == "removed"
    assert tracker.revert_hunk(first["id"])["ok"]
    assert (repo / "a.txt").read_bytes() == before.replace(b"l35\n", b"edit\n")


def test_each_hunk_can_be_reverted_after_another(repo):
    before = (repo / "a.txt").read_bytes()
    tracker = _tracker(repo)
    (repo / "a.txt").write_bytes(before.replace(b"l2\n", b"X\n").replace(b"l35\n", b"Y\n"))
    for left in (2, 1):
        hunks = _hunks(tracker)["a.txt"]
        assert len(hunks) == left
        assert tracker.revert_hunk(hunks[0]["id"])["ok"]
    assert _hunks(tracker) == {}
    assert (repo / "a.txt").read_bytes() == before


def test_an_id_of_an_old_view_does_not_name_another_hunk(repo):
    before = (repo / "a.txt").read_bytes()
    tracker = _tracker(repo)
    (repo / "a.txt").write_bytes(before.replace(b"l2\n", b"X\n").replace(b"l35\n", b"Y\n"))
    first = _hunks(tracker)["a.txt"][0]["id"]
    assert tracker.revert_hunk(first)["ok"]
    assert not tracker.revert_hunk(first)["ok"]
    assert b"Y\n" in (repo / "a.txt").read_bytes()


def test_an_accepted_hunk_stays_accepted_after_a_revert_above_it(repo):
    before = (repo / "a.txt").read_bytes()
    tracker = _tracker(repo)
    (repo / "a.txt").write_bytes(before.replace(b"l2\n", b"X\nX2\n").replace(b"l35\n", b"Y\n"))
    first, second = _hunks(tracker)["a.txt"]
    assert tracker.accept_hunk(second["id"])["ok"]
    assert tracker.revert_hunk(first["id"])["ok"]
    [left] = _hunks(tracker)["a.txt"]
    assert (left["id"], left["status"]) == (second["id"], "accepted")


def test_revert_keeps_line_ends_and_bytes(repo):
    before = (repo / "crlf.txt").read_bytes()
    tracker = _tracker(repo)
    (repo / "crlf.txt").write_bytes(before.replace(b"b\r\n", b"B\r\n"))
    [hunk] = _hunks(tracker)["crlf.txt"]
    assert tracker.revert_hunk(hunk["id"])["ok"]
    assert (repo / "crlf.txt").read_bytes() == before


def test_names_new_files_and_removed_files(repo):
    (repo / "untracked.txt").write_bytes(b"one\n")
    (repo / "raw.bin").write_bytes(b"\0\xff\r\n")
    tracker = _tracker(repo)
    (repo / "untracked.txt").write_bytes(b"two\n")
    (repo / "my file.txt").write_bytes(b"x\n")
    (repo / "\u00e9.txt").write_bytes(b"")
    (repo / "raw.bin").unlink()
    (repo / "crlf.txt").rename(repo / "moved.txt")
    tracker.record_agent_write("my file.txt")
    hunks = _hunks(tracker)
    assert {path: rows[0]["kind"] for path, rows in hunks.items()} == {
        "untracked.txt": "modified", "my file.txt": "added", "\u00e9.txt": "added",
        "raw.bin": "removed", "crlf.txt": "removed", "moved.txt": "added",
    }
    assert hunks["my file.txt"][0]["source"] == "agent"
    for rows in hunks.values():
        assert tracker.revert_hunk(rows[0]["id"])["ok"]
    assert _hunks(tracker) == {}
    assert (repo / "raw.bin").read_bytes() == b"\0\xff\r\n"
    assert not (repo / "my file.txt").exists()


def test_hunks_of_a_workspace_in_a_subfolder(repo):
    sub = repo / "sub"
    sub.mkdir()
    (sub / ".conf").write_bytes(b"one\n")
    tracker = _tracker(sub)
    (sub / ".conf").write_bytes(b"two\n")
    (repo / "a.txt").write_bytes(b"outside\n")
    tracker.record_agent_write(".conf")
    [(path, [hunk])] = _hunks(tracker).items()
    assert (path, hunk["source"]) == (".conf", "agent")
    assert tracker.revert_hunk(hunk["id"])["ok"]
    assert (sub / ".conf").read_bytes() == b"one\n"


def test_a_file_with_an_index_flag_shows_its_edit(repo):
    _git(repo, "update-index", "--assume-unchanged", "a.txt")
    tracker = _tracker(repo)
    (repo / "a.txt").write_bytes(b"edit\n")
    assert list(_hunks(tracker)) == ["a.txt"]


@pytest.mark.skipif(os.name == "nt", reason="a link needs a privilege on Windows")
def test_revert_of_a_file_that_became_a_link(repo):
    before = (repo / "a.txt").read_bytes()
    tracker = _tracker(repo)
    (repo / "a.txt").unlink()
    (repo / "a.txt").symlink_to("crlf.txt")
    [hunk] = _hunks(tracker)["a.txt"]
    assert tracker.revert_hunk(hunk["id"])["ok"]
    assert not (repo / "a.txt").is_symlink()
    assert (repo / "a.txt").read_bytes() == before


def test_a_changed_binary_file_and_a_new_mode_have_a_hunk(repo):
    (repo / "raw.bin").write_bytes(b"\0\1")
    tracker = _tracker(repo)
    (repo / "raw.bin").write_bytes(b"\0\2")
    [hunk] = _hunks(tracker)["raw.bin"]
    assert hunk["kind"] == "modified"
    assert tracker.accept_hunk(hunk["id"])["ok"]
    assert _hunks(tracker)["raw.bin"][0]["status"] == "accepted"
    (repo / "raw.bin").write_bytes(b"\0\3")
    [hunk] = _hunks(tracker)["raw.bin"]
    assert hunk["status"] == "pending"
    assert tracker.revert_hunk(hunk["id"])["ok"]
    assert (repo / "raw.bin").read_bytes() == b"\0\1"
    if os.name != "nt":
        (repo / "a.txt").chmod(0o755)
        [hunk] = _hunks(tracker)["a.txt"]
        assert tracker.revert_hunk(hunk["id"])["ok"]
        assert not os.access(repo / "a.txt", os.X_OK)


def test_only_a_newline_ends_a_line_of_a_diff(repo):
    odd = "l1\x0cx\r\u2028y\n".encode()
    before = (repo / "a.txt").read_bytes()
    tracker = _tracker(repo)
    (repo / "a.txt").write_bytes(before.replace(b"l1\n", odd))
    [hunk] = _hunks(tracker)["a.txt"]
    assert "+" + odd.decode() in hunk["lines"]
    assert all(line[0] in " +-" for line in hunk["lines"])
    patch = tracker.recompute()["diff"]
    files = parse_unified_diff(patch)
    decisions = {h["decision_id"]: "accept" for f in files for h in f["hunks"]}
    assert reconstruct_diff(files, decisions) == patch


def test_marks_move_with_their_lines():
    agent = {"1": "agent", "2": "agent", "3": "agent"}
    assert _update_line_authorship("a\nb\nc\n", "b\nc\n", "external", agent) == {"1": "agent", "2": "agent"}
    assert _update_line_authorship("a\nb\nc\n", "x\na\nb\nc\n", "external", agent) == {
        "1": "external", "2": "agent", "3": "agent", "4": "agent",
    }
    assert _update_line_authorship("a\r\nb\r\n", "a\nb\n", "external", {"2": "agent"}) == {"2": "agent"}
    assert _update_line_authorship("a\nb\r", "a\nb", "external", {"2": "agent"}) == {"2": "external"}
    same = {str(n + 1): "agent" for n in range(300)}
    moved = _update_line_authorship("x\n" * 300, "x\n" * 9 + "y\n" + "x\n" * 290 + "z\n", "external", same)
    assert [n for n, mark in moved.items() if mark == "external"] == ["10", "301"]


def test_the_owner_of_a_hunk_is_the_owner_of_its_changed_lines(repo):
    before = (repo / "a.txt").read_bytes()
    tracker = _tracker(repo)
    for text, mark in (
        (before.replace(b"l5\n", b"X\n"), tracker.fs_notify), (before, tracker.fs_notify),
        (before.replace(b"l6\n", b""), tracker.record_agent_write),
    ):
        (repo / "a.txt").write_bytes(text)
        mark("a.txt")
    assert _hunks(tracker)["a.txt"][0]["source"] == "agent"


@pytest.mark.parametrize("header, path", [
    ("a/my file.txt b/my file.txt", "my file.txt"), ("a/x b/x b/x b/x", "x b/x"),
    ('"a/\\303\\251 \\"q\\".txt" "b/\\303\\251 \\"q\\".txt"', '\u00e9 "q".txt'),
    ("a/old name b/new name", "new name"), ('a/old "b/\\303\\251"', "\u00e9"),
])
def test_the_path_of_a_binary_file(header, path):
    diff = f"diff --git {header}\nindex 1..2 100644\nBinary files differ\n"
    assert [f["path"] for f in parse_unified_diff(diff)] == [path]


# -- checkpoints --------------------------------------------------------------

def test_snapshot_with_a_new_repository_inside(repo):
    for name in ("n1", "n 2") + (("x\ny",) if os.name != "nt" else ()):
        nested = repo / "sub" / name
        nested.mkdir(parents=True)
        _git(nested, "init", "-q")
        (nested / "f").write_bytes(b"x")
    (repo / "new.txt").write_bytes(b"new\n")
    made = CheckpointStore(str(repo / "sub"), session_id="s").snapshot("one", "manual")
    assert made
    names = _git(repo, "ls-tree", "-r", "--name-only", made).decode().split("\n")
    assert "new.txt" in names and "a.txt" in names
    assert not [name for name in names if name.startswith("sub/")]


# -- command output -----------------------------------------------------------

def test_quiet_of_an_earlier_command_does_not_hide_a_failure():
    conflict = "CONFLICT (content): Merge conflict in a.txt\nAutomatic merge failed"
    assert command_failure_hint("git diff --quiet; git merge dev", 1, conflict)
    assert command_failure_hint("git merge dev; git diff --quiet", 1, conflict) is None


def test_cmd_phrase_in_the_compared_text_is_no_missing_program():
    text = "< 'foo' is not recognized as an internal or external command\n"
    assert command_failure_hint("diff a.txt b.txt", 1, text) is None
    assert "where foo" in command_failure_hint("python run.py", 1, text)
    assert "findstr" in command_failure_hint("type a | grep x", 1, text.replace("foo", "grep"))
    path = r"C:\Users\O'Brien\tool"
    assert f"where {path}`" in command_failure_hint(f"{path} x", 1, text.replace("foo", path))
    assert "findstr" in command_failure_hint("grep.exe x a", 1, text.replace("foo", "grep.exe"))


@pytest.mark.parametrize("command, answer", [
    ('ls | grep "a|b"', True), ("grep -E 'foo;bar' f", True), ('FOO="a b" grep x f', True),
    ("sudo -u root grep x f", True), ("env -i grep x f", True), ("time -p grep x f", True),
    ("nohup grep x f", True), ("! grep x f", True), ("cat f |& grep x", True), ("/usr/bin/grep x f", True),
    ("grep x f # none; make", True), ("git -C sub diff --quiet", True), ("git rev-parse -q --verify x", True),
    ("git grep x", True), ("command grep x f", True),
    ("git pull --quiet", False), ("git commit -q -m diff", False), ("git diff", False), ("git", False),
    ("command -p grep x f", True), ("command -- grep x f", True), ("nohup -- grep x f", True),
    ("command -pv grep", False), ("git diff -- --quiet", False), ("git --config-env a=B diff --quiet", True), ("command -v grep", False), ("grep x f; make", False), ("env", False), ("", False),
])
def test_exit_one_that_is_an_answer(command, answer):
    assert is_informational_exit(command, 1) is answer


def test_error_scan_reads_whole_lines():
    text = "ok\nerrors so far: 0\nok\n"
    assert hidden_error_lines(text, 0, text.index("error") + 5) == ""
    text = "a" * 60 + "\nError: boom " + "z" * 60 + "\n" + "x" * 2000 + "\n"
    text += "Error: other\n" + "x" * 2000 + "\n" + "t" * 99 + "\n"
    for limit in (300, 1500):
        assert "Error: boom" in generate_preview(text, limit, True)[0]


def test_error_line_at_the_start_of_the_tail_stays():
    tail = "Error: boom\n" + "z" * 30
    assert "Error: boom" in generate_preview("a" * 200 + "\n" + tail, len(tail) * 3, True, len(tail))[0]
    assert hidden_error_lines("Error: x\n", 9, 5) == ""


def test_preview_keeps_the_end():
    assert _bounded_preview("ok\n" * 2000 + "the end").endswith("the end")


def test_saved_output_names_its_path(tmp_path):
    session = types.SimpleNamespace(state_dir=str(tmp_path))
    inline, fields = _recoverable_command_output(session, "x" * 60000)
    [saved] = [p for p in tmp_path.rglob("*") if p.is_file() and p.stat().st_size >= 60000]
    assert fields["output_spilled"] and saved.name in inline


def test_output_that_is_not_saved_has_no_secret():
    secret = "sk-ant-api03-" + "Ab1" * 30
    shown, _ = _bound_or_spill_output(types.SimpleNamespace(), "j", f"key {secret}\n" + "x\n" * 40000)
    assert secret not in shown
    assert secret not in _bound_or_spill_output(types.SimpleNamespace(), "j", f"key {secret}\n")[0]
    assert secret not in _recoverable_command_output(types.SimpleNamespace(), f"{secret}\n" + "x\n" * 40000)[0]
    assert secret not in _recoverable_command_output(types.SimpleNamespace(), f"key {secret}\n")[0]


def test_key_shapes():
    keys = ["ghr_" + "a1" * 15, "ASIAIOSFODNN7EXAMPLE", "npm_" + "a1" * 18, "sk_live_" + "a1" * 12,
            "eyJ" + ".".join(["a1" * 10] * 3), "sk-proj-" + "a1" * 12, "xoxb-" + "1a" * 12]
    pem = "-----BEGIN RSA PRIVATE KEY-----\n" + "QUJD\n" * 9 + "-----END RSA PRIVATE KEY-----"
    text = "\n".join(f"x {key} y" for key in keys) + "\n" + pem + "\nend"
    for redact in (redact_key_shapes, redact_stored_output):
        shown = redact(text)
        assert not [key for key in [*keys, "QUJD"] if key in shown]
        assert shown.endswith("\nend") and redact(shown) == shown
    assert not [key for key in keys if key in redact_secret_text(text)]


def test_a_password_in_json_text_and_in_a_joined_name():
    for text in ('error: {\\"password\\": \\"hunter2\\"}', '{\\\\\\"token\\\\\\": \\\\\\"hunter2\\\\\\"}',
                 "dbpassword=hunter2", "myDbPassword: hunter2"):
        assert "hunter2" not in redact_secret_text(text)
        assert redact_secret_text(redact_secret_text(text)) == redact_secret_text(text)
    text = '{\\"password\\": \\"hunter2 \\\\\\"hunter2\\\\\\" hunter2\\", \\"b\\": 1}'
    assert redact_secret_text(text) == '{\\"password\\": \\"REDACTED\\", \\"b\\": 1}'
    assert redact_secret_text('password=\\"a\\"hunter2 x') == "password=REDACTED x"
    assert redact_secret_text('{"Cookie": "sid=hunter2; b=c", "x": 1}') == '{"Cookie": "REDACTED", "x": 1}'
    assert redact_secret_text("{'set-cookie': 'sid=hunter2'}") == "{'set-cookie': 'REDACTED'}"
    for text in ("max_tokens=5", "cookie = read()", "tokens: 7", "keyboard=us", "password reset"):
        assert redact_secret_text(text) == text


def test_an_escaped_space_is_part_of_a_password():
    for redact in (redact_stored_output, redact_secret_text):
        assert redact("PASSWORD=ab\\ cd ef") == "PASSWORD=REDACTED ef"
        assert redact("PASSWORD=ab\\\nnext") == "PASSWORD=REDACTED\nnext"
        assert redact("curl -u me:ab\\ cd http://h") == "curl -u me:REDACTED http://h"
    start = time.monotonic()
    redact_secret_text("curl -a " * 20_000)
    redact_secret_text("a-" * 20_000)
    redact_secret_text('token=\\"a ' * 20_000)
    redact_stored_output("--a-" * 20_000)
    redact_secret_text("password=" + "\\a" * 50_000 + "\nTOKEN=" + "\\" * 50_000)
    assert time.monotonic() - start < 10


@pytest.mark.parametrize("text, shown", [
    ("redis://:hunter2@host:6379/0", "redis://:REDACTED@host:6379/0"),
    ("curl -u 'bob:hunter2' http://h", "curl -u 'bob:REDACTED' http://h"),
    ('curl --user "bob:hunter2 \\" hunter2" http://h', 'curl --user "bob:REDACTED" http://h'),
    ("curl -u bob:hunter2 http://h", "curl -u bob:REDACTED http://h"),
    ("curl -u :hunter2 http://h", "curl -u :REDACTED http://h"),
    ("curl -u 'bob:hunter2 hunter2'x http://h", "curl -u 'bob:REDACTED' http://h"),
    ("curl -u 'bob:hunter2'\\''hunter2 hunter2' http://h", "curl -u 'bob:REDACTED' http://h"),
    ("curl -u 'bob smith':hunter2 http://h", "curl -u 'bob smith':REDACTED http://h"),
    ('{"cmd": "API_KEY=hunter2", "x": 1}', '{"cmd": "API_KEY=REDACTED", "x": 1}'),
    ("docker run -e 'API_KEY=hunter2 hunter2' img", "docker run -e 'API_KEY=REDACTED' img"),
    ('"API_KEY=hunter2"hunter2 x', '"API_KEY=REDACTED'),
    ("API_TOKEN=Bearer hunter2 x", "API_TOKEN=REDACTED x"),
    ("mysql --password hunter2 -h db", "mysql --password REDACTED -h db"),
    ("mysql --user=root --password=hunter2 db", "mysql --user=root --password=REDACTED db"),
    ("t --client-secret hunter2 --access-token=-hunter2", "t --client-secret REDACTED --access-token=REDACTED"),
    ("t --max-tokens 5 --token --password -v", "t --max-tokens 5 --token --password -v"),
    ('curl -u "a\\"b:hunter2" http://h', 'curl -u "a\\"b:REDACTED" http://h'),
    ('curl -u bo"b:hunter2" http://h', 'curl -u bo"b:REDACTED" http://h'),
    ("sh -c 'T=1; TOKEN=hunter2'; ls", "sh -c 'T=1; TOKEN=REDACTED'; ls"),
    ("sh -c 'X=1 TOKEN=hunter2' && PASSWORD='hunter2 hunter2' ls", "sh -c 'X=1 TOKEN=REDACTED' && PASSWORD=REDACTED ls"),
    ("curl -u bob:hunter2; ls", "curl -u bob:REDACTED; ls"),
    ("export TOKEN='hunter2;'; ls", "export TOKEN=REDACTED; ls"),
    ('"cmd --password hunter2\'hunter2" next --token hunter2', '"cmd --password REDACTED" next --token REDACTED'),
    ("echo 'a\\' ; TOKEN=hunter2'hunter2 hunter2'", "echo 'a\\' ; TOKEN=REDACTED"),
    ("don't use TOKEN=a'hunter2 hunter2' x", "don't use TOKEN=REDACTED x"),
    ("curl -ubob:hunter2 http://h", "curl -ubob:REDACTED http://h"),
    ("curl -s -sSu 'bob:hunter2' http://h", "curl -s -sSu 'bob:REDACTED' http://h"),
    ("curl --user=bob:hunter2 http://h", "curl --user=bob:REDACTED http://h"),
    ("curl -4u bob:hunter2 http://h", "curl -4u bob:REDACTED http://h"),
    ("curl -s \\\n  -Lu bob:hunter2 http://h", "curl -s \\\n  -Lu bob:REDACTED http://h"),
    ("curl -d " + "x" * 5000 + " -sSu bob:hunter2 http://h", "curl -d " + "x" * 5000 + " -sSu bob:REDACTED http://h"),
    ("docker run -u 1000:1000 img", "docker run -u 1000:1000 img"),
    ("rsync -avu host:/a /b; curl -sS http://h:80/", "rsync -avu host:/a /b; curl -sS http://h:80/"),
    ("-----BEGIN PGP PRIVATE KEY BLOCK-----\nhunter2\n-----END PGP PRIVATE KEY BLOCK-----",
     "-----BEGIN PGP PRIVATE KEY BLOCK-----\nREDACTED\n-----END PGP PRIVATE KEY BLOCK-----"),
])
def test_a_credential_goes_and_the_rest_of_the_command_stays(text, shown):
    for redact in (redact_stored_output, redact_secret_text):
        assert redact(text) == shown
        assert redact(shown) == shown


@pytest.mark.parametrize("text, shown", [
    ('curl -H "Authorization: Bearer hunter2" http://h', 'curl -H "Authorization: REDACTED" http://h'),
    ("curl -H 'X-Api-Key: hunter2' http://h", "curl -H 'X-Api-Key: REDACTED' http://h"),
    ("curl -H 'Authorization: Basic hunter2'; ls", "curl -H 'Authorization: REDACTED'; ls"),
    ('Authorization: Digest username="bob", response="hunter2"\nnext', "Authorization: REDACTED\nnext"),
    ("curl -H 'Authorization: Digest hunter2' http://h", "curl -H 'Authorization: REDACTED' http://h"),
    ('{"password": "hunter2", "b": 1}', '{"password": "REDACTED", "b": 1}'),
])
def test_a_quoted_header_ends_at_its_quote(text, shown):
    assert redact_secret_text(text) == shown
    assert redact_secret_text(shown) == shown


@pytest.mark.parametrize("word", [
    "'bob:hunter2'hunter2", "'bob:hunter2'\"hunter2 hunter2\"", "'b'ob:hunter2", '"bob:hunter2"\\ hunter2', "'bob:hunter2",
])
def test_no_part_of_a_joined_password_stays(word):
    for redact in (redact_stored_output, redact_secret_text):
        assert "hunter2" not in redact(f"curl -u {word}")
    if "bob" in word:
        assert "hunter2" not in redact_secret_text(f"curl -H {word.replace('bob', 'token')}")


def test_the_saved_copy_keeps_source_code_and_hides_an_env_file(tmp_path):
    session = types.SimpleNamespace(state_dir=str(tmp_path))
    code = "password = get_password()\n"
    _recoverable_command_output(session, code + "DB_PASSWORD=hunter2\nurl http://u:hunter2@h/\n" + "x\n" * 30000)
    [saved] = [p.read_text(encoding="utf-8") for p in tmp_path.rglob("*") if p.is_file() and p.stat().st_size >= 60000]
    assert code in saved and "hunter2" not in saved


def test_command_output_keeps_source_code():
    code = "password = get_password()\nif token == other:\nclass='sk-folding-cube-loader'\nbearer {token}\n"
    assert _recoverable_command_output(types.SimpleNamespace(), code)[0] == code
    assert _bound_or_spill_output(types.SimpleNamespace(), "j", code)[0] == code


# -- network ------------------------------------------------------------------

def test_old_models_are_a_stopgap(monkeypatch, tmp_path):
    monkeypatch.setattr(mf, "_cache_path", lambda: str(tmp_path / "models.json"))
    for name in ("_MEM", "_RECORD_MEM", "_MEM_AT", "_FAILED_AT", "_LAST_ERROR"):
        monkeypatch.setattr(mf, name, {})
    monkeypatch.setenv("PMHARNESS_LIVE_MODELS", "1")
    provider = types.SimpleNamespace(name="openrouter", api_mode="")
    mf._write_cache({"openrouter": {"fetched_at": 0, "models": [{"id": "a/old", "source": "live"}]}})
    calls = []
    replies = [[], [{"id": "a/new"}]]
    monkeypatch.setattr(mf, "_fetch_provider_models", lambda *_: calls.append(1) or replies[len(calls) - 1])
    clock = [1_000_000.0]
    monkeypatch.setattr(mf.time, "monotonic", lambda: clock[0])
    ids = lambda: [r["id"] for r in mf.fetch_model_records(provider, "k")]
    assert ids() == ["a/old"]
    clock[0] += 100
    assert (ids(), len(calls)) == (["a/old"], 1)
    clock[0] += 300
    assert (ids(), len(calls)) == (["a/new"], 2)


def test_a_fresh_list_from_the_disk_is_live(monkeypatch, tmp_path):
    monkeypatch.setattr(mf, "_cache_path", lambda: str(tmp_path / "models.json"))
    for name in ("_MEM", "_RECORD_MEM", "_MEM_AT", "_FAILED_AT", "_LAST_ERROR"):
        monkeypatch.setattr(mf, name, {})
    monkeypatch.setenv("PMHARNESS_LIVE_MODELS", "1")
    mf._write_cache({"openrouter": {"fetched_at": mf.time.time(), "models": [{"id": "a/b", "source": "live"}]}})
    [record] = mf.fetch_model_records(types.SimpleNamespace(name="openrouter", api_mode=""), "k")
    assert (record["source"], mf.fetch_status("openrouter")["status"]) == ("live", "available")


def test_error_body_has_a_limit(monkeypatch):
    monkeypatch.setattr(http_pool, "_ERROR_BODY_BYTES", 1000)
    assert len(http_pool._read_error_body(io.BytesIO(b"x" * 5000), None, 1)) == 1000


def test_ipv4_address_in_ipv6_form():
    assert _ip_kind("::ffff:169.254.169.254") == "metadata"
    assert _ip_kind("::ffff:100.100.100.200") == "metadata"
    assert _ip_kind("2002:a9fe:a9fe::") == "metadata"
    assert _ip_kind("64:ff9b::a9fe:a9fe") == "metadata"
    assert _ip_kind("::ffff:100.64.0.1") == "lan"
    for old_form in ("2852039166", "0xa9fea9fe", "169.254.43518"):
        assert _ip_kind(old_form) == "metadata" and _is_metadata_host(old_form)
    assert _ip_kind("127.1") == "loopback"
    assert _ip_kind("1.example") == "name"
    assert _ip_kind("2002:808:808::") == "public"
    assert _ip_kind("::ffff:8.8.8.8") == "public"


def test_a_url_in_angle_brackets_keeps_its_end():
    assert redact_secret_text("see <https://h/?a=1&token=hunter2> now") == "see <https://h/?a=1&token=REDACTED> now"


@pytest.mark.parametrize("quote", ["'", '"'])
def test_random_commands_in_a_quoted_script_keep_their_quotes(quote):
    rng = random.Random(741)
    other = "'" if quote == '"' else '"'
    parts = ["PW", "PWx", f"{other}PW PW{other}", f"{other}PW{other}"]
    heads = ["TOKEN=", "curl -u bob:", "mysql --password ", "curl -sSu bob:", "x --token=", "x --client-secret ", "x --api-key="]
    for _ in range(2000):
        inner = shown_inner = "X=1"
        for _ in range(rng.randint(1, 3)):
            start = rng.choice(["; ", " && ", " ", " | "]) + rng.choice(heads)
            inner += start + "".join(rng.choices(parts, k=rng.randint(1, 3)))
            shown_inner += start + "REDACTED"
        end = rng.choice(["", ";", " x"])
        for redact in (redact_stored_output, redact_secret_text):
            # Only the secrets change.
            assert redact(f"sh -c {quote}{inner}{end}{quote} tail") == f"sh -c {quote}{shown_inner}{end}{quote} tail"
            assert redact(inner + end) == shown_inner + end


def test_random_shell_words_lose_the_whole_password_and_nothing_else():
    # shlex is the reference for where a word ends.
    rng = random.Random(740)
    parts = ["PW", "'PW'", '"PW"', "'PW PW'", '"PW PW"', "\\ ", "PW\\'", '"PW\\" PW"', "'PW:PW'"]
    users = ["bob:", "'bob:'", '"bob:"', ":", "'b'ob:", "b\\ ob:"]
    for _ in range(3000):
        word = rng.choice(users) + "".join(rng.choice(parts) for _ in range(rng.randint(1, 5)))
        if rng.random() < 0.3:
            word = "'bob:PW PW'" + rng.choice(["", "PW", "'PW PW'", '"PW PW"'])
        for before, after in (("curl -u ", " http://h"), ("curl -sSu ", " -L http://h"), ("curl --user=", " http://h")):
            assert len(shlex.split(before + word + after)) == len(shlex.split(before + "x" + after))
            for redact in (redact_stored_output, redact_secret_text):
                shown = redact(before + word + after)
                assert "PW" not in shown, word
                assert shown.startswith(before) and shown.endswith(after), (word, shown)
        for redact in (redact_stored_output, redact_secret_text):
            assert redact("API_TOKEN=" + word.replace("bob:", "PW") + " next") == "API_TOKEN=REDACTED next"
