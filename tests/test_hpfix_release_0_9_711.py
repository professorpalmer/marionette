"""Faults that the v0.9.711 release audit confirmed. Each test fails on the code before its fix."""
from __future__ import annotations

import io
import shutil
import threading
import types
from types import SimpleNamespace
from unittest import mock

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
    assert tool_dispatch._rg_query("x[\n]y", False) == (["--multiline"], "x[\\n]y")
    assert tool_dispatch._rg_query("a\nb", False) == (["--multiline"], "a(?:\\r?\\n)b")
    assert tool_dispatch._rg_query("a.b", False) == ([], "a.b")


@pytest.mark.parametrize("query, gap, multiline", [
    ("NEEDLE|zz\nq", "NEEDLE", True),
    ("[[:space:]]foo", " foo", False),
])
def test_a_clipped_row_shows_the_match(tmp_path, query, gap, multiline):
    line = "x" * 600 + gap + "y" * 600
    (tmp_path / "a.txt").write_text(line + "\nq\n", encoding="utf-8")
    out = _Search(tmp_path)._window_clipped_rows([_clipped_row("a.txt", line)], query,
                                                 SearchOptions(), False, multiline)
    assert gap in out[0]


@pytest.mark.skipif(not HAS_RG, reason="ripgrep not installed")
def test_an_escaped_newline_in_a_regex_matches_across_lines(tmp_path):
    (tmp_path / "a.txt").write_text("foo\nbar\nother\n", encoding="utf-8")
    ok, status, rows, _note = _Search(tmp_path)._ripgrep_matching_lines(shutil.which("rg"), "foo\\nbar", ["."])
    assert (ok, status) == (True, "success")
    assert any("foo" in row for row in rows)


def test_the_message_for_a_literal_newline_is_a_regex_failure():
    detail = 'ripgrep failed with code 2: rg: the literal "\\n" is not allowed in a regex'
    assert tool_dispatch._is_regex_parse_failure((False, "exception", detail, ""))
