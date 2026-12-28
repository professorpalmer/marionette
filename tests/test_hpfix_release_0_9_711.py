"""Faults that the v0.9.711 release audit confirmed. Each test fails on the code before its fix."""
from __future__ import annotations

import shutil
import threading
import types
from types import SimpleNamespace
from unittest import mock

import sys

import pytest

from harness import tool_dispatch
from harness.config import HarnessConfig
from harness.tool_dispatch import SearchOptions, ToolDispatchMixin

HAS_RG = shutil.which("rg") is not None


class _Search(ToolDispatchMixin):
    def __init__(self, repo):
        self.config = types.SimpleNamespace(repo=str(repo))
        self.state_dir = None



def test_a_config_file_that_is_not_an_object_is_ignored(tmp_path, monkeypatch):
    path = tmp_path / "c.json"
    path.write_text("[]", encoding="utf-8")
    monkeypatch.setenv("HARNESS_CONFIG", str(path))
    assert HarnessConfig.from_env().budget == HarnessConfig().budget



def test_attach_keeps_the_live_history_of_a_runner_that_another_thread_registered(tmp_path):
    from harness.api.attach import AttachServices, attach_view

    class Runner:
        state_dir = ""

        def __init__(self):
            self.history = ["live-turn"]

        def load_history(self, history):
            self.history = history

    existing = Runner()
    runners = SimpleNamespace(get=lambda sid: None, get_or_create=lambda sid, factory: existing,
                              set_active_view=lambda sid, repo=None: None)
    holder = {}
    noop = lambda *a, **k: None  # noqa: E731
    svc = AttachServices(
        get_pilot=lambda: holder.get("p"), set_pilot=lambda p: holder.__setitem__("p", p),
        get_session=lambda: SimpleNamespace(), set_session=noop, cfg=SimpleNamespace(repo=""),
        runners=runners, sessions=SimpleNamespace(rows=lambda: []), pilot_swap_lock=threading.RLock(),
        bind_pilot_services=noop, build_conversational_pilot=noop, sync_pilot_session_id=noop,
        sessions_state_dir=lambda: str(tmp_path), diag=noop, apply_model_context_window=noop,
        freeze_pilot_meters_into_boot_carry=noop, runner_config_snapshot=noop,
    )
    attach_view("s1", svc)
    assert existing.history == ["live-turn"]



def test_a_nested_class_holds_its_bar_and_newline():
    assert tool_dispatch._rg_query("[[a]|b]", False) == ([], "[[a]|b]")
    assert tool_dispatch._rg_query("[[a]\nb]", False) == (["--multiline"], "[[a]\nb]")
    assert tool_dispatch._regex_spans_lines("[\\u000a]")



def test_minimax_is_not_a_mini_model():
    import harness.registry_wizard as rw

    assert rw.classify_models(["MiniMax-M3", "MiniMax-M2.7-flash", "gpt-5", "o4-mini"]) == (
        ["MiniMax-M2.7-flash", "o4-mini"], ["MiniMax-M3", "gpt-5"])


def _python_search(tmp_path, glob):
    for name in ("a.txt", "d.py", "sub/b.txt", "sub/deep/c.py", "x/sub/e.txt", "x/d.py"):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("hit\n", encoding="utf-8")
    ok, _status, rows = _Search(tmp_path)._python_matching_lines("hit", ["."], 100, SearchOptions(glob=glob))
    assert ok
    return sorted(row.split(":")[0] for row in rows)


@pytest.mark.parametrize("glob, files", [
    # The ripgrep result for each glob, probed with rg 15.2.
    ("!sub", ["a.txt", "d.py", "x/d.py"]),
    ("/d.py", ["d.py"]),
    ("!/sub", ["a.txt", "d.py", "x/d.py", "x/sub/e.txt"]),
    ("d.py", ["d.py", "x/d.py"]),
    ("sub", []),
    ("!sub/", ["a.txt", "d.py", "x/d.py"]),
    ("sub/", []),
    ("d{.py,}", ["d.py", "x/d.py"]),
    ("s**", []),
    ("!s**", ["a.txt", "d.py", "x/d.py"]),
    ("[!-a]*", ["d.py", "sub/b.txt", "sub/deep/c.py", "x/d.py", "x/sub/e.txt"]),
])
def test_the_python_engine_reads_a_glob_as_ripgrep_does(tmp_path, glob, files):
    assert _python_search(tmp_path, glob) == files


