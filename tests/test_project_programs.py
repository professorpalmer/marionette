"""Programs of the project get no keys, and closed files stay closed."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import types

import pytest

from harness import (
    declarative_checks, hooks, lsp_code_intelligence, privacy_paths, quality_gate, tool_dispatch, verify,
)
from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.pilot import PilotAction

KEYS = {"HARNESS_TOKEN": "tok-test", "ANTHROPIC_API_KEY": "key-test"}


@pytest.fixture
def session(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_DELEGATE_GATE", "0")
    for name in ("repo", "state"):
        (tmp_path / name).mkdir()
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path / "state"))
    for name, value in KEYS.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("GH_TOKEN", "own")
    privacy_paths.save_forbidden_patterns(["secrets/**"], str(tmp_path / "state"))
    return ConversationalSession(HarnessConfig(
        repo=os.path.realpath(tmp_path / "repo"), swarm_adapter="demo", state_dir=str(tmp_path / "state")))


# --- keys -----------------------------------------------------------------

def _check(command):
    return declarative_checks.CheckSpec(id="x", phase="post", kind="shell", on_fail="warn", cmd=command, timeout_s=60)


def _operator(session, command):
    session.config.verify_cmd = command
    return session._run_verification()


RUNS = {
    "lsp": lambda s, argv, line: lsp_code_intelligence._run_command_capture(argv, cwd=s.config.repo, timeout_s=60),
    "verify": lambda s, argv, line: verify.run_verify(s.config.repo, argv, timeout=60),
    "verify shell": lambda s, argv, line: verify.run_verify(s.config.repo, line, timeout=60),
    "gate": lambda s, argv, line: quality_gate.run_shell_gate(s.config.repo, line),
    "check": lambda s, argv, line: declarative_checks._run_shell_check(_check(line), s.config.repo, 60),
    "operator": lambda s, argv, line: _operator(s, line),
    "operator shell": lambda s, argv, line: _operator(s, line + " > out.txt"),
}


@pytest.mark.parametrize("name", RUNS)
def test_a_program_of_the_project_gets_no_keys(session, name):
    script = os.path.join(session.config.repo, "tool.py")
    with open(script, "w", encoding="utf-8") as f:
        f.write("import json, os; json.dump(dict(os.environ), open('env.json', 'w'))\n")
    argv = [sys.executable, script]
    RUNS[name](session, argv, subprocess.list2cmdline(argv))
    with open(os.path.join(session.config.repo, "env.json"), encoding="utf-8") as f:
        env = json.load(f)
    assert not set(KEYS) & set(env)
    assert env["GH_TOKEN"] == "own" and env.get("PATH")


def test_a_user_hook_gets_no_keys(session):
    env = hooks._environment("preRun", "{}")
    assert not set(KEYS) & set(env)
    assert env["GH_TOKEN"] == "own" and env["PMHARNESS_EVENT"] == "preRun"


# --- closed files ---------------------------------------------------------

def _files(session):
    repo = session.config.repo
    for name in ("secrets", "src"):
        os.mkdir(os.path.join(repo, name))
    for name in ("secrets/a.ts", "src/b.ts"):
        with open(os.path.join(repo, name), "w", encoding="utf-8") as f:
            f.write("const apiThing = 1\n")
    return repo



@pytest.mark.parametrize("root", [".", "src"])
def test_diagnostics_of_a_closed_file_are_left_out(session, monkeypatch, root):
    repo = _files(session)
    prefix = "../" if root == "src" else ""
    out = f"{prefix}secrets/a.ts(1,7): error TS1: 'closed text'\n{repo}/src/b.ts(1,7): error TS2: open\n"
    monkeypatch.setattr(lsp_code_intelligence, "_run_command_capture", lambda *a, **k: (2, out))
    monkeypatch.setattr(lsp_code_intelligence, "_resolve_tool", lambda name, **k: "/bin/" + name)
    _, _, text = session._do_lsp(PilotAction(
        kind="lsp", arguments={"mode": "diagnostics", "language": "typescript", "root": root}))
    monkeypatch.setattr(lsp_code_intelligence, "_run_command_capture", lambda *a, **k: (1, json.dumps(
        {"generalDiagnostics": [{"file": repo + "/secrets/a.py", "severity": "error", "message": "closed"}]})))
    python = session._do_lsp(PilotAction(kind="lsp", arguments={"language": "python"}))[2]
    assert "No diagnostics found" in python and "closed" not in python
    assert "TS2: open" in text and "closed text" not in text and "Parsed 1 " in text


QUERY = """
Search Results for "key":

