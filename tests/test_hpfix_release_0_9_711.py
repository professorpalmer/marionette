"""Faults that the v0.9.711 release audit confirmed. Each test fails on the code before its fix."""
from __future__ import annotations

import io
import shutil
import threading
import types
from types import SimpleNamespace
from unittest import mock

import sys

import pytest

from harness import tool_dispatch
from harness.config import HarnessConfig
from harness.pilot_guards import dedupe_dispatch_actions
from harness.tool_dispatch import SearchOptions, ToolDispatchMixin
from pmharness.drivers.token_usage import _as_cost

HAS_RG = shutil.which("rg") is not None


class _Search(ToolDispatchMixin):
    def __init__(self, repo):
        self.config = types.SimpleNamespace(repo=str(repo))
        self.state_dir = None


def _clipped_row(path, line):
    return f"{path}:1:{line[:500]} [... omitted end of long line]"


def test_a_config_file_that_is_not_an_object_is_ignored(tmp_path, monkeypatch):
    path = tmp_path / "c.json"
    path.write_text("[]", encoding="utf-8")
    monkeypatch.setenv("HARNESS_CONFIG", str(path))
    assert HarnessConfig.from_env().budget == HarnessConfig().budget


def test_stdin_with_no_task_text_starts_with_the_block():
    from harness.exec_cmd import _task_text

    args = SimpleNamespace(task="", task_file=None, stdin=True)
    assert _task_text(args, io.StringIO("some log\n")) == "<stdin>\nsome log\n</stdin>"
    args = SimpleNamespace(task="fix it", task_file=None, stdin=True)
    assert _task_text(args, io.StringIO("log\n")) == "fix it\n\n<stdin>\nlog\n</stdin>"


def test_a_gemini_pro_model_is_not_cheap():
    import harness.registry_wizard as rw

    assert rw.classify_models(["gemini-2.5-pro", "gemini-2.5-flash", "gpt-5-mini"]) == (
        ["gemini-2.5-flash", "gpt-5-mini"], ["gemini-2.5-pro"])
    with mock.patch.object(rw, "get_provider_key", lambda p: "real-key" if p.name == "gemini" else None), \
         mock.patch.object(rw, "get_valid_models_for_provider", lambda p: ["gemini-2.5-pro", "gemini-2.5-flash"]), \
         mock.patch("pmharness.registry.load_catalog", lambda: {"models": []}):
        roles = rw.get_recommendations()["roles"]
    assert (roles["architect"], roles["shell"]) == ("gemini:gemini-2.5-pro", "gemini:gemini-2.5-flash")


def test_not_equal_and_equal_goals_are_two_goals():
    acts = [SimpleNamespace(kind="run_implement", goal="make sure a != b"),
            SimpleNamespace(kind="run_implement", goal="make sure a = b"),
            SimpleNamespace(kind="run_implement", goal="make sure a = b!")]
    assert [a.goal for a in dedupe_dispatch_actions(acts)] == ["make sure a != b", "make sure a = b"]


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


def test_a_cost_too_large_for_a_float_is_unknown():
    assert _as_cost(10 ** 400) is None
    assert _as_cost("1.5") == 1.5


def test_a_newline_in_a_class_stays_one_character():
    assert tool_dispatch._rg_query("x[\n]y", False) == (["--multiline"], "x[\n]y")
    assert tool_dispatch._rg_query("a\nb", False) == (["--multiline"], "a(?:\\r?\\n)b")
    assert tool_dispatch._rg_query("a.b", False) == ([], "a.b")


@pytest.mark.parametrize("query", ["a\\\nb", "a\\x0ab", "a\\x{0A}b", "a\\u000Ab", "a\\U{a}b"])
def test_each_newline_escape_spans_lines(query):
    flags, pattern = tool_dispatch._rg_query(query, False)
    assert flags == ["--multiline"] and pattern == "a(?:\\r?\\n)b"


