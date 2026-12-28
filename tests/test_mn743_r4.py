"""Faults that the fourth audit of v0.9.743 found."""
from __future__ import annotations

import pytest

from harness.url_safety import sanitize_url_for_display
from harness.web_tools import github_fetch_candidates
import os



def test_a_token_after_the_hash_is_hidden():
    shown = sanitize_url_for_display("https://x/cb#access_token=secret&state=1")
    assert shown == "https://x/cb#access_token=REDACTED&state=1"
    assert sanitize_url_for_display("https://x/a?b=1#part-2") == "https://x/a?b=1#part-2"



def test_a_page_of_github_is_no_repository():
    for url in ("https://github.com/features/copilot", "https://github.com/issues/assigned"):
        assert github_fetch_candidates(url) == [url]
    assert len(github_fetch_candidates("https://github.com/python/cpython")) == 3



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
