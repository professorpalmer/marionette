"""Faults that the fourth audit of v0.9.743 found."""
from __future__ import annotations

import os
import pytest

from harness import pilot_guards as guards
from harness.command_store import _load_dir
from harness.pilot import PilotAction
from harness.rule_store import Rule, RuleStore
from harness.send_loop_phases import action_display_goal
from harness.url_safety import sanitize_url_for_display
from harness.web_tools import HTMLToTextParser, github_fetch_candidates


def test_a_form_feed_does_not_end_the_description(tmp_path):
    (tmp_path / "a.md").write_text("description: one\ftwo\u2028three\nbody\n", encoding="utf-8")
    [template] = _load_dir(tmp_path, "user")
    assert template.description == "one\ftwo\u2028three"
    assert template.body == "body"


@pytest.mark.parametrize("command", [
    ">clip ls", "> clip ls -la", "2>&1 >clip ls", "grep x <<EOF\npbcopy\nEOF", "grep x <<'E'\nls | pbcopy\nE\n",
    "ls>/dev/null", "ls<a -la", '>"a b.txt" grep -r x .', ">a.txt>b.txt grep -r x .", "ls -la 2>&1", "2>/dev/null ls",
    "echo \\$(pbpaste)", "ls >$(mktemp) docs", "grep x <<'E'\n$(pbpaste)\nE", "ls ${x:-pbpaste}", "echo $((1 + 2))",
    "ls '$(pbcopy)'", "ls # | pbcopy", "(ls docs)", "git --super-prefix sub/ grep foo", "git --attr-source HEAD grep foo",
])
def test_a_clipboard_word_that_is_no_command_is_no_handoff(command):
    assert guards.is_local_handoff_command(command) is False
    assert guards.is_exploration_command(command) is True


@pytest.mark.parametrize("command", [
    "echo a\\\\\npbcopy < x", "cat <<EOF\nx\nEOF\npbcopy < x", "(ls | pbcopy)", "diff a <(pbpaste)", "ls | dash -c pbcopy", "echo $(echo ')' | pbcopy)",
    "cat <<EOF\nit's $(pbpaste)\nEOF", "ls >$(pbpaste)", 'echo "a ${x:-$(pbpaste)}"',
    "echo \"it's $(pbpaste)\"",
])
def test_a_clipboard_command_is_found(command):
    assert guards.is_local_handoff_command(command) is True
    assert guards.is_exploration_command(command) is False


def test_the_same_rule_in_other_letters_or_with_an_apostrophe_is_similar(tmp_path):
    store = RuleStore(str(tmp_path / "rules.json"))
    slug = store.add(Rule(text="Die Straße ist lang")).slug
    assert store.exists_similar("DIE STRASSE IST LANG") == slug
    slug = store.add(Rule(text="Don't commit secrets ever")).slug
    assert store.exists_similar("Don't com\u00admit sec\u200crets ever") == slug
    assert store.exists_similar("It's wrong: don't commit secrets ever") == slug


def test_the_label_of_a_peek_shows_no_secret():
    act = PilotAction(kind="peek_artifact", url="https://me:secret@x/?token=secret")
    assert "secret" not in action_display_goal(act)


def test_a_rule_in_greek_capitals_is_the_same_rule(tmp_path):
    store = RuleStore(str(tmp_path / "rules.json"))
    slug = store.add(Rule(text="\u0390 \u03b1\u03b2\u03b3\u03b4")).slug
    assert store.exists_similar("\u03aa\u0301 \u0391\u0392\u0393\u0394") == slug


def test_a_token_after_the_hash_is_hidden():
    shown = sanitize_url_for_display("https://x/cb#access_token=secret&state=1")
    assert shown == "https://x/cb#access_token=REDACTED&state=1"
    assert sanitize_url_for_display("https://x/a?b=1#part-2") == "https://x/a?b=1#part-2"


def test_a_password_with_a_slash_is_hidden():
    assert "word" not in sanitize_url_for_display("https://me:pass/word@host/x?a=1")
    assert sanitize_url_for_display("https://medium.com/@me/x") == "https://medium.com/@me/x"
    assert sanitize_url_for_display("http://host:8080/a@b") == "http://host:8080/a@b"


@pytest.mark.parametrize("url", ["http://u:p\tw@[::1/x", "http://u:p\nw@h/x", "ht\ttp://u:pw@h/x"])
def test_a_line_end_inside_an_address_hides_its_password(url):
    shown = sanitize_url_for_display(url)
    assert "w@" not in shown and "p" not in shown.split("@")[0].split("//")[1]


def test_a_page_of_github_is_no_repository():
    for url in ("https://github.com/features/copilot", "https://github.com/issues/assigned"):
        assert github_fetch_candidates(url) == [url]
    assert len(github_fetch_candidates("https://github.com/python/cpython")) == 3


