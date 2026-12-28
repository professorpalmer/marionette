"""ToolDispatchMixin per-tool handlers.

Covers Wave 1 chat-loop resilience: `_do_run_command` must surface
``run_cancellable`` status (ok/cancelled/timeout/truncated/error) instead of
flattening every finished process into success.
"""

from types import SimpleNamespace
from unittest.mock import patch

from harness.pilot import PilotAction
from harness.tool_dispatch import ToolDispatchMixin


def _dispatch_session(tmp_repo="/repo"):
    """Minimal ToolDispatchMixin host with the fields `_do_run_command` reads."""
    return SimpleNamespace(
        config=SimpleNamespace(repo=tmp_repo),
        _auto_mode=False,
        _auto_command_guard=False,
        _cancel=None,
        _do_run_command=ToolDispatchMixin._do_run_command,
    )



def test_do_run_command_timeout_is_not_success():
    session = _dispatch_session()
    act = PilotAction(kind="run_command", command="sleep 30")
    with patch(
        "harness.command_policy.run_cancellable",
        return_value=("partial\n\n[TimeoutExpired after 1 seconds]", -1, "timeout"),
    ):
        ok, status, val = ToolDispatchMixin._do_run_command(session, act)
    assert ok is False
    assert status == "timeout"
    assert val["status"] == "timeout"
    assert val["exit_code"] == -1
    assert "partial" in val["output"]
    assert val["cwd"] == "/repo"
