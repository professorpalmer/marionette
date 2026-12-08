"""Unit tests for ConversationalSession._get_codegraph_context.

The method shells out to `python -m puppetmaster codegraph search <query>`,
parses path:line hits, reads a small source window, and returns a bounded
<codegraph-context> block -- or "" (no exception) when codegraph is missing or
errors. Tests stub subprocess.run so they are deterministic and offline.
"""

import os
import subprocess

from harness.conversation import ConversationalSession
from harness.config import HarnessConfig

import pytest


@pytest.fixture(autouse=True)
def _workspace_owns_its_codegraph_index(monkeypatch):
    # These fixtures fake CodeGraph readiness for a temp repo with no index.
    monkeypatch.setattr("harness.codegraph_inject.index_in_scope", lambda repo: True)


def _make_session(repo: str) -> ConversationalSession:
    # Bypass the heavy __init__ (which builds a live pilot); we only need
    # self.config for the method under test.
    sess = ConversationalSession.__new__(ConversationalSession)
    sess.config = HarnessConfig(repo=repo)
    return sess


def test_get_codegraph_context_wellformed_and_bounded(tmp_path, monkeypatch):
    src = tmp_path / "pkg" / "mod.py"
    src.parent.mkdir(parents=True)
    lines = [f"line {i}\n" for i in range(1, 41)]
    lines[19] = "TARGET_SYMBOL = 42\n"  # line 20
    src.write_text("".join(lines))

    fake_stdout = "pkg/mod.py:20  TARGET_SYMBOL definition\n"

    class _FakeCompleted:
        returncode = 0
        stdout = fake_stdout

    def _fake_run(cmd, **kwargs):
        assert kwargs.get("cwd") == str(tmp_path)
        assert "codegraph" in cmd and "search" in cmd
        return _FakeCompleted()

    monkeypatch.setattr(subprocess, "run", _fake_run)

    sess = _make_session(str(tmp_path))
    block = sess._get_codegraph_context("TARGET_SYMBOL")

    assert block.startswith("<codegraph-context>")
    assert block.rstrip().endswith("</codegraph-context>")
    assert "pkg/mod.py:20" in block
    assert "TARGET_SYMBOL = 42" in block
    # Window is +/-8 lines, so far-away lines must be excluded.
    assert "line 1\n" not in block
    assert "line 40" not in block
    # Bounded well under any reasonable cap.
    assert len(block.encode("utf-8")) <= 4096 + 64


def test_a_hit_past_the_end_of_the_file_gives_no_block(tmp_path, monkeypatch):
    (tmp_path / "mod.py").write_text("x = 1\n")
    (tmp_path / "empty.py").write_text("")

    class _Stale:
        returncode = 0
        stdout = "mod.py:500  gone\nmod.py:2  gone\nmod.py:0  gone\nempty.py:1  gone\n"

    monkeypatch.setattr(subprocess, "run", lambda cmd, **kwargs: _Stale())

    assert _make_session(str(tmp_path))._get_codegraph_context("gone") == ""


def test_a_hit_in_a_path_with_a_space_is_kept(tmp_path, monkeypatch):
    src = tmp_path / "my dir" / "a mod.py"
    src.parent.mkdir()
    src.write_text("SPACED_SYMBOL = 1\n")
    (tmp_path / "plain.py").write_text("PLAIN_SYMBOL = 2\n")
    (tmp_path / "my dir" / "b mod.py").write_text("first\nSECOND_LINE = 3\n")

    class _Hits:
        returncode = 0
        stdout = (
            'Search Results for "SYMBOL":\n\n'
            "variable    SPACED_SYMBOL\n  my dir/a mod.py:1\n"
            "variable    PLAIN_SYMBOL\n  plain.py:1\n"
            "my dir/b mod.py:2  text after the line number\n"
        )

    monkeypatch.setattr(subprocess, "run", lambda cmd, **kwargs: _Hits())

    block = _make_session(str(tmp_path))._get_codegraph_context("SYMBOL")

    assert "# my dir/a mod.py:1\nSPACED_SYMBOL = 1" in block
    assert "# plain.py:1\nPLAIN_SYMBOL = 2" in block
    assert "# my dir/b mod.py:2\nfirst\nSECOND_LINE = 3" in block


