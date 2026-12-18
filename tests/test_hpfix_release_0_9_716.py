"""Faults that the v0.9.716 release audit confirmed in the process view work.

Each test fails on the code before the fix.
"""
from __future__ import annotations

import sys
import threading
import time
from types import SimpleNamespace

import pytest

import harness.command_policy as cp
from harness import command_live
from harness.api.redaction import redact_secret_text
from harness.command_jobs import COMMAND_JOB_KIND, backgrounded_receipt
from harness.command_live import LiveCommand
from harness.command_preflight import unbounded_scan_reason


@pytest.fixture(autouse=True)
def _clean_registry():
    command_live.clear_for_tests()
    yield
    command_live.clear_for_tests()


def _live(job_id, **kw):
    args = dict(
        session_id="s1", action_id="a-" + job_id, command_preview="echo", cwd="/tmp",
        mode=command_live.FOREGROUND, cancel_event=threading.Event(), timeout=None,
    )
    args.update(kw)
    return command_live.register(LiveCommand(job_id, **args))


def test_the_prune_keeps_the_commands_that_finished_last(monkeypatch):
    monkeypatch.setattr(command_live, "RECENT_LIMIT", 2)
    first = _live("long")  # starts first, finishes last
    time.sleep(0.01)
    quick = [_live(f"q{i}") for i in range(3)]
    for q in quick:
        q.finish("completed", 0)
    first.finish("completed", 0)
    assert command_live.get("long") is not None
    assert command_live.get("q0") is None


def test_elapsed_does_not_follow_a_wall_clock_step(monkeypatch):
    live = _live("c")
    time.sleep(0.05)
    real = time.time
    # The wall clock steps back one hour while the command runs.
    monkeypatch.setattr(command_live.time, "time", lambda: real() - 3600.0)
    live.finish("completed", 0)
    assert 0.04 <= live.summary()["elapsed_s"] < 60.0


def test_a_move_after_detach_does_not_register_the_ended_process(monkeypatch):
    seen = []
    monkeypatch.setattr(cp, "register_owned_command_proc", lambda ev, proc: seen.append((ev, proc)))
    monkeypatch.setattr(cp, "unregister_owned_command_proc", lambda ev, proc: None)
    owner = threading.Event()
    live = _live("d", background_owner=owner, background_timeout=900.0)
    proc = SimpleNamespace(pid=4242)
    live.attach_proc(proc)
    live.detach_proc(proc)
    assert live.request_background()
    assert all(ev is not owner for ev, _ in seen)


@pytest.mark.parametrize(
    "fg, bg, want",
    [(3600.0, 900.0, 3600.0), (120.0, 900.0, 900.0), (None, 900.0, None), (3600.0, None, None)],
)
def test_a_move_never_cuts_the_time_limit(fg, bg, want):
    live = _live("t", timeout=fg, background_owner=threading.Event(), background_timeout=bg)
    assert live.request_background()
    assert live.timeout() == want


def test_a_receipt_for_a_job_that_already_ended_keeps_its_end():
    row = {"id": "j1", "status": "timeout", "exit_code": 124, "job_kind": COMMAND_JOB_KIND}
    session = SimpleNamespace(get_local_job=lambda jid: dict(row) if jid == "j1" else None)
    receipt = backgrounded_receipt(session, "j1")
    assert receipt["status"] == "timeout"
    assert receipt["moved_to_background"] is True


def test_a_running_job_receipt_says_running():
    row = {"id": "j2", "status": "running", "job_kind": COMMAND_JOB_KIND}
    session = SimpleNamespace(get_local_job=lambda jid: dict(row))
    assert backgrounded_receipt(session, "j2")["status"] == "running"


@pytest.mark.parametrize(
    "text",
    [
        'curl -H "Authorization: Bearer abc123secret" http://x',
        "curl -H 'authorization: basic dXNlcjpwYXNz' http://x",
        "token: Bearer abc123secret",
    ],
)
def test_an_auth_header_value_loses_the_token_too(text):
    out = redact_secret_text(text)
    assert "abc123secret" not in out and "dXNlcjpwYXNz" not in out
    assert "REDACTED" in out


def test_the_output_cap_counts_bytes(monkeypatch):
    monkeypatch.setattr(cp, "MAX_CAPTURED_OUTPUT", 2048)
    # 1000 four-byte characters: 4000 bytes, over the 2048-byte cap.
    body = "import sys;sys.stdout.buffer.write(('\\U0001F600' * 1000).encode());sys.stdout.flush()"
    out, _code, status = cp.run_cancellable(f'"{sys.executable}" -c "{body}"', timeout=10)
    assert status == "truncated"
    kept = out.split("\n\n[output truncated")[0]
    assert len(kept.encode("utf-8")) <= 2048


