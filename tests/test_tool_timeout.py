from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest

from harness.tool_timeout import (
    TOOL_TIMEOUT,
    invoke_do,
    run_with_tool_deadline,
)
from pmharness.drivers.abort import RequestAbort, RequestAborted, attach, request_scope


def _session():
    return SimpleNamespace(_cancel=threading.Event(), _interrupt_requested=False)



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
