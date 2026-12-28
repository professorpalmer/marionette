from __future__ import annotations

"""The run_ipython kernel runs in a child process.

A cell used to run in a backend thread. It changed the cwd and stdout of the
whole backend, and a cell past its time limit held the kernel for ever.
"""

import os

import pytest

from harness.ipython_kernel import PersistentPythonKernel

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



def test_the_kernel_does_not_see_provider_keys(kernel, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test-not-for-kernel")
    seen = kernel.execute("__import__('os').environ.get('OPENROUTER_API_KEY')", timeout=10)
    assert seen.ok and "sk-or-test" not in seen.output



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



def test_a_new_kernel_and_a_told_restart_have_no_notice(kernel):
    first = kernel.execute("1 + 1", timeout=10)
    assert first.ok and first.output == "2"
    code = "import os\nos._exit(3)"
    ended = kernel.execute(code, timeout=10)
    assert not ended.ok and "variables are gone" in ended.error
    fresh = kernel.execute("1 + 1", timeout=10)
    assert fresh.ok and fresh.output == "2"
