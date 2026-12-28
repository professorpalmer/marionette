from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest

from harness.tool_timeout import (
    TOOL_TIMEOUT,
    declared_timeout_ms,
    invoke_do,
    run_with_tool_deadline,
)
from pmharness.drivers.abort import RequestAbort, RequestAborted, attach, request_scope


def _session():
    return SimpleNamespace(_cancel=threading.Event(), _interrupt_requested=False)


def test_inner_timeout_kinds_declare_nothing():
    for kind in (
        "run_command",
        "run_command_batch",
        "run_ipython",
        "run_swarm",
        "run_implement",
        "run_parallel",
        "route_task",
    ):
        assert declared_timeout_ms(kind) is None


def test_network_tools_declare_a_budget():
    for kind in (
        "web_fetch",
        "web_search",
        "read_pdf",
        "search_codegraph",
        "search_files",
        "call_mcp",
        "query_wiki",
    ):
        budget = declared_timeout_ms(kind)
        assert budget is not None
        assert budget > 0


def test_invoke_do_maps_only_this_wrapper_expiry(monkeypatch):
    monkeypatch.setenv("HARNESS_TOOL_TIMEOUT_WEB_SEARCH_MS", "40")
    session = _session()
    act = SimpleNamespace(kind="web_search")

    def _slow():
        time.sleep(0.2)
        return (True, "ok", "late")

    triple = invoke_do(session, act, _slow)
    assert triple[0] is False
    assert triple[1] == TOOL_TIMEOUT
    assert "40ms" in triple[2]
    assert not session._cancel.is_set()


def test_user_stop_is_not_remapped_to_tool_timeout():
    session = _session()
    session._interrupt_requested = True
    session._cancel.set()

    def _already_cancelled():
        return (False, "cancelled", "user stop")

    result, timed_out = run_with_tool_deadline(
        session, "web_search", _already_cancelled, timeout_ms=20,
    )
    assert timed_out is None
    assert result[1] == "cancelled"


def test_inner_command_timeout_status_stays_honest():
    session = _session()

    def _command():
        return (False, "timeout", "command timed out")

    result, timed_out = run_with_tool_deadline(session, "run_command", _command)
    assert timed_out is None
    assert result == (False, "timeout", "command timed out")


def test_no_budget_does_not_arm_a_timer():
    session = _session()
    called = []

    def _fn():
        called.append(True)
        return (True, "ok", "x")

    result, timed_out = run_with_tool_deadline(session, "read_file", _fn)
    assert timed_out is None
    assert result[0] is True
    assert called == [True]


def test_the_limit_closes_only_its_own_request():
    turn, closed = RequestAbort(), []

    def fetch():
        gone = threading.Event()
        attach(lambda: (closed.append("fetch"), gone.set()))
        assert gone.wait(10)
        raise RequestAborted("cut")

    with request_scope(turn):
        attach(lambda: closed.append("other"))
        assert run_with_tool_deadline(_session(), "web_fetch", fetch, 50) == (None, 50)
        assert closed == ["fetch"] and not turn.aborted


@pytest.mark.parametrize("before", [True, False])
def test_a_stop_is_no_time_limit(before):
    turn = RequestAbort()

    def fetch():
        gone = threading.Event()
        try:
            attach(gone.set)
            turn.abort()
        except RequestAborted:
            pass
        assert gone.wait(10)
        return "stopped"

    with request_scope(turn):
        if before:
            turn.abort()
        assert run_with_tool_deadline(_session(), "web_fetch", fetch, 60_000) == ("stopped", None)


def test_an_error_before_the_limit_stays():
    def fail():
        raise ValueError("callback failure")

    with pytest.raises(ValueError, match="callback failure"):
        run_with_tool_deadline(_session(), "web_search", fail, 60_000)


def test_reads_at_the_same_time_each_have_their_own_limit():
    session, out = _session(), {}

    def search():
        return "cancelled" if session._cancel.wait(0.6) else "found"

    def fetch():
        time.sleep(0.4)
        return "page"

    calls = {"search": (search, 5000), "one": (fetch, 100), "two": (fetch, 100)}
    threads = [
        threading.Thread(target=lambda n=n, c=c: out.update({n: run_with_tool_deadline(session, "web_fetch", *c)}))
        for n, c in calls.items()]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert out == {"search": ("found", None), "one": ("page", 100), "two": ("page", 100)}
