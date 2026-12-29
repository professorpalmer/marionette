"""File-tool path arguments: ``~`` expansion and refusal text.

Each native file tool expands a leading ``~`` once at the tool boundary and
runs the scope checks on the expanded path. Before, ``~/x`` joined the
workspace, passed the scope check, and then failed (rg got the literal string)
or wrote into ``<workspace>/~/x``.
"""

import json
import os
from dataclasses import dataclass

import pytest

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.pilot import PilotAction


@pytest.fixture
def home_ws(tmp_path, monkeypatch):
    """HOME is tmp_path/home; the workspace is ~/ws; ~/other is outside it."""
    home = tmp_path / "home"
    ws = home / "ws"
    other = home / "other"
    (ws / "notes").mkdir(parents=True)
    other.mkdir()
    (ws / "notes" / "a.txt").write_text("needle in ws\n", encoding="utf-8")
    (other / "b.txt").write_text("needle in other\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    cfg = HarnessConfig(repo=str(ws), swarm_adapter="demo", state_dir=str(tmp_path / "state"))
    return ConversationalSession(cfg), ws, other



@pytest.mark.parametrize("mode", ["off", "auto", "required"])
@pytest.mark.parametrize("kind", ["write_file", "edit_file", "hash_edit"])
def test_writes_outside_workspace_stay_refused_after_expansion(home_ws, monkeypatch, kind, mode):
    monkeypatch.setenv("HARNESS_HASH_EDIT", "1")
    monkeypatch.setenv("HARNESS_OS_SANDBOX", mode)
    session, ws, other = home_ws
    act = PilotAction(
        kind=kind,
        path="~/other/b.txt",
        content="x",
        old_str="needle",
        new_str="pin",
        arguments={"ops": [{"op": "delete", "start_line": 1, "anchor": "x"}]},
    )
    ok, status, val = getattr(session, f"_do_{kind}")(act)
    assert not ok and status == "path_traversal"
    assert "Outside the file tool workspace" in val
    assert (other / "b.txt").read_text(encoding="utf-8") == "needle in other\n"
    assert not (ws / "~").exists()



SANDBOX_MODES = ["off", "auto", "required"]


@pytest.mark.parametrize("mode", SANDBOX_MODES)
def test_outside_read_works_in_every_sandbox_mode(home_ws, monkeypatch, mode):
    """Read tools match the shell, which no sandbox mode limits for reads."""
    monkeypatch.setenv("HARNESS_OS_SANDBOX", mode)
    session, _ws, other = home_ws
    ok, status, val = session._do_read_file(PilotAction(kind="read_file", path=str(other / "b.txt")))
    assert ok and "needle in other" in val, (status, val)
    ok, status, val = session._do_list_dir(PilotAction(kind="list_dir", path="~/other"))
    assert ok and "b.txt" in val[1], (status, val)
    act = PilotAction(kind="search_files", query="needle", arguments={"path": "~/other"})
    ok, status, val = session._do_search_files(act)
    assert ok and "needle in other" in val, (status, val)


@pytest.mark.parametrize("mode", SANDBOX_MODES)
@pytest.mark.parametrize("location,text", [
    (".ssh/id_ed25519", "credential location"),
    (".config/gh/hosts.yml", "credential location"),
    ("project/.env", "credential location"),
    (".pmharness/state/keys.json", "Marionette or Puppetmaster state"),
    (".puppetmaster/auth_pool.json", "Marionette or Puppetmaster state"),
    ("tmp/marionette-browser-shots/browser-1.png", "desktop screenshot store"),
    ("Support/Marionette/native-computer/tmp/snapshot-1.png", "desktop screenshot store"),
    (".marionette-rune/browser-shots/browser-1.png", "desktop screenshot store"),
])
def test_protected_locations_stay_refused(home_ws, monkeypatch, mode, location, text):
    monkeypatch.setenv("HARNESS_OS_SANDBOX", mode)
    session, ws, _other = home_ws
    target = ws.parent / location
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("secret\n", encoding="utf-8")
    requested = "~/" + location
    acts = [
        PilotAction(kind="read_file", path=requested),
        PilotAction(kind="search_files", query="secret", arguments={"path": requested}),
        PilotAction(kind="view_image", path=requested),
        PilotAction(kind="read_pdf", path=requested),
    ]
    if not location.endswith(".env"):
        # The folder itself is protected, so a listing is refused too.
        acts.append(PilotAction(kind="list_dir", path=os.path.dirname(requested)))
    for act in acts:
        ok, status, val = getattr(session, f"_do_{act.kind}")(act)
        assert not ok and status == "forbidden", (act.kind, status, val)
        assert text in val, act.kind



def test_privacy_paths_stay_refused_after_expansion(home_ws, tmp_path):
    session, ws, _other = home_ws
    state = tmp_path / "state"
    state.mkdir(exist_ok=True)
    (state / "privacy.json").write_text(json.dumps({"forbidden_patterns": ["secret.txt"]}), encoding="utf-8")
    (ws / "secret.txt").write_text("SECRET=1\n", encoding="utf-8")
    ok, status, val = session._do_read_file(PilotAction(kind="read_file", path="~/ws/secret.txt"))
    assert not ok and status == "forbidden", (status, val)
    act = PilotAction(kind="search_files", query="SECRET", arguments={"path": "~/ws/secret.txt"})
    ok, status, val = session._do_search_files(act)
    assert not ok and status == "forbidden", (status, val)


@dataclass
class _FakeResponse:
    text: str
    error: str = ""
    tokens_out: int = 0
    tokens_in: int = 0


def test_send_loop_write_file_expands_tilde(home_ws):
    """The send loop write phase uses the same expansion as the handler."""
    session, ws, _other = home_ws

    class _Pilot:
        def __init__(self):
            self.calls = 0

        def complete(self, prompt, system=None):
            self.calls += 1
            if self.calls == 1:
                return _FakeResponse(text=json.dumps({
                    "say": "Writing",
                    "actions": [{"kind": "write_file", "path": "~/ws/loop.txt", "content": "loop\n"}],
                }))
            return _FakeResponse(text=json.dumps({"say": "Done", "actions": []}))

    session.pilot = _Pilot()
    events = list(session.send("write it"))
    errors = [e.data.get("error") for e in events if e.kind == "action_result" and e.data.get("error")]
    assert not errors, errors
    assert (ws / "loop.txt").read_text(encoding="utf-8") == "loop\n"
    assert not (ws / "~").exists()
