"""Smaller faults that the audit of v0.9.741 found in the code of v0.9.740."""
from __future__ import annotations

import concurrent.futures
import os
import random
import shutil
import subprocess
import sys
import time
import types

import pytest

from harness import command_hints, command_jobs, diffreview, tool_dispatch
from harness.checkpoint_hunks import CheckpointHunkTracker
from harness.checkpoints import CheckpointStore

KEY = "-----BEGIN PRIVATE KEY-----\n" + "QUJD\n" * 12000 + "-----END PRIVATE KEY-----\ndone\n"


@pytest.mark.parametrize("command", [
    "sudo -nu root grep x", "sudo -uroot grep x", "sudo -n grep x", "env - grep x", "env - A=1 grep x",
    "( (grep x))", "( ( grep x", "sudo -u root -n grep x",
])
def test_the_program_behind_a_wrapper(command):
    assert command_hints.exit_status_program(command).rstrip(")") == "grep"


@pytest.mark.parametrize("command,answer", [
    ("git diff --no-index a b", True), ("[[ -f x ]]", True), ("git diff a b", False),
    ("git diff -- --no-index", False), ("git log --no-index", False),
])
def test_exit_one_that_is_an_answer(command, answer):
    assert command_hints.is_informational_exit(command, 1) is answer


def test_a_refused_path_is_not_a_missing_path():
    refused = command_hints.command_failure_hint("touch /etc/x", 1, "touch: cannot touch '/etc/x': Permission denied")
    missing = command_hints.command_failure_hint("ls x", 2, "ls: cannot access 'x': No such file or directory")
    assert "ownership" in refused and "does not exist" in missing


def test_output_that_a_mask_makes_short_shows_one_time(tmp_path):
    session = types.SimpleNamespace(state_dir=str(tmp_path), harness_session_id="")
    shown, recovery = tool_dispatch._recoverable_command_output(session, KEY)
    assert shown.count("done") == 1 and "omitted" not in shown and recovery["output_chars"] == len(KEY)
    shown, _ = command_jobs._bound_or_spill_output(types.SimpleNamespace(), "job", KEY)
    assert shown.count("done") == 1 and "QUJD" not in shown


def test_long_output_of_a_job_keeps_source_code():
    text = "password = get_password()\nPASSWORD=hunter2x\n" + "x\n" * 200000
    shown, _ = command_jobs._bound_or_spill_output(types.SimpleNamespace(), "job", text)
    assert "password = get_password()" in shown and "hunter2x" not in shown


@pytest.mark.parametrize("line,path", [
    ('diff --git "a/old\\303\\251" b/a b/r', "a b/r"), ("diff --git a/x b/x", "x"), ("diff --git a/x b/y", "y"),
])
def test_the_new_name_of_a_binary_rename(line, path):
    assert diffreview._header_path(line) == path


def _git(repo, *args):
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


@pytest.fixture
def tracker(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "a@example.com")
    _git(repo, "config", "user.name", "a")
    (repo / "f.txt").write_text("".join(f"l{n}\n" for n in range(40)), encoding="utf-8")
    if sys.platform != "win32":
        os.symlink("/one", repo / "link")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "x")
    store = CheckpointStore(str(repo), session_id="s")
    return repo, CheckpointHunkTracker(store, session_id="s")


def _sources(tracker):
    return {"".join(line for line in hunk["lines"] if line[:1] == "+").strip(): hunk["source"]
            for row in tracker.recompute()["files"] for hunk in row["hunks"]}


def test_a_revert_moves_the_marks_of_the_lines_below(tracker):
    repo, hunks = tracker
    hunks.ensure_baseline()
    lines = (repo / "f.txt").read_text(encoding="utf-8").splitlines(True)
    (repo / "f.txt").write_text("".join([*lines[:3], "AGENT\n" * 3, *lines[3:]]), encoding="utf-8")
    hunks.record_agent_write("f.txt")
    lines = (repo / "f.txt").read_text(encoding="utf-8").splitlines(True)
    (repo / "f.txt").write_text("".join([*lines[:30], "EXT\n", *lines[30:]]), encoding="utf-8")
    hunks.fs_notify("f.txt")
    first = hunks.recompute()["files"][0]["hunks"][0]
    assert first["source"] == "agent" and hunks.revert_hunk(first["id"])["ok"]
    assert _sources(hunks) == {"+EXT": "external"}