@pytest.mark.parametrize(
    "command", ["cd /tmp; grep -r x ~", "cd x&&grep -r x ~", "ls|grep -r x ~"],
)
def test_a_scan_after_a_glued_separator_is_seen(command):
    assert unbounded_scan_reason(command)


@pytest.mark.parametrize("command", ["grep -rn foo src", 'echo "a;b"', "find . -name '*.py' | head"])
def test_a_scoped_command_is_not_a_scan(command):
    assert unbounded_scan_reason(command) is None


@pytest.mark.parametrize(
    "command",
    ["cd x\ngrep -r y ~", "sudo -n grep -r x /", "sudo -u root grep -r x /", "nice -n 5 find /"],
)
def test_a_scan_after_a_newline_or_wrapper_options_is_seen(command):
    assert unbounded_scan_reason(command)


def test_a_quoted_newline_is_not_a_separator():
    assert unbounded_scan_reason('echo "a\nb" && ls') is None


@pytest.mark.parametrize(
    "command",
    [
        'grep -r ";" ~',
        'grep -r "|" ~',
        "(grep -r x ~)",
        "echo $(grep -r x ~)",
        "sudo --user root grep -r x ~",
        "sudo FOO=1 grep -r x ~",
    ],
)
def test_quotes_subshells_and_wrapper_forms_do_not_hide_a_scan(command):
    assert unbounded_scan_reason(command)


@pytest.mark.parametrize("command", ['grep -rn "/Users" src', "grep -r / src", 'rg "~" src'])
def test_a_search_pattern_is_not_a_scan_target(command):
    assert unbounded_scan_reason(command) is None


@pytest.mark.parametrize(
    "command",
    [
        "ack -r foo ~",
        "ag -r foo ~",
        'grep -r x "\\\n~"',
        'echo ">"& grep -r x ~',
        "sudo -R /jail grep -r x /",
        "env -P /usr/bin grep -r x /",
        "rg --files ~",
    ],
)
def test_round_three_scans_are_seen(command):
    assert unbounded_scan_reason(command)


@pytest.mark.parametrize(
    "command",
    ["grep -rnA 3 / src", "true # ; grep -r x ~", "tree -L2 ~", "rg -d2 foo ~"],
)
def test_round_three_scoped_commands_are_not_scans(command):
    assert unbounded_scan_reason(command) is None


@pytest.mark.parametrize("command", ["grep &>/dev/null -r x ~", "grep >|out -r x ~"])
def test_round_four_redirections_do_not_split_a_command(command):
    assert unbounded_scan_reason(command)


@pytest.mark.parametrize("command", ["ag -f / src", "tree -aL 2 /", "rg -Hd1 pattern /"])
def test_round_four_scoped_commands_are_not_scans(command):
    assert unbounded_scan_reason(command) is None


def test_round_five_an_attached_value_is_not_a_depth_bound():
    assert unbounded_scan_reason("rg -tdocs foo /")


@pytest.mark.parametrize(
    "command", ["grep -r --binary-files text ~ notes.txt", "rg --maxdepth 2 foo /"],
)
def test_round_five_scoped_commands_are_not_scans(command):
    assert unbounded_scan_reason(command) is None


@pytest.mark.parametrize("command", ["ag --depth 2 pattern ~", "ag --depth=2 pattern ~"])
def test_round_six_ag_depth_is_a_bound(command):
    assert unbounded_scan_reason(command) is None


def test_round_seven_an_operand_after_double_dash_is_not_an_option():
    assert unbounded_scan_reason("rg -- -debug ~")


@pytest.mark.parametrize("command", ["find /Volumes/ -name x", "grep -r foo /System/"])
def test_round_eight_a_root_with_a_trailing_slash_is_a_root(command):
    assert unbounded_scan_reason(command)


@pytest.mark.parametrize("command", ["grep -r foo ~//", "grep -r foo $HOME//"])
def test_round_nine_home_with_extra_slashes_is_home(command):
    assert unbounded_scan_reason(command)


@pytest.mark.parametrize(
    "command", ["find c:\\\\ -name x", "find c:/ -name x", "grep -r foo ~/.", "grep -r foo ~/.."],
)
def test_round_ten_root_spellings_are_roots(command):
    assert unbounded_scan_reason(command)


def test_round_ten_a_folder_below_home_is_not_a_root():
    assert unbounded_scan_reason("grep -r foo ~/src/..//src") is None