function    openOne
  src/b.ts:3
  (a: string,

   b: string) => void

constant    closedOne
  secrets/a.ts:1
  const closedOne = "SECRET

  more SECRET"

function    openTwo
  src/c d.ts:9
"""

BARE_FENCE = """**`secrets/a.env`** - closedOne(constant)

```
1\tSECRET
2\tSECRET
```

**`src/b.ts`** - openOne(function)

```
1\topen text
```
"""

CONTEXT = """**Flow**

1. openOne (src/b.ts:3)
2. closedOne (secrets/a.ts:1)

- `closedOne` (secrets/a.ts:1) - 2 callers in `src/b.ts`

**Source Code**

**`secrets/a.ts`** - closedOne(constant)

```typescript
1\tconst closedOne = "SECRET"
2\t```
3\tSECRET
```

**`src/b.ts`** - openOne(function)

```typescript
3\texport function openOne() {}
4\timport x from "secrets/a.ts"
```

**`secrets/no-fence.ts`** - names only

**`src/c.ts`** - openTwo(function)

```typescript
1\topenTwo
```
"""


@pytest.mark.parametrize("kind,text,stays", [
    ("search", QUERY, ["openOne", "b: string) => void", "openTwo", "src/c d.ts:9"]),
    ("context", CONTEXT, ["1. openOne", "3\texport", '4\timport x from "secrets/a.ts"', "1\topenTwo"]),
    ("context", BARE_FENCE, ["src/b.ts", "1\topen text"]),
])
def test_codegraph_does_not_show_closed_files(session, monkeypatch, kind, text, stays):
    _files(session)
    monkeypatch.setattr("harness.codegraph_inject.index_in_scope", lambda repo: True)
    monkeypatch.setattr(tool_dispatch.subprocess, "run",
                        lambda *a, **k: types.SimpleNamespace(returncode=0, stdout=text))
    ok, _, (_, shown) = session._do_search_codegraph(
        PilotAction(kind="search_codegraph", query="key", arguments={"kind": kind}))
    assert ok and "SECRET" not in shown and "closedOne" not in shown
    assert all(part in shown for part in stays), shown



# --- what the audit of these functions found ------------------------------

@pytest.mark.parametrize("status,body,shown", [
    (0, {"version": "1", "generalDiagnostics": []}, "No diagnostics found."),
    (3, {"error": "no config"}, "No parsable pyright"),
    (134, "", "(pyright exit code: 134)"),
    (1, {"generalDiagnostics": [{"file": "a.py", "severity": "error", "message": "bad",
                                 "rule": "reportOne"}]}, "a.py: error reportOne: bad"),
])
def test_a_pyright_report_reads_right(session, monkeypatch, status, body, shown):
    monkeypatch.setattr(lsp_code_intelligence, "_run_command_capture", lambda *a, **k: (status, body and json.dumps(body)))
    monkeypatch.setattr(lsp_code_intelligence, "_resolve_tool", lambda name, **k: "/bin/" + name)
    _, _, text = session._do_lsp(PilotAction(kind="lsp", arguments={"language": "python"}))
    assert shown in text
    assert ("No parsable" in text) == (status > 1)




SLEEP = "import subprocess, sys, time; print('begin', flush=True); " \
        "subprocess.run([sys.executable, '-c', 'import time; time.sleep(60)'])"



class _Pilot:
    name = "recording-pilot"
    base_url = "http://localhost:11434/v1"

    def __init__(self):
        self.seen = ""

    def complete(self, prompt, *, system=None):
        from pmharness.drivers.openai_compat import DriverResponse

        self.seen += prompt + (system or "")
        return DriverResponse(text=json.dumps({"say": "ok", "actions": []}), tokens_out=5, latency_ms=1.0)


@pytest.mark.parametrize("append_only", ["on", "off"])
def test_the_codegraph_block_of_a_turn_leaves_out_closed_files(session, monkeypatch, append_only):
    monkeypatch.setenv("HARNESS_APPEND_ONLY_CONTEXT", append_only)
    monkeypatch.setattr("harness.codegraph_inject.index_in_scope", lambda repo: True)
    monkeypatch.setattr("puppetmaster.codegraph.codegraph_context", lambda task, cwd: CONTEXT)
    session.pilot = _Pilot()
    list(session.send("Inspect how openOne works and explain the design"))
    assert "openOne" in session.pilot.seen and "openTwo" in session.pilot.seen
    assert "closedOne" not in session.pilot.seen and "SECRET" not in session.pilot.seen


def test_a_codebase_mention_leaves_out_closed_files(session, monkeypatch):
    from harness.mention_context import expand_codebase_mention

    monkeypatch.setattr("harness.codegraph_inject.index_in_scope", lambda repo: True)
    monkeypatch.setattr("puppetmaster.codegraph.codegraph_available", lambda: True)
    monkeypatch.setattr("puppetmaster.codegraph.codegraph_ready", lambda repo: True)
    monkeypatch.setattr("puppetmaster.codegraph.codegraph_context", lambda task, cwd: CONTEXT)
    block = expand_codebase_mention(session.config.repo, "codebase", state_dir=session.state_dir)
    assert "openOne" in block and "closedOne" not in block and "SECRET" not in block



def test_a_closed_folder_with_a_dot_and_a_space_is_dropped():
    closed = lambda path: path.startswith(".hidden dir/")
    assert privacy_paths.drop_closed_codegraph("see .hidden dir/a.txt\nopen line", closed) == "open line"


def test_a_folder_above_the_workspace_closes_nothing(tmp_path, monkeypatch):
    repo = tmp_path / "secrets" / "proj"
    (repo / "secrets").mkdir(parents=True)
    (repo / "keys").mkdir()
    (tmp_path / "secrets" / "outside.txt").write_text("x")
    for name in ("a.py", "secrets/b.py", "keys/c.py"):
        (repo / name).write_text("x")
    state = tmp_path / "state"
    state.mkdir()
    privacy_paths.save_forbidden_patterns(["secrets/**", "keys/"], str(state))
    closed = privacy_paths.closed_check(str(repo), str(state))
    assert [closed(p) for p in ("a.py", str(repo / "a.py"), "./a.py")] == [False] * 3
    assert [closed(p) for p in ("secrets/b.py", "keys/c.py", str(repo / "secrets" / "b.py"), "../outside.txt")] == [True] * 4
    if os.name != "nt":
        (repo / "link.py").symlink_to(repo / "secrets" / "b.py")
        (repo / "out.txt").symlink_to(tmp_path / "secrets" / "outside.txt")
        assert closed("link.py") and closed("out.txt")


@pytest.mark.parametrize("line", ["1. key (keys/x.pem:3:5)", "error in keys/x.pem: bad key", "x.pem:3: bad key",
                                  "1. key (app/[id]/x.pem:3)", "(group)/x.pem:3", "- [`app/(a)/x.pem`]", "1. key (my key.pem:3)",
                                  "- see secret dir/a b.pem", "2. x (my app/[id]/k (1).pem:3:4), line"])
def test_each_form_of_a_closed_path_is_dropped(line):
    shown = privacy_paths.drop_closed_codegraph(f"{line}\nopen line", lambda path: path.endswith(".pem"))
    assert shown == "open line"
