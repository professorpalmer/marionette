from __future__ import annotations

"""Third round of the turns group: the exploration guards and the label of a browser card."""

import pytest

from harness import pilot_guards as guards
from harness.pilot import PilotAction
from harness.send_loop_phases import action_display_goal


@pytest.mark.parametrize("command", [
    "ls docs && cat pbcopy.md", "ls && python clip.py", "ls | sort > xsel", "ls && cat clip",
    'ls "$(dirname pbcopy.md)"', "ls && sudo cat pbcopy.md", "ls && bash -c 'cat pbcopy.md'",
])
def test_a_clipboard_word_in_an_argument_is_no_handoff(command):
    assert guards.is_local_handoff_command(command) is False
    assert guards.is_exploration_command(command) is True


@pytest.mark.parametrize("command", [
    "ls && pbpaste>/tmp/a.txt", "ls | sudo -u bob xclip -i", "ls | env A=1 pbcopy", "ls | timeout 5 wl-copy",
    "ls | bash -c 'cat | pbcopy'", "ls | cmd /c clip", 'ls | "/usr/bin/pbcopy"', "ls | CLIP.EXE",
    'echo "$(echo $(pbpaste))"', "ls | while read f; do pbcopy < $f; done", "ls | pb\\\ncopy",
    'powershell -NoProfile -Command "Get-Clipboard | sls x"', "ls\r\nC:\\Windows\\clip.exe < a.txt",
])
def test_a_clipboard_command_stays_a_handoff(command):
    assert guards.is_local_handoff_command(command) is True
    assert guards.is_exploration_command(command) is False


@pytest.mark.parametrize("command,explores", [
    ("git -C repo grep foo", True), ("git --no-pager grep foo", True),
    ("git -c a.b=c --git-dir=/x/.git grep foo", True), ("git --git-dir /x/.git -C A=b grep foo", True),
    ('git -C "a b" "grep" foo', True), ("git -C grep status", False),
    ("git --no-pager log --grep foo", False), ("git -C", False), ("git", False),
])
def test_git_grep_after_global_options_is_exploration(command, explores):
    assert guards.is_exploration_command(command) is explores


@pytest.mark.parametrize("command", ['"ls" -la', "'rg' foo", 'A=1 "ls" -la'])
def test_a_quoted_command_name_is_exploration(command):
    assert guards.is_exploration_command(command) is True


@pytest.mark.parametrize("words,tokens", [
    (['"/usr/bin/grep"', "foo"], ["grep", "foo"]), (['"/usr/bin"/grep', "foo"], ["grep", "foo"]),
    (['"C:\\Program Files\\Git\\bin\\grep.exe"', "foo"], ["grep", "foo"]), (['""'], [""]), ([], []),
])
def test_the_tokens_of_a_command_have_no_quotes_and_no_folder(words, tokens):
    assert guards._leading_command_tokens(words) == tokens


@pytest.mark.parametrize("kind,arguments,label", [
    ("browser_navigate", {"url": "https://x/?token=secret"}, "https://x/?token=REDACTED"),
    ("browser_auth_handoff", {"url": "https://me:secret@x/"}, "https://me:REDACTED@x/"),
    ("browser_click", {"ref": "e1"}, "e1"),
    ("browser_back", {}, "browser_back"),
])
def test_the_label_of_a_browser_card_shows_no_secret(kind, arguments, label):
    assert action_display_goal(PilotAction(kind=kind, arguments=arguments)) == label


def test_the_label_of_a_pdf_shows_no_secret():
    act = PilotAction(kind="read_pdf", url="HTTPS://x/a.pdf?token=secret")
    assert "secret" not in action_display_goal(act)


def test_the_cache_reads_of_workers_are_not_priced_as_pilot_cache_reads():
    from types import SimpleNamespace

    from harness.server import _session_cost_split

    pilot = SimpleNamespace(_tokens_in=2_000_000, _tokens_cached=900_000,
                            _worker_tokens_in=1_000_000, _worker_tokens_cached=900_000)
    assert _session_cost_split(pilot, 10.0, 0.0) == pytest.approx(10.0)
