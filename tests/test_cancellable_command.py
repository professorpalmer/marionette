"""Tests for the cancellable command runner. The gap it closes: subprocess.run
blocks the thread uninterruptibly, so a user Stop could not kill a long/unbounded
command. run_cancellable polls a cancel event and kills the whole process group.
"""
import sys
import threading
import time


from harness.command_policy import run_cancellable


def _sleep_cmd(seconds, then_echo=None):
    """A long-running command that works under both /bin/sh and cmd.exe.

    POSIX `sleep` doesn't exist on Windows, and cmd has no `;` chaining --
    a Python one-liner via the current interpreter behaves identically on
    both, so these tests exercise the real kill path everywhere.
    """
    body = f"import time; time.sleep({seconds})"
    if then_echo:
        body += f"; print({then_echo!r})"
    return f'"{sys.executable}" -c "{body}"'



def test_stale_preset_cancel_does_not_kill_fresh_command():
    """A cancel flag already set at launch is stale (sibling-stream poison /
    leftover interrupt), NOT a stop aimed at this command. The runner must ignore
    it and let the command complete, instead of instakilling it and mislabeling
    the output "[interrupted by user]". This is the regression that made every
    shell command die while file reads (which never consult the flag) worked."""
    ev = threading.Event()
    ev.set()  # poisoned BEFORE the command runs
    # Must outlive one poll interval (0.1s) so the runner actually reaches its
    # cancel check -- a sub-0.1s command finishes first and never exercises the
    # race, so it cannot distinguish level- from edge-triggered behavior.
    out, code, status = run_cancellable(_sleep_cmd(0.3, then_echo="alive"), timeout=10, cancel_event=ev)
    assert status == "ok", f"stale pre-set flag wrongly cancelled: {status}"
    assert code == 0
    assert "alive" in out
    assert "interrupted by user" not in out


def test_a_stop_after_a_stale_flag_clears_still_stops():
    ev = threading.Event()
    ev.set()  # stale at launch

    def stop_later():
        time.sleep(0.4)
        ev.clear()  # the next turn clears the flag
        time.sleep(0.4)
        ev.set()  # a real Stop

    threading.Thread(target=stop_later, daemon=True).start()
    started = time.monotonic()
    _out, _code, status = run_cancellable(_sleep_cmd(10, then_echo="alive"), timeout=30, cancel_event=ev)
    assert status == "cancelled"
    assert time.monotonic() - started < 5






def test_run_cancellable_required_unavailable_fails_closed(monkeypatch):
    """required mode must fail before spawn when no sandbox backend exists."""
    from harness import os_sandbox

    os_sandbox.reset_probe_cache()
    monkeypatch.setenv("HARNESS_OS_SANDBOX", "required")
    monkeypatch.setattr(
        os_sandbox,
        "detect_sandbox_capability",
        lambda *a, **k: os_sandbox.SandboxCapability("test", None, False),
    )
    out, code, status = run_cancellable("echo should_not_run", timeout=10)
    assert status == "error"
    assert code == -1
    assert "required" in out.lower()
    assert "should_not_run" not in out
