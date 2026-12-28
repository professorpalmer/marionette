"""Persistent run_ipython kernel — hermetic tests (stdlib fallback, no IPython required)."""
from __future__ import annotations

import pytest

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.ipython_kernel import PersistentPythonKernel
from harness.pilot import PilotAction
from harness.tool_dispatch import ToolDispatchMixin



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
