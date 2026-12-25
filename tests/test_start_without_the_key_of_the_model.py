"""The app opens when the saved model cannot load, so the user can put the key back."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from harness import local_models
from harness.config import HarnessConfig
from harness.session import Session

START = """
import json, harness.server as s
reply = next(iter([s._pilot.pilot.chat([])]))
print("REPLY " + json.dumps({"driver": s._cfg.driver, "error": reply.error, "preflight": s._pilot_preflight()}))
"""


@pytest.mark.parametrize("known", [True, False])
def test_the_app_starts_when_the_key_of_a_public_endpoint_is_gone(tmp_path, known):
    home = tmp_path / "home"
    folder = home / ".pmharness" / "local-models"
    folder.mkdir(parents=True)
    state = local_models.empty_state()
    state["externals"] = [local_models._normalize_external({
        "id": "ext", "name": "mine", "vendor": "custom", "base_url": "https://llm.example.com/v1",
        "models": ["m-1"], "kind": "public", "requires_key": True, "remote_accepted": True,
        "has_key": True, "healthy": True})] if known else []
    state["active_spec"] = "local:ext/m-1"
    (folder / local_models.STATE_FILENAME).write_text(json.dumps(state), encoding="utf-8")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("HARNESS_", "PUPPETMASTER_")) and not k.endswith(("_KEY", "_TOKEN"))}
    env.update(HOME=str(home), USERPROFILE=str(home), HARNESS_STATE_DIR=str(home / ".pmharness"),
               HARNESS_DRIVER="local:ext/m-1", PYTHONPATH=str(Path(__file__).parents[1]))
    done = subprocess.run([sys.executable, "-c", START], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120)
    lines = [line for line in done.stdout.splitlines() if line.startswith("REPLY ")]
    assert lines, done.stderr[-2000:]
    reply = json.loads(lines[0][6:])
    assert reply["error"] and reply["preflight"]
    assert ("requires an API key" if known else "is not usable") in reply["error"]


def test_a_change_of_the_model_still_reports_that_it_cannot_load(monkeypatch):
    from harness.providers import ProviderError  # Here: another test can load the module again.

    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    config = HarnessConfig(driver="nowhere:none")
    with pytest.raises(ProviderError):
        Session(config)
    assert "nowhere:none" in Session(config, needs_model=False).driver.chat([]).error