@pytest.mark.parametrize("command", ["grep -r x 'C:\\..'", "grep -r x C:/Users/../.."])
def test_round_eleven_dotdot_above_a_drive_root_is_the_root(command):
    assert unbounded_scan_reason(command)


def test_round_eleven_the_bound_check_reads_no_operand_as_an_option():
    from harness.command_preflight import _is_recursive, _scan_is_bounded

    assert _scan_is_bounded("rg", ["--", "-debug", "~"]) is False
    assert _is_recursive("grep", ["--", "-r", "x"]) is False


@pytest.mark.parametrize(
    "command",
    [
        "if true; then grep -r x ~; fi",
        "for d in a; do grep -r x /; done",
        "{ grep -r x ~; }",
        "grep -r foo ~>out.txt",
    ],
)
def test_round_thirteen_keywords_and_glued_redirections_do_not_hide_a_scan(command):
    assert unbounded_scan_reason(command)


@pytest.mark.parametrize("command", ["grep -error ~", "ls -IR ~", "rg -e -- -d 2 ~"])
def test_round_thirteen_an_option_value_is_not_an_option(command):
    assert unbounded_scan_reason(command) is None


@pytest.mark.parametrize(
    "command",
    [
        "find / -name -maxdepth",
        'grep -r "1">o ~',
        "sudo -Eu root grep -r foo ~",
        "ls --color -R /",
        "grep -d recurse x ~",
        "grep --directories=recurse x ~",
    ],
)
def test_round_fourteen_scans_are_seen(command):
    assert unbounded_scan_reason(command)


@pytest.mark.parametrize("command", ["fd ~", "fd --exact-depth 2 x ~", "find . -name / -print"])
def test_round_fourteen_scoped_commands_are_not_scans(command):
    assert unbounded_scan_reason(command) is None


@pytest.mark.parametrize(
    "command",
    [
        "find -L / -name x",
        "fd foo --search-path /",
        "fd . / -x ls -d",
        "grep -r 2&>/dev/null ~",
        "grep --recursiv foo /",
    ],
)
def test_round_fifteen_scans_are_seen(command):
    assert unbounded_scan_reason(command)


def test_round_fifteen_find_global_options_keep_a_scoped_path():
    assert unbounded_scan_reason("find -L . -name x") is None


@pytest.mark.parametrize("command", ["fd -tx . /", "grep --dir=recurse x ~"])
def test_round_sixteen_scans_are_seen(command):
    assert unbounded_scan_reason(command)


@pytest.mark.parametrize(
    "command", ["grep -r foo '~'", "grep -r foo \\~", "ls -Rd ~", "ls --dereference ~"],
)
def test_round_sixteen_scoped_commands_are_not_refused(command):
    assert unbounded_scan_reason(command) is None


@pytest.mark.parametrize(
    "command",
    [
        'grep -r x "\\$HOME"',
        'grep -r x ""~',
        "rg --engine pcre2 ~",
        "grep -r -d skip x ~",
    ],
)
def test_round_seventeen_scoped_commands_are_not_refused(command):
    assert unbounded_scan_reason(command) is None


def test_round_seventeen_a_later_r_still_recurses():
    assert unbounded_scan_reason("grep -d skip -r x ~")


@pytest.mark.parametrize("command", ["ag --file-search-regex py ~", "ls --recursive -d ~"])
def test_round_eighteen_scoped_commands_are_not_refused(command):
    assert unbounded_scan_reason(command) is None


def test_round_eighteen_grep_reads_an_abbreviated_long_option_value():
    assert unbounded_scan_reason("grep --dir recurse x ~")


def test_round_nineteen_grep_binary_is_not_binary_files():
    assert unbounded_scan_reason("grep -r --binary pat /")


def test_round_twenty_an_exact_long_option_is_not_a_prefix():
    from harness.command_preflight import _long_prefix

    assert not _long_prefix("--dereference", "--dereference-recursive", 5)
    assert _long_prefix("--derefer", "--dereference-recursive", 5)


@pytest.mark.parametrize("home", ["C:\\Users\\runneradmin", "/home/runner", "/Users/me"])
def test_the_folder_of_all_homes_is_a_root_on_each_platform(monkeypatch, home):
    # Regression: on Windows ~/.. is C:\Users, which was not in the root list.
    monkeypatch.setattr("os.path.expanduser", lambda p: home if p == "~" else p)
    assert unbounded_scan_reason("grep -r foo ~/..")
    assert unbounded_scan_reason("grep -r foo ~/src") is None
