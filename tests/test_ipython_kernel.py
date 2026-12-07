"""Persistent run_ipython kernel — hermetic tests (stdlib fallback, no IPython required)."""
from __future__ import annotations

import pytest

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.ipython_kernel import PersistentPythonKernel, get_or_create_kernel
from harness.pilot import PilotAction, build_tools_schema, from_wire
from harness.tool_capabilities import plan_mode_blocks
from harness.tool_dispatch import ToolDispatchMixin


def test_run_ipython_in_tools_schema():
    names = {
        e["function"]["name"]
        for e in build_tools_schema()
        if e.get("type") == "function" and "function" in e
    }
    assert "run_ipython" in names
    assert "run_command" in names


def test_from_wire_run_ipython_code_alias():
    act = from_wire("run_ipython", {"code": "x = 1"})
    assert act.kind == "run_ipython"
    assert act.content == "x = 1"


def test_run_ipython_requires_code():
    try:
        PilotAction(kind="run_ipython", content="").validate()
        assert False, "expected PilotError"
    except Exception as exc:
        assert "code" in str(exc).lower() or "content" in str(exc).lower()


def test_plan_mode_skips_run_ipython():
    assert plan_mode_blocks("run_ipython")


@pytest.fixture
def kernel(tmp_path):
    k = PersistentPythonKernel(str(tmp_path))
    yield k
    k.close()


@pytest.fixture
def session(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    cfg = HarnessConfig(
        driver="stub-oracle-v2",
        state_dir=str(tmp_path / "state"),
        repo=str(repo),
    )
    s = ConversationalSession(cfg)
    yield s
    k = getattr(s, "_ipython_kernel", None)
    if k is not None:
        k.close()


def test_kernel_state_persists_across_executions(kernel):
    r1 = kernel.execute("a = 41")
    assert r1.ok, r1.error
    r2 = kernel.execute("a + 1")
    assert r2.ok, r2.error
    assert "42" in r2.output


def test_kernel_print_and_error(kernel):
    r = kernel.execute("print('hi')")
    assert r.ok
    assert "hi" in r.output
    bad = kernel.execute("raise ValueError('boom')")
    assert not bad.ok
    assert "boom" in (bad.error + bad.output)


def test_session_kernel_shared(session):
    k1 = get_or_create_kernel(session)
    k1.execute("shared = 'yes'")
    k2 = get_or_create_kernel(session)
    assert k1 is k2
    r = k2.execute("shared")
    assert r.ok and "yes" in r.output


def test_do_run_ipython_dispatch(session):
    # Bind mixin method explicitly (MRO already includes it on ConversationalSession).
    act = PilotAction(kind="run_ipython", content="2 + 2")
    ok, status, val = ToolDispatchMixin._do_run_ipython(session, act)
    assert ok and status == "success"
    assert isinstance(val, dict)
    assert "4" in val.get("output", "")


def test_a_new_kernel_after_an_earlier_cell_in_history_tells_the_model(session):
    from harness.ipython_kernel import RESTART_NOTICE
    from harness.send_loop_phases import dispatch_local_action

    first = PilotAction(kind="run_ipython", content="keep = 41")
    list(dispatch_local_action(session, first, "a-cell-1", False, []))
    # A backend restart: the session has its history, and the kernel is new.
    session._ipython_kernel.close()
    second = PilotAction(kind="run_ipython", content="'keep' in globals()")
    list(dispatch_local_action(session, second, "a-cell-2", False, []))
    assert RESTART_NOTICE + "\nFalse" in str(session._history[-1].get("content"))
