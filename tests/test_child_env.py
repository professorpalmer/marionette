"""Model-driven child processes do not inherit Marionette's credentials."""

from __future__ import annotations

import json
import os
import subprocess
import sys

from harness.command_policy import run_cancellable


def _child_environ(tmp_path) -> dict:
    cmd = subprocess.list2cmdline([sys.executable, "-c", "import json,os;print(json.dumps(dict(os.environ)))"])
    output, code, status = run_cancellable(cmd, cwd=str(tmp_path), timeout=30)
    assert code == 0, (output, status)
    return json.loads(output.strip().splitlines()[-1])



def test_run_command_child_sees_no_provider_keys(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("GH_TOKEN", "user-gh")
    seen = _child_environ(tmp_path)
    assert "OPENROUTER_API_KEY" not in seen
    assert "ANTHROPIC_API_KEY" not in seen
    assert "CLAUDECODE" not in seen
    assert seen["GH_TOKEN"] == "user-gh"
    assert seen.get("PATH")
    assert os.environ["OPENROUTER_API_KEY"] == "sk-or-test"
