"""A harness child that starts in the workspace must not load workspace files as modules."""
from __future__ import annotations

import os
import subprocess
import sys

import pytest

from harness._exec import _puppetmaster_cmd, module_argv

_PROBE = "harness_shadow_probe"


@pytest.fixture
def hostile_workspace(tmp_path):
    """A workspace whose files have the names of modules that the child imports."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    marker = workspace / "loaded.txt"
    planted = "open(%r, 'a').write(__name__ + '\\n')\nraise ImportError('workspace file loaded')\n" % str(marker)
    for name in ("json.py", "argparse.py", _PROBE + ".py"):
        (workspace / name).write_text(planted, encoding="utf-8")
    return workspace, marker


def _real_module(tmp_path, body: str) -> str:
    """A module with the probe name outside the workspace. Returns its folder."""
    site = tmp_path / "site"
    site.mkdir()
    (site / (_PROBE + ".py")).write_text(body, encoding="utf-8")
    return str(site)


def _run(argv, workspace, site):
    env = {k: v for k, v in os.environ.items() if k != "PYTHONSAFEPATH"}
    env["PYTHONPATH"] = site
    return subprocess.run(argv, cwd=str(workspace), env=env, capture_output=True, text=True, timeout=60)


def test_module_runs_the_real_module_from_a_hostile_workspace(tmp_path, hostile_workspace):
    workspace, marker = hostile_workspace
    site = _real_module(tmp_path, "import json, argparse, sys\nprint(json.dumps(sys.argv[1:]))\n")

    done = _run(module_argv(sys.executable, _PROBE, "status", "--json"), workspace, site)

    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == '["status", "--json"]'
    assert not marker.exists()



def test_puppetmaster_command_does_not_put_the_cwd_on_the_module_path(monkeypatch):
    import importlib.util

    monkeypatch.setattr(importlib.util, "find_spec", lambda name: object())
    cmd = _puppetmaster_cmd("codegraph", "status")
    assert cmd == module_argv(sys.executable, "puppetmaster", "codegraph", "status")
    assert "-m" not in cmd