def test_a_nested_class_holds_its_bar_and_newline():
    assert tool_dispatch._rg_query("[[a]|b]", False) == ([], "[[a]|b]")
    assert tool_dispatch._rg_query("[[a]\nb]", False) == (["--multiline"], "[[a]\nb]")
    assert tool_dispatch._regex_spans_lines("[\\u000a]")


def _search(tmp_path, query, text, **options):
    (tmp_path / "a.txt").write_text(text, encoding="utf-8", newline="\n")
    ok, status, rows, _note = _Search(tmp_path)._ripgrep_matching_lines(
        shutil.which("rg"), query, ["a.txt"], SearchOptions(**options))
    assert (ok, status) == (True, "success"), rows
    return rows


@pytest.mark.skipif(not HAS_RG, reason="ripgrep not installed")
@pytest.mark.parametrize("query, gap, tail, options", [
    ("NEEDLE|zz\nq", "NEEDLE", "y" * 600, {}),
    ("[[:space:]]foo", " foo", "y" * 600, {}),
    ("[[:^digit:]]foo", "-foo", "y" * 600, {}),
    ("(?i)needle", "NEEDLE", "y" * 600, {}),
    ("needle", "NEEDLE", "y" * 600, {"case_insensitive": True}),
    # A match that goes on to the next line ends its first line.
    ("(NEEDLE\nq)", "NEEDLE", "", {}),
    ("1(NEEDLE\nq)", "1NEEDLE", "", {}),
])
def test_a_clipped_row_shows_the_match(tmp_path, query, gap, tail, options):
    line = "x" * 600 + "1" + gap + tail
    rows = _search(tmp_path, query, line + "\nq\n", **options)
    assert gap in rows[0]
    assert rows[0].startswith("a.txt:1:[... ")


@pytest.mark.skipif(not HAS_RG, reason="ripgrep not installed")
def test_an_escaped_newline_in_a_regex_matches_across_lines(tmp_path):
    (tmp_path / "a.txt").write_text("foo\nbar\nother\n", encoding="utf-8")
    ok, status, rows, _note = _Search(tmp_path)._ripgrep_matching_lines(shutil.which("rg"), "foo\\nbar", ["."])
    assert (ok, status) == (True, "success")
    assert any("foo" in row for row in rows)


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


def test_the_message_for_a_literal_newline_is_a_regex_failure():
    detail = 'ripgrep failed with code 2: rg: the literal "\\n" is not allowed in a regex'
    assert tool_dispatch._is_regex_parse_failure((False, "exception", detail, ""))


def test_a_query_that_names_a_cr_reads_the_cr(tmp_path):
    (tmp_path / "a.txt").write_bytes(b"one\r\ntwo\r\n")
    search = _Search(tmp_path)
    assert search._python_matching_lines(r"one\r\ntwo", ["."], 10)[2] == ["a.txt:1: one"]
    assert search._python_matching_lines("one\ntwo", ["."], 10)[2] == ["a.txt:1: one"]


def test_the_casing_probe_anchors_at_each_line_in_multi_line_mode(tmp_path):
    from harness.search_hints import PROBE_CASE_INSENSITIVE

    (tmp_path / "a.txt").write_text("X\nY\n", encoding="utf-8")
    assert _Search(tmp_path)._python_probe_count("x\n^y", ["."], PROBE_CASE_INSENSITIVE) == 1


@pytest.mark.skipif(not HAS_RG, reason="ripgrep not installed")
def test_a_path_with_a_line_number_part_is_windowed(tmp_path):
    line = "x" * 600 + "NEEDLE" + "y" * 600
    (tmp_path / "a:1:b.txt").write_text("q\n" + line + "\n", encoding="utf-8")
    ok, _status, rows, _note = _Search(tmp_path)._ripgrep_matching_lines(shutil.which("rg"), "NEEDLE", ["."])
    assert ok and rows[0].startswith("./a:1:b.txt:2:[... ") and "NEEDLE" in rows[0]


