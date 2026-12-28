"""Tests for the generalized PATH sanitizer that demotes .app/Contents/
entries to the tail of PATH for ALL Marionette-spawned subprocesses.

Root cause background: when the Electron host (Cursor.app, VS Code.app, ...)
launches the Python backend, its bundled runtimes (node, python, helpers)
live under `/Applications/<App>.app/Contents/...` and end up on PATH ahead of
clean system prefixes. Spawning those cross-app binaries triggers the macOS
TCC "wants to access data from other apps" prompt and pulls in foreign
runtimes. The `sanitized_path()` / `sanitized_env()` helpers MOVE (not
delete) those entries to the end so clean prefixes win but nothing that only
lives inside a bundle becomes unrunnable.
"""

import os

from harness._exec import sanitized_path, sanitized_env


CURSOR_HELPERS = "/Applications/Cursor.app/Contents/Resources/app/resources/helpers"
CURSOR_BIN = "/Applications/Cursor.app/Contents/MacOS"
HOMEBREW = "/opt/homebrew/bin"
USR_BIN = "/usr/bin"
USR_LOCAL_BIN = "/usr/local/bin"


def _join(*parts: str) -> str:
    return os.pathsep.join(parts)



def test_sanitized_path_empty_and_none_do_not_raise():
    """Empty / None inputs are handled without raising."""
    assert sanitized_path("") == ""
    # None means "use os.environ['PATH']" -- must not raise regardless of
    # what the ambient PATH is.
    result = sanitized_path(None)
    assert isinstance(result, str)



# -- sanitized_env ---------------------------------------------------------


def test_sanitized_env_returns_copy_with_sanitized_path():
    src = {
        "PATH": _join(HOMEBREW, CURSOR_HELPERS, USR_BIN),
        "FOO": "bar",
        "HOME": "/tmp/whatever",
    }
    out = sanitized_env(src)

    assert isinstance(out, dict)
    # It's a real copy, not the same object.
    assert out is not src
    # Non-PATH keys are preserved verbatim.
    assert out["FOO"] == "bar"
    assert out["HOME"] == "/tmp/whatever"
    # PATH is sanitized.
    assert out["PATH"].split(os.pathsep) == [HOMEBREW, USR_BIN, CURSOR_HELPERS]