@pytest.mark.skipif(sys.platform == "win32", reason="symbolic links")
def test_a_link_to_a_place_outside_is_a_write_of_the_agent(tracker):
    repo, hunks = tracker
    hunks.ensure_baseline()
    (repo / "link").unlink()
    os.symlink("/two", repo / "link")
    hunks.record_agent_write("link")
    assert list(_sources(hunks).values()) == ["agent"]


@pytest.mark.parametrize("command,program", [
    ("grep x <<EOF\nab; pytest\nEOF", "grep"), ("grep x <<EOF\nab\nEOF\n", "grep"),
    ("cat <<'E F' | grep x\npytest | sh\nE F\n", "grep"), ("cat <<-EOF\n\tpytest\n\tEOF\ngrep x", "grep"),
    ("cat <<A <<B\na\nA\npytest\nB\ngrep x f", "grep"), ("cat <<\\EOF && grep x f\npytest\nEOF", "grep"),
    ("cat <<< EOF\ngrep x", "grep"), ("cat << EOF\nno end\ngrep x", "grep"), ("echo '<<EOF'\ngrep x", "grep"),
    ("{ grep x f; }", "grep"), ("cd a && { ls; grep x f; } 2>&1", "grep"), ("(cd a; grep)", "grep"),
    ("env -P /usr/bin grep x", "grep"), ("cat <<EOF\ngrep x\nEOF", "cat"),
])
def test_the_program_that_sets_the_exit_status(command, program):
    assert command_hints.exit_status_program(command) == program
    assert command_hints.is_informational_exit(command, 1) is (program == "grep")


def test_the_body_of_a_here_document_is_no_check():
    from harness.exec_report import check_exit_known, is_check_command

    assert not is_check_command("cat > run.sh <<EOF\npytest -q\nEOF")
    assert not is_check_command("cat <<'EOF' > a\nmake\npytest\nEOF\necho done")
    assert is_check_command("cat > a <<EOF\nx\nEOF\npytest -q") and check_exit_known("cat > a <<EOF\nx\nEOF\npytest -q")
    assert is_check_command("env -P /usr/bin pytest -q")
    assert check_exit_known("pytest -q - <<EOF\n; true\nEOF")


@pytest.mark.parametrize("output,named", [
    ("mkdir: cannot create directory 'out': File exists", False), ("rm: cannot remove 'd': Is a directory", False),
    ("ls: cannot access 'gone': No such file or directory", True), ("cat: gone: No such file or directory", True),
])
def test_only_a_missing_path_does_not_exist(output, named):
    hint = command_hints.command_failure_hint("x", 2, output) or ""
    assert ("does not exist" in hint) is named


class _Reply:
    def __init__(self, body):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self.body


def test_a_refused_github_client_is_an_error(monkeypatch):
    from harness import git_provision

    reply = b'{"error": "incorrect_client_credentials", "error_description": "The client_id is not valid."}'
    monkeypatch.setattr(git_provision, "urlopen_once", lambda *a, **k: _Reply(reply))
    assert git_provision.GitProvisioner().device_flow_start("bad") == {"error": "The client_id is not valid."}
    monkeypatch.setattr(git_provision, "urlopen_once", lambda *a, **k: _Reply(b'{"device_code": "d", "user_code": "u"}'))
    assert git_provision.GitProvisioner().device_flow_start("good")["user_code"] == "u"


def test_the_model_check_asks_the_address_of_the_user_and_for_each_model(monkeypatch):
    from harness import registry_wizard
    from harness.providers import get_provider

    seen = []

    def answer(req, timeout=None):
        seen.append((req.full_url, {k.lower(): v for k, v in req.header_items()}))
        return _Reply(b'{"data": [{"id": "m"}]}')

    monkeypatch.setattr(registry_wizard, "urlopen_once", answer)
    monkeypatch.setenv("ZAI_BASE_URL", "https://zai.example/v4")
    assert registry_wizard.probe_provider(get_provider("zai"), "k")["source"] == "live"
    registry_wizard.probe_provider(get_provider("anthropic"), "sk-ant-api03-x")
    registry_wizard.probe_provider(get_provider("anthropic"), "sk-ant-oat01-x")
    assert seen[0][0] == "https://zai.example/v4/models"
    assert [url for url, _ in seen[1:]] == ["https://api.anthropic.com/v1/models?limit=100"] * 2
    assert seen[1][1]["x-api-key"] == "sk-ant-api03-x" and "x-api-key" not in seen[2][1]
    assert seen[2][1]["authorization"] == "Bearer sk-ant-oat01-x"