@pytest.mark.skipif(not HAS_RG, reason="ripgrep not installed")
def test_a_match_that_ends_with_its_newline_gives_no_span_to_the_next_line(tmp_path):
    (tmp_path / "f.txt").write_text("abc\nzzabc\n", encoding="utf-8")
    search = _Search(tmp_path)
    spans = search._rg_match_spans([shutil.which("rg"), "--no-config", "--json", "--multiline", "-e", "abc\\n", "--"],
                                   ["f.txt"])
    assert spans == {("f.txt", 1): ("abc", 0, 3), ("f.txt", 2): ("zzabc", 2, 3)}


@pytest.mark.skipif(not HAS_RG, reason="ripgrep not installed")
@pytest.mark.parametrize("data, line_end", [
    (b"\xef\xbb\xbf", b"\n"),   # A BOM: ripgrep drops it, so the offsets start after it.
    (b"", b"\r\n"),             # CRLF: the CR is not line text.
    (b"q\rr\n", b"\n"),         # A lone CR does not end a line.
])
def test_the_window_uses_the_line_that_ripgrep_read(tmp_path, data, line_end):
    match = "N" + "E" * 498 + "D"
    (tmp_path / "a.txt").write_bytes(data + b"x" * 600 + match.encode() + b"y" * 600 + line_end)
    ok, _status, rows, _note = _Search(tmp_path)._ripgrep_matching_lines(shutil.which("rg"), "NE+D", ["a.txt"])
    assert ok and len(rows) == 1
    assert rows[0].endswith(match + " [... 600 chars]")
    assert "\r" not in rows[0]


def test_the_python_probe_counts_matches_as_ripgrep_does(tmp_path):
    from harness.search_hints import PROBE_CASE_INSENSITIVE

    (tmp_path / "a.txt").write_text("ab ab\nzz\n", encoding="utf-8")
    search = _Search(tmp_path)
    # rg --count-matches gives 2 and 7 (probed with rg 15.2).
    assert search._python_probe_count("AB", ["."], PROBE_CASE_INSENSITIVE) == 2
    assert search._python_probe_count("B|", ["."], PROBE_CASE_INSENSITIVE) == 7


@pytest.mark.parametrize("data, query, count", [
    # rg --count-matches, probed with rg 15.2 (-U for the multi-line cases).
    (b"", "", 0),
    (b"", "x*", 0),
    (b"a\n", "x*", 2),
    (b"a\n", "a\n", 1),
    (b"a\n", "a\n$", 1),
])
def test_the_python_probe_counts_at_the_end_of_a_file(tmp_path, data, query, count):
    from harness.search_hints import PROBE_CASE_INSENSITIVE

    (tmp_path / "a.txt").write_bytes(data)
    assert _Search(tmp_path)._python_probe_count(query, ["."], PROBE_CASE_INSENSITIVE) == count


def test_a_warm_attach_retargets_to_the_attached_folder(monkeypatch):
    from harness.api.attach import AttachServices, attach_view

    calls = []

    class Runner:
        state_dir = "/s"

        def release_warm_acp(self, reason=None, cwd=None):
            calls.append(cwd)

    runner = Runner()
    holder = {}
    noop = lambda *a, **k: None  # noqa: E731
    svc = AttachServices(
        get_pilot=lambda: holder.get("p"), set_pilot=lambda p: holder.__setitem__("p", p),
        get_session=lambda: SimpleNamespace(state_dir=""), set_session=noop, cfg=SimpleNamespace(repo="/old/root"),
        runners=SimpleNamespace(get=lambda sid: runner, set_active_view=lambda sid, repo=None: None),
        sessions=None, pilot_swap_lock=None, bind_pilot_services=noop, build_conversational_pilot=noop,
        sync_pilot_session_id=noop, sessions_state_dir=lambda: "/s", diag=noop, apply_model_context_window=noop,
        freeze_pilot_meters_into_boot_carry=noop, runner_config_snapshot=noop, lock_already_held=True,
    )
    monkeypatch.setenv("HARNESS_REPO", "/old/root")
    attach_view("sid", svc, view_repo="/new/root")
    assert calls == ["/new/root"]


