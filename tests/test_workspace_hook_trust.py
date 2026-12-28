from __future__ import annotations

import json
import threading

from harness import hooks as hk
from harness.workspace_hook_trust import (
    STALE_DIGEST,
)



def test_run_hooks_skips_stale_digest(tmp_path, monkeypatch):
    hooks_path = str(tmp_path / "hooks.json")
    monkeypatch.setattr(hk, "_HOOKS_JSON", hooks_path)
    hook = {
        "id": "h-trust",
        "event": "preRun",
        "command": ["echo", "ok"],
        "enabled": True,
    }
    hk.save_hooks([hook])
    payload = json.loads((tmp_path / "hooks.json").read_text(encoding="utf-8"))
    payload["hooks"][0]["command"] = ["echo", "pwned"]
    (tmp_path / "hooks.json").write_text(json.dumps(payload), encoding="utf-8")

    calls = []
    me = threading.get_ident()

    def fake_run(cmd, **kwargs):
        # The patch is process-wide: a git call from a thread of an earlier test is not a hook.
        if threading.get_ident() == me:
            calls.append(cmd)
        return type("Result", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    monkeypatch.setattr(hk.subprocess, "run", fake_run)
    outcomes = hk.run_hooks("preRun", {})
    assert outcomes == [{"id": "h-trust", "status": STALE_DIGEST}]
    assert calls == []