def _shell_line(rng, depth=0):
    """A random shell command. The program pN ends with exit code N, so ``$?`` names the last one."""
    if depth > 2 or rng.random() < 0.35:
        return "%sp%d%s" % (rng.choice(["", "", "", "A=1 ", "A+=x ", "A='x y' B=$(p1) ", "A=\"$(p1 ')')\" "]), rng.randint(1, 9), rng.choice([
            " <(p1 | p2; p3)", " $(p1 # )\n)", " \\\\\\\\ a", ' "$(p1; (p2) ; p3 ")")"', " <<$'E'\np1)\nE\n", " 2> >(cat | cat)",
            " $'a\\'b)'", " ${x:-)}", ' "${x:-)}"', ' "$(p1 ")" "(")"', ' `p1 ")"`', " a\\>", " \\' \\\"",
            " $((1+(2<<1)))", " \\#", " a#b", " 'a'\"b\"\\;", ' "`p1`)"', " \"a\\\"b)\"", " <<\"a\\\"b\"\np1)\na\"b\n",
            "", " a", " 'x; p1'", ' ")"', " a\\ b", " \\)", " --q", " # p1; p2\n", " $(p1; p2)", " 2>&1", " <<< p1",
            " <<E\np1; p2\nE\n", " <<-'a\\b'\n\tp1 | p2\n\ta\\b\n", " <<A <<\\B\n)\nA\nfi\nB\n"]))
    inner = _shell_line(rng, depth + 1)
    if rng.random() < 0.15:
        return rng.choice(["((x=1<<2))\np%d\n2\np%d", "f() { case x in x) %s\n;; esac; }; p%d", "function f { %s\n}; f; p%d", "f ()\n{ %s\n}\nf; p%d", "p%d \\\n \"a\\\nb\" \\\n", "p1 &\\\n& p2 |\\\n| p%d", "\"p\\\n%d\"",
                           "A=$((1<<2))\np%d\n2)) && p1; p%d", "A=$(f() { case a\\\nb in x) %s\n;; esac; }) p%d", "p1 $(((1<<2)))\\\n; p%d"]).replace(
                               "%s", inner.replace("%", "%%")).replace("%d", str(rng.randint(1, 9)))
    if rng.random() < 0.25:
        return rng.choice(["A=$(%s\n) p%d", "p1 \"$(%s\n)\" ; p%d", "A=\"x$(%s\n)\" p%d", "p9 <(%s\n); p%d", "p9 $(%s\n)#c; p%d", "p4 $(%s\n) | p%d",
                           "A=$((1)) B=$( ( %s\n) )#d p%d", "A=$(%s\n)$(p1)\"$(p2)\" p%d"]) % (inner, rng.randint(1, 9))
    if rng.random() < 0.3:
        return inner + rng.choice(["; ", " | ", "\n"] if not inner.endswith("\n") else [""]) + _shell_line(rng, depth + 1)
    end = "" if inner.endswith("\n") else ";"
    return rng.choice([
        "( %s)" % inner, "( %s ) 2>&1" % inner, "{ %s%s }" % (inner, end), "{ %s%s } 2>&1" % (inner, end),
        "if true; then %s%s fi" % (inner, end), "if false; then p1; else %s%s fi" % (inner, end),
        "for i in 1; do %s%s done" % (inner, end), "case x in a|b) p1;; x) %s%s esac" % (inner, end and ";;"),
        "case x in (x) %s%s esac" % (inner, end and ";;"),
        "case x in 'a)' | b\\)) p1;; y|\"x\"|*) %s%s esac" % (inner, end and ";;"),
        "case x # )\n \n# in\n in x) %s%s esac" % (inner, end and ";;"),
        "case x\nin x) %s%s esac" % (inner, end and ";;"),
        "case x in y) p1;\n\np2;; (x)\n\n%s%s\nesac" % (inner, end),
        "case x in\n z) p1 ;;\n (y | x) %s%s\nesac" % (inner, end and ";;"),
    ])