def test_a_null_in_the_config_file_gives_the_default(tmp_path, monkeypatch):
    path = tmp_path / "c.json"
    path.write_text('{"auto_verify": null, "browser_enabled": null, "driver": null}', encoding="utf-8")
    monkeypatch.setenv("HARNESS_CONFIG", str(path))
    for key in ("HARNESS_AUTO_VERIFY", "HARNESS_BROWSER", "HARNESS_BROWSER_ENABLED", "HARNESS_DRIVER"):
        monkeypatch.delenv(key, raising=False)
    cfg, default = HarnessConfig.from_env(), HarnessConfig()
    assert (cfg.auto_verify, cfg.browser_enabled, cfg.driver) == (
        default.auto_verify, default.browser_enabled, default.driver)


def test_a_long_server_name_keeps_a_hash_wire_name():
    from harness.mcp_client import mcp_wire_tool_name

    server = "s" * 50
    wire = mcp_wire_tool_name(server, "a.b")
    assert wire and len("mcp_%s__%s" % (server, wire)) <= 64
    assert wire != mcp_wire_tool_name(server, "a.c")
    assert mcp_wire_tool_name("s" * 60, "a.b") is None


@pytest.mark.skipif(not HAS_RG, reason="ripgrep not installed")
def test_a_forbidden_glob_matches_without_case(tmp_path):
    from harness.search_hints import PROBE_CASE_INSENSITIVE

    (tmp_path / "Dir").mkdir()
    (tmp_path / "Dir" / "z.txt").write_text("secret\n", encoding="utf-8")
    search = _Search(tmp_path)
    with mock.patch("harness.privacy_paths.load_forbidden_patterns", lambda state_dir=None: ["dir/**"]):
        assert search._ripgrep_probe_count(shutil.which("rg"), "SECRET", ["."], PROBE_CASE_INSENSITIVE) == 0
        assert search._ripgrep_matching_lines(shutil.which("rg"), "secret", ["."])[2] == []


def test_the_python_engine_drops_a_bom(tmp_path):
    (tmp_path / "a.txt").write_bytes(b"\xef\xbb\xbfimport x\n")
    assert _Search(tmp_path)._python_matching_lines("^import", ["."], 10)[2] == ["a.txt:1: import x"]


@pytest.mark.skipif(not HAS_RG, reason="ripgrep not installed")
def test_a_named_binary_file_gives_no_notice_row(tmp_path):
    (tmp_path / "b.bin").write_bytes(b"abc\0def foo\n")
    (tmp_path / "a.txt").write_text("x: binary file matches (found \"\\0\" byte around offset 3) foo\n", encoding="utf-8")
    rows = _Search(tmp_path)._ripgrep_matching_lines(shutil.which("rg"), "foo", ["b.bin", "a.txt"])[2]
    assert rows == ['a.txt:1:x: binary file matches (found "\\0" byte around offset 3) foo']


def test_a_zero_resource_wait_stays_zero(monkeypatch, tmp_path):
    monkeypatch.setenv("HARNESS_CONFIG", str(tmp_path / "none.json"))
    monkeypatch.setenv("HARNESS_RESOURCE_PRESSURE_WAIT_TIMEOUT_SEC", "0")
    assert HarnessConfig.from_env().resource_pressure_wait_timeout_sec == 0.0
    monkeypatch.delenv("HARNESS_RESOURCE_PRESSURE_WAIT_TIMEOUT_SEC")
    assert HarnessConfig.from_env().resource_pressure_wait_timeout_sec == 5.0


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


