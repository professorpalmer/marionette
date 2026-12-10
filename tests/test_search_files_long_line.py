"""A minified or lockfile match can be one enormous line. ripgrep kept its
first 500 columns, so a match further in was not shown, and the Python
fallback printed the whole line. Both now show 500 characters around the
first match.
"""
from __future__ import annotations

import shutil
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from harness.conversation import ConversationalSession


@dataclass
class _Cfg:
    repo: str = ""
    driver: str = "stub-oracle-v2"
    reach: str = "local"
    state_dir: str = ""
    swarm_adapter: str = ""
    max_context_tokens: int = 96000


@dataclass
class _Act:
    query: str
    arguments: dict = field(default_factory=dict)
    kind: str = "search_files"


@pytest.fixture(params=["rg", "python"])
def session(request, tmp_path, monkeypatch):
    if request.param == "rg" and not shutil.which("rg"):
        pytest.skip("ripgrep not installed")
    if request.param == "python":
        monkeypatch.setattr(shutil, "which", lambda name: None)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "bundle.js").write_text(
        "a" * 8000 + "NEEDLE_X" + "b" * 3000 + "\nshort NEEDLE_X line\n", encoding="utf-8")
    return ConversationalSession(_Cfg(repo=str(tmp_path), state_dir=str(tmp_path / "state")))


def _search(session, query, **args):
    ok, status, text = session._do_search_files(_Act(query=query, arguments=dict(args, query=query)))
    assert ok, (status, text)
    return text


def _row(text, line_num):
    return next(r for r in text.splitlines() if (":%d:" % line_num) in r or r.startswith("%d:" % line_num))


@pytest.mark.parametrize("args", [{}, {"path": "src/bundle.js"}, {"case_insensitive": True}])
def test_match_far_into_a_long_line_is_shown(session, args):
    query = "needle_x" if args.get("case_insensitive") else "NEEDLE_X"
    text = _search(session, query, **args)
    row = _row(text, 1)
    assert "NEEDLE_X" in row
    assert len(row) < 700
    assert "[... " in row and "chars]" in row
    assert "short NEEDLE_X line" in _row(text, 2)


def test_bad_regex_falls_back_to_plain_text_and_still_windows(session):
    Path(session.config.repo, "src", "c.js").write_text(
        "c" * 6000 + "call(x" + "d" * 2000 + "\n", encoding="utf-8")
    text = _search(session, "call(x")
    assert "call(x" in _row(text, 1)