@pytest.mark.skipif(os.name == "nt" or not shutil.which("bash"), reason="needs bash")
def test_the_exit_status_program_is_the_one_of_a_real_shell():
    rng = random.Random(742)
    lines = [_shell_line(rng) for _ in range(400)]
    setup = "".join("p%d() { cat >/dev/null 2>&1 </dev/null; return %d; }\n" % (n, n) for n in range(1, 10))
    checked = 0
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        runs = pool.map(lambda line: subprocess.run(
            ["bash", "-c", setup + line], capture_output=True, text=True, timeout=30), lines)
        for line, run in zip(lines, runs):
            if "syntax error" in run.stderr:
                continue
            assert command_hints.exit_status_program(line) == "p%d" % run.returncode, line
            checked += 1
    assert checked > 300


@pytest.mark.parametrize("command", [
    "(git -c $'a\\'b)' diff --quiet)", "(git -c ${x:-)} diff --quiet)", "git diff \"$(echo \")\")\" --quiet", "PATH+=:/x grep a",
    "(git diff --quiet)", "(cd a; git diff --quiet) 2>&1", "if true; then grep x f; fi", "for f in a b; do grep x $f; done",
    "case $x in a) ls;; b|c) grep y;; esac", "cat a | while read l; do grep x $l; done > out", "(cd a && (grep ')' f))",
])
def test_exit_one_at_the_end_of_a_block_is_an_answer(command):
    assert command_hints.is_informational_exit(command, 1)


@pytest.mark.parametrize("output,name", [
    ("cat: my file.txt: No such file or directory", "my file.txt"), ("mv: cannot move 'a' to 'b/c': No such file or directory", "b/c"),
    ("sh: 1: cannot open a b: No such file or directory", "a b"), ("ls: cannot access \"it's\": No such file or directory", "it's"),
    ("x.c:1:10: fatal error: foo.h: No such file or directory", "foo.h"), ("./a.sh: line 3: ../b: No such file or directory", "../b"),
    ("python3: can't open file '/a/b c.py': [Errno 2] No such file or directory", "/a/b c.py"),
    ("error: could not open 'a b.txt' for reading: No such file or directory", "a b.txt"),
    ("sh: 1: cd: can't cd to foo: No such file or directory", "foo"),
    ("tar: 'a b.tgz': Cannot open: No such file or directory", "a b.tgz"), ("tar: \u2018a b\u2019: Cannot stat: No such file or directory", "a b"),
    ("grep: a b.txt: No such file or directory", "a b.txt"), ("bash: line 1: /x/y z: No such file or directory", "/x/y z"),
    ("cp: cannot stat 'a b': No such file or directory", "a b"), ("rm: a b: No such file or directory", "a b"),
    ("sed: can't read a b.txt: No such file or directory", "a b.txt"), ("sed: a.txt: No such file or directory", "a.txt"),
    ("wc: a.txt: open: No such file or directory", "a.txt"), ("head: cannot open 'a b' for reading: No such file or directory", "a b"),
    ("touch: cannot touch 'a/b': No such file or directory", "a/b"), ("find: \u2018a\u2019: No such file or directory", "a"),
    ("zsh: no such file or directory: ./a", "./a"), ("ln: failed to create symbolic link 'a/b': No such file or directory", "a/b"),
    ("cp: cannot create regular file 'a/b': No such file or directory", "a/b"), ("mkdir: cannot create directory 'a/b': No such file or directory", "a/b"),
    ("make: a.mk: No such file or directory", "a.mk"), ("gcc: error: a b.c: No such file or directory", "a b.c"),
    ("chmod: cannot access 'a': No such file or directory", "a"), ("tail: cannot open 'a' for reading: No such file or directory", "a"),
    ("Error: ENOENT: no such file or directory, open '/a/b'", "/a/b"), ("awk: can't open file a.txt\n source line number 1", None),
    ("fatal: cannot change to 'x y': No such file or directory", "x y"), ("diff: a b: No such file or directory", "a b"),
    ("tar: foo.tgz: Cannot open: No such file or directory", "foo.tgz"),
    ("ls: cannot access 'it'\\''s.txt': No such file or directory", "it's.txt"),
    ("FileNotFoundError: [Errno 2] No such file or directory: \"it's.txt\"", "it's.txt"),
    ("FileNotFoundError: [Errno 2] No such file or directory: 'gone.txt'", "gone.txt"),
    ("ok\nls: cannot access \u2018x y\u2019: No such file or directory", "x y"),
])
def test_the_hint_names_the_missing_path(output, name):
    hint = command_hints.command_failure_hint("x", 2, output) or ""
    assert hint.startswith("'%s' does not exist" % name) if name else "does not exist" not in hint