@pytest.mark.parametrize("html,text", [
    ("<p>a</p><template><p>hidden</p></template><p>b</p>", "a\nb"),
    ("<head><title>T</title><meta x>\nplain text", "plain text"),
    ("<head><title>T</title></body>after", "after"),
    ("<head><style>x</style></p>after<p>more", "after\nmore"),
    ("<html><head>\n<title>T</title>\n</head><body>text", "text"),
])
def test_a_page_keeps_its_text_and_not_more(html, text):
    parser = HTMLToTextParser()
    parser.feed(html)
    assert parser.get_text() == text


@pytest.mark.parametrize("text", ['{"forbidden_patterns": [".env"', "", "null", '{"forbidden_patterns": ".env"}'])
def test_a_damaged_privacy_file_closes_every_file_until_it_is_right(tmp_path, monkeypatch, text):
    from harness import privacy_paths as privacy

    for name in (privacy.FORBIDDEN_ENV, privacy._FILE_ENV):
        monkeypatch.setenv(name, "")
    app, worker = tmp_path / "app", tmp_path / "worker"
    app.mkdir()
    worker.mkdir()
    (app / "privacy.json").write_text(text, encoding="utf-8")
    privacy.hand_over_rules(str(app))
    for state in (app, worker):
        assert "cannot be read" in privacy.refuse_path("src/a.py", state_dir=str(state))
        assert privacy.closed_check(str(tmp_path), str(state))("src/a.py") is True
    # A repair counts at once, also in a worker.
    privacy.save_forbidden_patterns([".env"], str(app))
    for state in (app, worker):
        assert privacy.refuse_path("src/a.py", state_dir=str(state)) is None
        assert "blocked for security" in privacy.refuse_path(".env", state_dir=str(state))
    assert sorted(p.name for p in app.iterdir() if p.name.endswith(".tmp")) == []


def test_no_privacy_file_closes_nothing(tmp_path, monkeypatch):
    from harness import privacy_paths as privacy

    for name in (privacy.FORBIDDEN_ENV, privacy._FILE_ENV):
        monkeypatch.setenv(name, "")
    privacy.hand_over_rules(str(tmp_path))
    assert privacy.load_forbidden_patterns(str(tmp_path)) == []
    assert privacy.refuse_path("src/a.py", state_dir=str(tmp_path)) is None


@pytest.mark.parametrize("cut", [lambda raw: raw[:len(raw) // 2], lambda raw: "null"])
def test_a_damaged_session_list_stays_beside_the_next_one(tmp_path, cut):
    from harness.sessions import SessionStore

    path = tmp_path / "sessions.json"
    SessionStore(str(path)).create("one", repo="/repo", branch="", workspace_root="/repo")
    raw = path.read_text(encoding="utf-8")
    path.write_text(cut(raw), encoding="utf-8")
    SessionStore(str(path)).create("two", repo="/repo", branch="", workspace_root="/repo")
    copies = [p.read_text(encoding="utf-8") for p in tmp_path.glob("sessions.json.unreadable-*")]
    assert copies == [cut(raw)]
    assert '"two"' in path.read_text(encoding="utf-8")


def test_a_session_list_with_a_byte_order_mark_is_read(tmp_path):
    from harness.sessions import SessionStore

    path = tmp_path / "sessions.json"
    SessionStore(str(path)).create("one", repo="/repo", branch="", workspace_root="/repo")
    path.write_text("\ufeff" + path.read_text(encoding="utf-8"), encoding="utf-8")
    assert [row["title"] for row in SessionStore(str(path)).rows()] == ["one"]


@pytest.mark.parametrize("command", ["$(" * 3000, "ls " + "${x:-" * 2000, "`" * 5000, "<<E\n" * 2000, ">" * 9000])
def test_a_very_deep_command_stops_nothing(command):
    assert guards.is_exploration_command(command) in (True, False)


@pytest.mark.parametrize("on_disk", ["b.txt", "a.txt"])
def test_a_rename_uses_the_typed_name_and_not_the_one_windows_gives(tmp_path, monkeypatch, on_disk):
    from harness import paths

    repo = os.path.realpath(tmp_path)
    for name in ("a.txt", "b.txt"):
        (tmp_path / name).write_text("x", encoding="utf-8")
    real = paths._resolve
    monkeypatch.setattr(paths, "_resolve", lambda path: (
        os.path.join(repo, on_disk) if os.path.basename(path) == "B.txt" else
        os.path.join(repo, ".git") if os.path.basename(path) == "GIT~1" else real(path)))
    assert paths.resolve_workspace_entry(repo, "B.txt") == (os.path.join(repo, "B.txt"), "B.txt")
    assert paths.resolve_workspace_entry(repo, "GIT~1")[1] == ".git"
    assert paths.resolve_workspace_entry(repo, "a.txt")[1] == "a.txt"
