"""Faults that the v0.9.740 release audit found."""
from __future__ import annotations

import subprocess
import types

import pytest

from harness import model_fetch as mf
from harness.api.redaction import redact_key_shapes, redact_secret_text, redact_stored_output
from harness.checkpoints import CheckpointStore
from harness.command_hints import command_failure_hint, is_informational_exit
from harness.command_jobs import _bound_or_spill_output
from harness.diffreview import parse_unified_diff
from harness.local_models import _ip_kind, _is_metadata_host
from harness.tool_dispatch import _recoverable_command_output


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



def test_revert_keeps_line_ends_and_bytes(repo):
    before = (repo / "crlf.txt").read_bytes()
    tracker = _tracker(repo)
    (repo / "crlf.txt").write_bytes(before.replace(b"b\r\n", b"B\r\n"))
    [hunk] = _hunks(tracker)["crlf.txt"]
    assert tracker.revert_hunk(hunk["id"])["ok"]
    assert (repo / "crlf.txt").read_bytes() == before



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


# -- command output -----------------------------------------------------------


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



def test_the_saved_copy_keeps_source_code_and_hides_an_env_file(tmp_path):
    session = types.SimpleNamespace(state_dir=str(tmp_path))
    code = "password = get_password()\n"
    _recoverable_command_output(session, code + "DB_PASSWORD=hunter2\nurl http://u:hunter2@h/\n" + "x\n" * 30000)
    [saved] = [p.read_text(encoding="utf-8") for p in tmp_path.rglob("*") if p.is_file() and p.stat().st_size >= 60000]
    assert code in saved and "hunter2" not in saved



# -- network ------------------------------------------------------------------


def test_a_fresh_list_from_the_disk_is_live(monkeypatch, tmp_path):
    monkeypatch.setattr(mf, "_cache_path", lambda: str(tmp_path / "models.json"))
    for name in ("_MEM", "_RECORD_MEM", "_MEM_AT", "_FAILED_AT", "_LAST_ERROR"):
        monkeypatch.setattr(mf, name, {})
    monkeypatch.setenv("PMHARNESS_LIVE_MODELS", "1")
    mf._write_cache({"openrouter": {"fetched_at": mf.time.time(), "models": [{"id": "a/b", "source": "live"}]}})
    [record] = mf.fetch_model_records(types.SimpleNamespace(name="openrouter", api_mode=""), "k")
    assert (record["source"], mf.fetch_status("openrouter")["status"]) == ("live", "available")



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