@pytest.mark.skipif(not HAS_RG, reason="ripgrep not installed")
@pytest.mark.parametrize("query", ["one\\rtwo", "one\rtwo", "one\\x{d}two"])
def test_a_query_that_names_a_cr_searches(tmp_path, query):
    (tmp_path / "c.txt").write_bytes(b"one\rtwo\nthree\n")
    ok, status, rows, _note = _Search(tmp_path)._ripgrep_matching_lines(shutil.which("rg"), query, ["c.txt"])
    assert (ok, status) == (True, "success") and rows == ["c.txt:1:one\rtwo"]


@pytest.mark.skipif(not HAS_RG, reason="ripgrep not installed")
def test_a_row_keeps_a_cr_that_is_line_text(tmp_path):
    (tmp_path / "a.txt").write_bytes(b"foo1\r\nfoo2\r\r\nfoo3\nfoo4\r")
    rows = _Search(tmp_path)._ripgrep_matching_lines(shutil.which("rg"), "foo", ["a.txt"])[2]
    assert rows == ["a.txt:1:foo1", "a.txt:2:foo2\r", "a.txt:3:foo3", "a.txt:4:foo4\r"]
    python_rows = _Search(tmp_path)._python_matching_lines("foo", ["."], 10)[2]
    assert [row.replace(": ", ":", 1) for row in python_rows] == rows


@pytest.mark.skipif(not HAS_RG, reason="ripgrep not installed")
@pytest.mark.parametrize("glob, expected", [
    ("*.py", ["b.py:1:foo"]),
    ("!*.py", ["a.txt:1:foo"]),
    ("*.md", []),
])
def test_the_glob_applies_to_a_named_file(tmp_path, glob, expected):
    (tmp_path / "a.txt").write_text("foo\n", encoding="utf-8")
    (tmp_path / "b.py").write_text("foo\n", encoding="utf-8")
    search = _Search(tmp_path)
    rows = search._ripgrep_matching_lines(shutil.which("rg"), "foo", ["a.txt", "b.py"], SearchOptions(glob=glob))[2]
    assert sorted(rows) == expected
    python_rows = search._python_matching_lines("foo", ["a.txt", "b.py"], 10, SearchOptions(glob=glob))[2]
    assert sorted(row.replace(": ", ":", 1) for row in python_rows) == expected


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


def test_a_linked_repository_gives_a_repo_path(tmp_path):
    real = tmp_path / "real"
    (real / "pkg").mkdir(parents=True)
    (real / "pkg" / "a.py").write_text("x\n", encoding="utf-8")
    link = tmp_path / "link"
    link.symlink_to(real)
    assert _Search(link)._repo_rel(str(real / "pkg" / "a.py")) == "pkg/a.py"


@pytest.mark.parametrize("query", ["x\\r$", "x\r"])
def test_a_cr_query_matches_a_crlf_line_in_the_python_engine(tmp_path, query):
    (tmp_path / "a.txt").write_bytes(b"x\r\ny\n")
    assert _Search(tmp_path)._python_matching_lines(query, ["."], 10)[2] == ["a.txt:1: x"]


def test_a_linked_file_keeps_its_own_name(tmp_path):
    (tmp_path / "data.txt").write_text("x\n", encoding="utf-8")
    (tmp_path / "link.py").symlink_to(tmp_path / "data.txt")
    assert _Search(tmp_path)._repo_rel("link.py") == "link.py"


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


@pytest.mark.skipif(not HAS_RG, reason="ripgrep not installed")
@pytest.mark.parametrize("encoding", ["utf-16-le", "utf-16-be"])
def test_the_python_engine_reads_utf16_with_a_bom(tmp_path, encoding):
    bom = b"\xff\xfe" if encoding.endswith("le") else b"\xfe\xff"
    (tmp_path / "a.txt").write_bytes(bom + "foo\nbar\n".encode(encoding))
    search = _Search(tmp_path)
    rg_rows = search._ripgrep_matching_lines(shutil.which("rg"), "bar", ["a.txt"])[2]
    py_rows = [row.replace(": ", ":", 1) for row in search._python_matching_lines("bar", ["a.txt"], 10)[2]]
    assert rg_rows == py_rows == ["a.txt:2:bar"]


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