def test_the_casing_probe_reads_a_bad_regex_as_text(tmp_path):
    from harness.search_hints import PROBE_CASE_INSENSITIVE

    (tmp_path / "a.txt").write_text("FOO(\n", encoding="utf-8")
    assert _Search(tmp_path)._python_probe_count("foo(", ["."], PROBE_CASE_INSENSITIVE) == 1



def test_a_query_that_names_a_cr_reads_the_cr(tmp_path):
    (tmp_path / "a.txt").write_bytes(b"one\r\ntwo\r\n")
    search = _Search(tmp_path)
    assert search._python_matching_lines(r"one\r\ntwo", ["."], 10)[2] == ["a.txt:1: one"]
    assert search._python_matching_lines("one\ntwo", ["."], 10)[2] == ["a.txt:1: one"]



@pytest.mark.skipif(not HAS_RG, reason="ripgrep not installed")
def test_a_forbidden_folder_glob_also_drops_a_nested_folder(tmp_path):
    from harness.search_hints import PROBE_CASE_INSENSITIVE

    for name in ("a/secrets/k.txt", "secrets/j.txt", "b.txt"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("key\n", encoding="utf-8")
    search = _Search(tmp_path)
    with mock.patch("harness.privacy_paths.load_forbidden_patterns", lambda state_dir=None: ["secrets/**"]):
        assert search._ripgrep_matching_lines(shutil.which("rg"), "key", ["."])[2] == ["./b.txt:1:key"]
        assert search._ripgrep_probe_count(shutil.which("rg"), "KEY", ["."], PROBE_CASE_INSENSITIVE) == 1



@pytest.mark.parametrize("glob, rel_path, kept", [
    # ripgrep, probed with rg 15.2: a slash in a brace choice anchors the glob.
    ("{a/b,c}", "c", True),
    ("{a/b,c}", "a/b", True),
    ("{a/b,c}", "q/c", False),
    ("a/b", "x/a/b", False),
    ("!{a/b,c}", "q/c", True),
    ("!{a/b,c}", "x/a/b", True),
])
def test_a_slash_anywhere_anchors_the_glob(glob, rel_path, kept):
    assert tool_dispatch._glob_keeps(glob)(rel_path) is kept



def test_a_real_path_under_a_linked_temp_folder_gives_a_repo_path(tmp_path):
    # On macOS /var is a link to /private/var: neither root form holds the path as given.
    import os
    base = tmp_path / "base"
    (base / "real" / "pkg").mkdir(parents=True)
    (base / "real" / "pkg" / "a.py").write_text("x\n", encoding="utf-8")
    (tmp_path / "alias").symlink_to(base)
    (tmp_path / "link").symlink_to(tmp_path / "alias" / "real")
    given = os.path.join(str(tmp_path / "alias"), "real", "pkg", "a.py")
    assert _Search(tmp_path / "link")._repo_rel(given) == "pkg/a.py"


@pytest.mark.skipif(sys.platform == "win32", reason="Windows resolves .. by text before links: the name is the file it opens")
@pytest.mark.parametrize("engine", ["rg", "python"])
def test_a_dot_dot_after_a_linked_folder_names_the_file_the_os_opens(tmp_path, engine):
    if engine == "rg" and not HAS_RG:
        pytest.skip("ripgrep not installed")
    repo = tmp_path / "repo"
    (tmp_path / "out" / "sub").mkdir(parents=True)
    repo.mkdir()
    (repo / "ld").symlink_to(tmp_path / "out" / "sub")
    (repo / "y.py").write_text("y\n", encoding="utf-8")
    (tmp_path / "out" / "y.py").write_text("y\n", encoding="utf-8")
    search = _Search(repo)
    assert search._repo_rel("ld/../y.py") == "../out/y.py"
    # The anchored glob keeps only the root y.py, not the file that the OS opens.
    if engine == "rg":
        rows = search._ripgrep_matching_lines(shutil.which("rg"), "y", ["ld/../y.py"], SearchOptions(glob="/y.py"))[2]
    else:
        rows = search._python_matching_lines("y", ["ld/../y.py"], 10, SearchOptions(glob="/y.py"))[2]
    assert rows == []


@pytest.mark.skipif(not HAS_RG, reason="ripgrep not installed")
@pytest.mark.parametrize("query", [
    "[[:alpha:]]+z", "[[:^alpha:]]x", "[a[bc]]+d", "[[:digit:][:upper:]]{2}", "x[^[:space:]]", "[]a]q",
])
def test_the_python_engine_reads_ripgrep_classes(tmp_path, query):
    (tmp_path / "a.txt").write_text("Bar baz\n1x\nabcd\nA1B2\nx y xz\n]q\n", encoding="utf-8")
    search = _Search(tmp_path)
    rg_rows = search._ripgrep_matching_lines(shutil.which("rg"), query, ["a.txt"])[2]
    py_rows = [row.replace(": ", ":", 1) for row in search._python_matching_lines(query, ["a.txt"], 10)[2]]
    assert rg_rows and py_rows == rg_rows



@pytest.mark.parametrize("query, text, found", [
    ("[a[]b]c]+", "a]bc", "a]bc"),
    ("(?<n>ab)c", "abc", "abc"),
    ("(?<=a)b", "ab", "b"),
    ("abc\\z", "abc", "abc"),
])
def test_python_regex_reads_more_rust_syntax(query, text, found):
    import re
    assert re.search(tool_dispatch._python_regex(query), text).group(0) == found


def test_a_link_with_a_harmless_name_to_a_forbidden_file_is_refused(tmp_path):
    from harness.privacy_paths import refuse_path

    (tmp_path / ".env").write_text("SECRET=1\n", encoding="utf-8")
    (tmp_path / "notes.txt").symlink_to(tmp_path / ".env")
    (tmp_path / "plain.txt").write_text("x\n", encoding="utf-8")
    with mock.patch("harness.privacy_paths.load_forbidden_patterns", lambda state_dir=None: [".env"]):
        assert refuse_path(str(tmp_path / "notes.txt"))
        assert refuse_path(str(tmp_path / "plain.txt")) is None
        assert _Search(tmp_path)._python_matching_lines("SECRET", ["."], 10)[2] == []



@pytest.mark.skipif(not HAS_RG, reason="ripgrep not installed")
@pytest.mark.parametrize("query", ["^[a[-]z]$", "^\\x{41}$", "^[\\x{41}-\\x{43}]$", "^[a[bc]]$"])
def test_nested_classes_and_braced_escapes_match_as_in_ripgrep(tmp_path, query):
    (tmp_path / "x.txt").write_text("a\n-\nz\nm\nA\nB\nb\n", encoding="utf-8")
    search = _Search(tmp_path)
    rg_rows = search._ripgrep_matching_lines(shutil.which("rg"), query, ["x.txt"])[2]
    py_rows = [row.replace(": ", ":", 1) for row in search._python_matching_lines(query, ["x.txt"], 10)[2]]
    assert rg_rows and py_rows == rg_rows


@pytest.mark.parametrize("path, pattern, refused", [
    ("a/b", "a/**/b", True),
    ("a/c/b", "a/**/b", True),
    ("x/y", "**/x/**/y", True),
    ("ab", "a/**/b", False),
])
def test_a_double_star_part_also_matches_no_folder(path, pattern, refused):
    from harness.privacy_paths import pattern_matches

    assert pattern_matches(path, pattern) is refused


@pytest.mark.parametrize("path, pattern, refused", [
    ("/".join(["a"] * 13), "/".join(["a"] + ["**", "a"] * 12), True),
    ("secrets", "secrets/**", True),
    ("/repo/secrets", "secrets/**", True),
    ("secretsx", "secrets/**", False),
    ("K.PEM", "*.pem", True),
])
def test_privacy_patterns_have_no_form_cap_and_name_the_folder(path, pattern, refused):
    from harness.privacy_paths import pattern_matches

    assert pattern_matches(path, pattern) is refused
