from __future__ import annotations

import json
import os

import pytest

import harness.lsp_code_intelligence as lsp


def _touch_tool(path: os.PathLike[str] | str) -> str:
    path = os.fspath(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("#!/usr/bin/env true\n")
    try:
        os.chmod(path, 0o755)
    except OSError:
        pass
    return path



def test_parse_tsc_diagnostics():
    output = (
        "src/app.ts(1,2): error TS1005: ';' expected\n"
        "src/util.ts(3,4): warning TS6133: 'x' is declared but its value is never read.\n"
        "error TS9999: Something went wrong\n"
    )
    diags = lsp.parse_tsc_diagnostics(output)
    assert len(diags) == 3
    assert diags[0].file == "src/app.ts"
    assert diags[0].line == 1
    assert diags[0].column == 2
    assert diags[0].severity == "error"
    assert diags[0].code == "1005"
    assert "';'" in diags[0].message
    assert diags[1].severity == "warning"
    assert diags[1].code == "6133"
    assert diags[2].file is None
    assert diags[2].code == "9999"


def test_parse_pyright_diagnostics():
    payload = {
        "generalDiagnostics": [
            {
                "file": "main.py",
                "severity": "error",
                "message": "Type mismatch",
                "range": {"start": {"line": 0, "character": 1}},
            }
        ]
    }
    diags = lsp.parse_pyright_diagnostics(json.dumps(payload))
    assert len(diags) == 1
    d = diags[0]
    assert d.file == "main.py"
    assert d.line == 1  # 0-based -> 1-based
    assert d.column == 2  # 0-based -> 1-based
    assert d.severity == "error"
    assert "Type mismatch" in d.message



@pytest.fixture
def tsc_capture(monkeypatch):
    """Record the argv and cwd of the tsc run and return empty output."""
    called: dict = {}

    def fake_capture(cmd, *, cwd, timeout_s, cancel_event=None):
        called["cmd"] = list(cmd)
        called["cwd"] = cwd
        return 0, ""

    monkeypatch.setattr(lsp, "_run_command_capture", fake_capture)
    return called



def test_nested_windows_cmd_tsc_project_argv_safe(monkeypatch, tmp_path, tsc_capture):
    """Windows .cmd shim keeps cmd.exe /c argv while using nested project."""
    monkeypatch.setattr(lsp.shutil, "which", lambda _: None)
    monkeypatch.setattr(lsp.os, "name", "nt")
    webapp = tmp_path / "webapp"
    webapp.mkdir()
    (webapp / "package.json").write_text("{}", encoding="utf-8")
    (webapp / "tsconfig.json").write_text("{}", encoding="utf-8")
    tsc_cmd = _touch_tool(webapp / "node_modules" / ".bin" / "tsc.cmd")
    called = tsc_capture

    _ =lsp.get_lsp_report(
        language="typescript",
        mode="diagnostics",
        root=str(tmp_path),
        timeout_ms=500,
    )

    assert called["cwd"] == str(webapp)
    assert called["cmd"][:3] == ["cmd.exe", "/c", tsc_cmd]
    assert "--noEmit" in called["cmd"]
    p_idx = called["cmd"].index("-p")
    assert os.path.normpath(called["cmd"][p_idx + 1]) == os.path.normpath(
        webapp / "tsconfig.json"
    )
