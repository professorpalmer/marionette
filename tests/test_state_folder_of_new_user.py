"""A new user of the packaged app has the chats in ``~/.pmharness`` itself. A ``state`` folder that appears
later (``harness gui`` in a terminal) hid all of them."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PROBE = """import harness.config, harness.command_allowlist as c, harness.credential_pool as p, harness.seal as l, os
print(harness.config.default_state_dir(), l.state_dir(), c._state_dir(), os.path.dirname(p._pool_path()), sep="\\n")
from harness import backend_restart_signal, diag_bundle, os_sandbox, schedule_store, wiki_config
test = os.environ.pop("PYTEST_CURRENT_TEST", None)  # With it, the schedules of a test go to a temp folder.
print(os.path.dirname(schedule_store.default_db_path()))
if test:
    os.environ["PYTEST_CURRENT_TEST"] = test
print(diag_bundle._state_root(), backend_restart_signal._signal_dir(), os.path.dirname(wiki_config._path()), sep="\\n")
print(os.path.samefile(os_sandbox._resolve_state_dir({}), harness.config.default_state_dir()))
import harness.server as s
print(s._cfg.state_dir, s._state_home(), sep="\\n")
"""


def _state_dirs(home: Path) -> list:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("HARNESS_", "PMHARNESS_", "PUPPETMASTER_"))}
    env.update(HOME=str(home), USERPROFILE=str(home), PYTHONPATH=str(ROOT))
    out = subprocess.run([sys.executable, "-c", PROBE], env=env, cwd=home, capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-2000:]
    lines = out.stdout.splitlines()
    lines.remove("True")  # The sandbox has the real path, which can have another spelling.
    return [os.path.normpath(line) for line in lines]


@pytest.mark.parametrize("in_root,in_state,want", [
    (True, False, "."),
    (True, True, "state"),
    (False, False, "state"),
])
def test_the_backend_opens_the_folder_with_the_chats(tmp_path, in_root, in_state, want):
    root = tmp_path / ".pmharness"
    (root / "state").mkdir(parents=True)
    for folder, has in ((root, in_root), (root / "state", in_state)):
        if has:
            (folder / "harness_sessions.json").write_text(json.dumps({"sessions": [], "active": ""}), encoding="utf-8")
    assert _state_dirs(tmp_path) == [os.path.normpath(str(root / want))] * 10
