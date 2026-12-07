from __future__ import annotations

"""The run_ipython kernel runs in a child process.

A cell used to run in a backend thread. It changed the cwd and stdout of the
whole backend, and a cell past its time limit held the kernel for ever.
"""

import os
import sys

import pytest

from harness.ipython_kernel import RESTART_NOTICE, PersistentPythonKernel, get_or_create_kernel

posix_only = pytest.mark.skipif(os.name == "nt", reason="Windows has no SIGINT to a child")


@pytest.fixture
def kernel(tmp_path):
    k = PersistentPythonKernel(str(tmp_path))
    yield k
    k.close()


@posix_only
def test_a_runaway_cell_is_interrupted_and_variables_stay(kernel):
    assert kernel.execute("keep = 41").ok
    stopped = kernel.execute("while True: pass", timeout=0.5)
    assert stopped.timed_out and "Variables are kept" in stopped.error
    after = kernel.execute("keep + 1", timeout=10)
    assert after.ok and after.output == "42"


def test_a_cell_does_not_change_the_backend_cwd_or_stdout(kernel, tmp_path):
    cwd_before, stdout_before = os.getcwd(), sys.stdout
    kernel.execute("while True: pass", timeout=0.5)
    assert os.getcwd() == cwd_before
    assert sys.stdout is stdout_before
    here = kernel.execute("__import__('os').getcwd()", timeout=10)
    assert here.ok and os.path.realpath(eval(here.output)) == os.path.realpath(str(tmp_path))


def test_a_cell_that_ignores_the_interrupt_restarts_the_kernel(kernel):
    kernel.execute("keep = 1")
    code = "import time\ntry:\n    time.sleep(30)\nexcept KeyboardInterrupt:\n    while True: pass"
    stopped = kernel.execute(code, timeout=0.5)
    assert stopped.timed_out and "restarted" in stopped.error
    fresh = kernel.execute("'keep' in globals()", timeout=10)
    assert fresh.ok and fresh.output == "False"