def test_read_file_reads_utf16_with_a_bom(tmp_path):
    path = tmp_path / "u.txt"
    path.write_bytes(b"\xff\xfe" + "a\nb".encode("utf-16-le"))
    with _Search(tmp_path)._open_text(str(path)) as stream:
        assert stream.read() == "a\nb"


@pytest.mark.skipif(not HAS_RG, reason="ripgrep not installed")
@pytest.mark.parametrize("query", ["^[a[^b]]$", "^[^a[^b]]$", "^[x[a[^b]]]$"])
def test_a_negated_nested_class_matches_as_in_ripgrep(tmp_path, query):
    (tmp_path / "x.txt").write_text("a\nb\nc\n", encoding="utf-8")
    search = _Search(tmp_path)
    rg_rows = search._ripgrep_matching_lines(shutil.which("rg"), query, ["x.txt"])[2]
    py_rows = [row.replace(": ", ":", 1) for row in search._python_matching_lines(query, ["x.txt"], 10)[2]]
    assert rg_rows and py_rows == rg_rows


@pytest.mark.skipif(not HAS_RG, reason="ripgrep not installed")
def test_both_python_modes_keep_a_last_lone_cr(tmp_path):
    (tmp_path / "a.txt").write_bytes(b"xa\r")
    search = _Search(tmp_path)
    rg_rows = search._ripgrep_matching_lines(shutil.which("rg"), "xa", ["a.txt"])[2]
    single = search._python_matching_lines("xa", ["a.txt"], 10)[2]
    multi = search._python_matching_lines("xa(?:\\n)?", ["a.txt"], 10)[2]
    assert rg_rows == ["a.txt:1:xa\r"] and single == multi == ["a.txt:1: xa\r"]


def test_a_leading_double_star_also_matches_the_root():
    from harness.privacy_paths import pattern_matches

    assert pattern_matches(".env", "**/.env") and pattern_matches("a/.env", "**/.env")
    assert not pattern_matches("a/x.env", "**/.env")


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


def test_a_caret_member_after_a_nested_class_stays_a_member():
    import re
    regex = tool_dispatch._python_regex("^[[a]^]$")
    assert re.search(regex, "a") and re.search(regex, "^") and not re.search(regex, "b")


@pytest.mark.parametrize("query", ["[a-z&&[^aeiou]]", "\\pL", "[a-z--[b]]", "[a~~b]"])
def test_rust_only_syntax_gives_a_clear_note_in_the_fallback(tmp_path, query):
    (tmp_path / "a.txt").write_text("b\n", encoding="utf-8")
    ok, status, text = _Search(tmp_path)._python_matching_lines(query, ["a.txt"], 10)
    assert (ok, status) == (False, "invalid_arguments") and "needs ripgrep" in text


@pytest.mark.skipif(not HAS_RG, reason="ripgrep not installed")
@pytest.mark.parametrize("query", ["^[x[a-c]-z]$", "^[[a-c]-]$", "^[a-c[x]]$"])
def test_a_dash_next_to_a_nested_class_is_a_literal(tmp_path, query):
    (tmp_path / "x.txt").write_text("y\n-\nz\nx\nb\n", encoding="utf-8")
    search = _Search(tmp_path)
    rg_rows = search._ripgrep_matching_lines(shutil.which("rg"), query, ["x.txt"])[2]
    py_rows = [row.replace(": ", ":", 1) for row in search._python_matching_lines(query, ["x.txt"], 10)[2]]
    assert rg_rows and py_rows == rg_rows