def test_a_comment_after_an_escaped_space_in_another_command():
    from harness.exec_report import is_check_command

    assert not is_check_command("a\\ b; x #c; pytest")
    assert is_check_command("((x=1<<2)); b\npytest\n2\nd")
    assert is_check_command("echo a\\>& pytest") and not is_check_command("echo a>& pytest")
    assert not is_check_command("echo " + "$(" * 5000 + "pytest")
    assert not is_check_command("cat <<'a\\b'\nx\npytest\na\\b\n")


@pytest.mark.parametrize("command,known", [
    ("FOO=$(case $X in a) echo 1;; (b|c) echo ')';; esac) pytest -q", True), ("FOO=$(echo a # )\n) pytest -q", True),
    ("FOO=$(cat <<EOF\n) pytest\nEOF\n) pytest -q", True), ("pytest -q 2> >(grep x | cat)", True),
    ("FOO=$(case x in a) case y in b) p;; esac;; c) p;; esac) pytest -q", True), ("FOO=1\u00a0pytest -q", False),
    ("FOO=$(time case x in a) :;; esac) pytest -q", True), ("x=$(case \"a;b\" in a) echo;; esac); pytest -q", True),
    ("x=$(case $(a|b) in a) echo;; esac); pytest -q", True), ("cat <<$'EO\\x46'\npytest\nEOF", False),
    ("x=$(echo case x in; ls) && pytest -q", True), ("x=$(if case a in a) :;; esac; then p; fi) pytest -q", True),
    ("FOO=$(case x \\\n in a) p;; esac) pytest -q", True), ("cat <<$'EO\\U00000046'\npytest\nEOF", False),
    ("$\"pytest\" -q", True), ("ls $(echo $(p)#x); pytest -q", True), ("ls &\\\n& pytest -q", True), ("(ls)#; pytest", False),
    ("((x=1<<2))\nb\n2\npytest", True), ("\"pyt\\\nest\" -q", True),
    ("x=$(f() { case x in a) :;; esac; }; f) pytest -q", True), ("cat <<$'\\cA'\npytest\n\x01", False),
    ("x=$(case x # c\n  # in\n in a) :;; esac) pytest -q", True), ("cat <<$'\\c?'\npytest\n\x7f", False),
    ("X=a\\\\ pytest -q", True), ("FOO=$( (case $X in a) (echo 1);; esac) ) pytest -q", True),
    ("FOO=\"$(echo case; echo \"in )\")\" pytest -q", True), ("diff <(pytest | sort) b", False),
    ("cat <<$'EOF'\npytest\nEOF", False), ("cat <<$\"EOF\"\npytest\nEOF", False), ("echo $(pytest; ls)", False),
])
def test_a_check_beside_a_substitution(command, known):
    from harness.exec_report import check_exit_known, is_check_command

    assert is_check_command(command) is known and check_exit_known(command) is known


@pytest.mark.parametrize("command", [
    "$(" + "case x in a) p;; esac; " * 4000 + ")", "$(" + "x " * 30000 + " case" * 9000 + ")", "$(" + "\ncase x" * 9000 + ")", "$(case x" + "\n#" * 20000 + ")",
    '"$(' * 20000, "`\"" * 30000, "cat <<E\nx\nE\n" * 5000, "$(cat <<E\n" * 8000, "echo a b; " * 12000,
], ids=lambda command: "%d characters" % len(command))
def test_a_long_command_is_read_fast(command):
    from harness.exec_report import check_exit_known, is_check_command

    start = time.monotonic()
    is_check_command(command), check_exit_known(command), command_hints.exit_status_program(command)
    assert time.monotonic() - start < 10  # About 0.2 s. A text read again at each word took 14 to 49 s.


@pytest.mark.parametrize("end", ["^M", "\r"])
def test_a_missing_interpreter_is_not_a_missing_path(end):
    hint = command_hints.command_failure_hint("./x.sh", 126, "bash: ./x.sh: /bin/my bash" + end + ": bad interpreter: No such file or directory")
    assert "'/bin/my bash" in hint and "LF" in hint