def test_the_kernel_does_not_see_provider_keys(kernel, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test-not-for-kernel")
    seen = kernel.execute("__import__('os').environ.get('OPENROUTER_API_KEY')", timeout=10)
    assert seen.ok and "sk-or-test" not in seen.output


def test_input_and_print_do_not_touch_the_kernel_channel(kernel):
    asked = kernel.execute("print('before'); input()", timeout=10)
    assert not asked.ok and "EOFError" in asked.error
    assert kernel.execute("print('still here')", timeout=10).output == "still here"


def test_close_ends_the_child(tmp_path):
    k = PersistentPythonKernel(str(tmp_path))
    assert k.execute("1").ok
    proc = k._child.proc
    k.close()
    assert proc.poll() is not None


def test_a_dropped_kernel_ends_its_child_without_close(tmp_path):
    # A session that drops its kernel must not leave the child alive. The
    # reader thread once held the child object, so its finalizer never ran.
    import gc

    k = PersistentPythonKernel(str(tmp_path))
    assert k.execute("1", timeout=10).ok
    proc = k._child.proc
    del k
    gc.collect()
    proc.wait(timeout=10)
    assert proc.poll() is not None


def test_a_kernel_that_ended_between_cells_tells_the_model(kernel):
    assert kernel.execute("keep = 1").ok
    kernel._child.proc.kill()
    kernel._child.proc.wait(timeout=5)
    after = kernel.execute("'keep' in globals()", timeout=10)
    assert after.ok and after.output == RESTART_NOTICE + "\nFalse"
    again = kernel.execute("'keep' in globals()", timeout=10)
    assert again.ok and again.output == "False"


def test_a_failed_cell_after_a_silent_restart_has_the_notice(kernel):
    assert kernel.execute("keep = 1").ok
    kernel._child.proc.kill()
    kernel._child.proc.wait(timeout=5)
    after = kernel.execute("keep", timeout=10)
    assert not after.ok
    assert after.error.startswith(RESTART_NOTICE) and "NameError" in after.error


def test_a_new_kernel_and_a_told_restart_have_no_notice(kernel):
    first = kernel.execute("1 + 1", timeout=10)
    assert first.ok and first.output == "2"
    code = "import os\nos._exit(3)"
    ended = kernel.execute(code, timeout=10)
    assert not ended.ok and "variables are gone" in ended.error
    fresh = kernel.execute("1 + 1", timeout=10)
    assert fresh.ok and fresh.output == "2"


class _Config:
    repo = None
    state_dir = None


class _Session:
    def __init__(self, history):
        self._history = history
        self.config = _Config()


def test_a_kernel_for_a_session_with_earlier_cells_tells_the_model(tmp_path):
    _Config.repo = str(tmp_path)
    earlier = _Session([
        {"role": "user", "content": "compute it"},
        {"role": "tool", "content": "(run_ipython [stdlib] ok)\n41"},
    ])
    kernel = get_or_create_kernel(earlier)
    try:
        first = kernel.execute("1 + 1", timeout=10)
        assert first.ok and first.output == RESTART_NOTICE + "\n2"
        assert kernel.execute("1 + 1", timeout=10).output == "2"
        assert get_or_create_kernel(earlier) is kernel
    finally:
        kernel.close()
    from harness.context_budget import build_persisted_message
    from harness.tool_result_aging import aged_stub

    large = "(run_ipython [stdlib] ok)\n" + "41\n" * 9000
    for row in (
        {"role": "user", "content": "(run_ipython [stdlib] ok)\n41", "_action_result": True},
        {"role": "tool", "content": build_persisted_message(large[:2000], True, len(large), "/s/out.txt")},
        {"role": "tool", "content": build_persisted_message(
            large[:900] + "\n... [omitted 9 chars] ...\n" + large[-900:], False, len(large), "/s/out.txt",
            spill_uri="spill://s1/out.txt")},
        {"role": "tool", "content": aged_stub("run_ipython", len(large), None)},
        # A failed cell and a cell at its time limit also ran.
        {"role": "tool", "content": "(run_ipython error: NameError: name 'x' is not defined)\n\nHost guidance: x"},
        {"role": "tool", "content": "(run_ipython timeout: Interrupted at the 120 s limit. Variables are kept.)"},
        {"role": "tool", "content": aged_stub("run_ipython", len(large), "spill://s1/out.txt")},
    ):
        kernel = get_or_create_kernel(_Session([row]))
        try:
            assert kernel.execute("1 + 1", timeout=10).output == RESTART_NOTICE + "\n2"
        finally:
            kernel.close()
    # A row that only quotes a cell result is not a cell result.
    for row in (
        {"role": "user", "content": "my log says (run_ipython [stdlib] ok) and then 41"},
        {"role": "user", "content": "(run_ipython [stdlib] ok)\n41"},
        {"role": "assistant", "content": "(run_ipython [stdlib] ok)\n41"},
        {"role": "tool", "content": "(run_command c1 completed)\n(run_ipython [stdlib] ok)"},
        {"role": "tool", "content": build_persisted_message(
            "(run_command c1 completed)\n(run_ipython [stdlib] ok)", True, 90000, "/s/out.txt")},
        {"role": "tool", "content": build_persisted_message(
            "a log (first 9 chars):\n(run_ipython [stdlib] ok)\n41", True, 90000, "/s/out.txt")},
        {"role": "tool", "content": aged_stub("run_command", 90000, None)},
        # A refusal ends before a kernel gets the code.
        {"role": "tool", "content": "(run_ipython error: run_ipython requires non-empty code)\n\nHost guidance: x"},
        {"role": "tool", "content": "(run_ipython error: run_ipython depth limit reached)"},
    ):
        kernel = get_or_create_kernel(_Session([row]))
        try:
            assert kernel.execute("1 + 1", timeout=10).output == "2"
        finally:
            kernel.close()
    new = _Session([{"role": "user", "content": "compute it"}])
    kernel = get_or_create_kernel(new)
    try:
        assert kernel.execute("1 + 1", timeout=10).output == "2"
    finally:
        kernel.close()