def test_get_codegraph_context_noop_on_failure(tmp_path, monkeypatch):
    def _boom(cmd, **kwargs):
        raise FileNotFoundError("no puppetmaster")

    monkeypatch.setattr(subprocess, "run", _boom)

    sess = _make_session(str(tmp_path))
    # Must not raise; degrades to empty string.
    assert sess._get_codegraph_context("anything") == ""


def test_get_codegraph_context_empty_when_no_hits(tmp_path, monkeypatch):
    class _FakeCompleted:
        returncode = 0
        stdout = "no results found\n"

    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: _FakeCompleted())

    sess = _make_session(str(tmp_path))
    assert sess._get_codegraph_context("nope") == ""


def test_get_codegraph_context_empty_without_repo(monkeypatch):
    called = {"n": 0}

    def _run(cmd, **kw):
        called["n"] += 1
        raise AssertionError("should not shell out without a repo")

    monkeypatch.setattr(subprocess, "run", _run)
    sess = ConversationalSession.__new__(ConversationalSession)
    sess.config = HarnessConfig(repo="")
    assert sess._get_codegraph_context("q") == ""
    assert called["n"] == 0


def test_get_codegraph_context_skips_a_file_the_privacy_rules_refuse(tmp_path, monkeypatch):
    from harness.privacy_paths import save_forbidden_patterns

    (tmp_path / "secrets.py").write_text("API_KEY = 'TOP-SECRET'\n")
    (tmp_path / "mod.py").write_text("VISIBLE = 1\n")
    state = tmp_path / "state"
    state.mkdir()
    save_forbidden_patterns(["secrets.py"], state_dir=str(state))

    class _FakeCompleted:
        returncode = 0
        stdout = "secrets.py:1  API_KEY\nmod.py:1  VISIBLE\n"

    monkeypatch.setattr(subprocess, "run", lambda cmd, **kwargs: _FakeCompleted())
    sess = _make_session(str(tmp_path))
    sess.state_dir = str(state)
    block = sess._get_codegraph_context("API_KEY")
    assert "VISIBLE = 1" in block
    assert "TOP-SECRET" not in block


def test_get_codegraph_context_honors_a_directory_glob(tmp_path, monkeypatch):
    from harness.privacy_paths import save_forbidden_patterns

    (tmp_path / "secrets").mkdir()
    (tmp_path / "secrets" / "keys.py").write_text("API_KEY = 'TOP-SECRET'\n")
    state = tmp_path / "state"
    state.mkdir()
    save_forbidden_patterns(["secrets/*"], state_dir=str(state))

    class _FakeCompleted:
        returncode = 0
        stdout = "secrets/keys.py:1  API_KEY\n"

    monkeypatch.setattr(subprocess, "run", lambda cmd, **kwargs: _FakeCompleted())
    sess = _make_session(str(tmp_path))
    sess.state_dir = str(state)
    assert "TOP-SECRET" not in sess._get_codegraph_context("API_KEY")


def test_get_codegraph_context_text_with_a_port_is_not_a_hit(tmp_path, monkeypatch):
    (tmp_path / "mod.py").write_text("REAL = 1\n")

    class _FakeCompleted:
        returncode = 0
        stdout = "".join(f'  url = "http://localhost:800{i}"\n' for i in range(5)) + "mod.py:1  REAL\n"

    monkeypatch.setattr(subprocess, "run", lambda cmd, **kwargs: _FakeCompleted())
    assert "REAL = 1" in _make_session(str(tmp_path))._get_codegraph_context("REAL")
