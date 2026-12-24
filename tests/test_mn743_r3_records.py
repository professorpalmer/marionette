"""Records, review round 3: the doctor reports the wiki auto-ingest that a session uses."""
from __future__ import annotations

import json

import pytest


@pytest.fixture
def wiki_line(tmp_path, monkeypatch, capsys):
    """Run the doctor with a wiki that answers and return its wiki line."""
    from harness.doctor import run_doctor
    from harness.wiki import WikiClient

    config = tmp_path / "harness.json"
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("HARNESS_CONFIG", str(config))
    monkeypatch.setenv("HARNESS_DRIVER", "stub-oracle-v2")
    monkeypatch.setattr(WikiClient, "configured", True)
    monkeypatch.setattr(WikiClient, "health", lambda self: True)

    def run(env=None, file=None):
        config.write_text(json.dumps({"wiki_auto": file}), encoding="utf-8")
        if env is None:
            monkeypatch.delenv("HARNESS_WIKI_AUTO", raising=False)
        else:
            monkeypatch.setenv("HARNESS_WIKI_AUTO", env)
        assert run_doctor([]) == 0
        return next(line for line in capsys.readouterr().out.splitlines() if "] wiki " in line)

    return run


@pytest.mark.parametrize("value", ["TRUE", "Yes", "On", "on", " 1 ", "true"])
def test_doctor_reads_wiki_auto_as_a_session_does(wiki_line, value):
    assert wiki_line(env=value).endswith("auto-ingest=on")


def test_doctor_reads_wiki_auto_of_the_config_file(wiki_line):
    assert wiki_line(file=True).endswith("auto-ingest=on")
    assert wiki_line(env="0", file=True).endswith("auto-ingest=off")


@pytest.mark.parametrize("value", [None, "", "0", "FALSE", "off"])
def test_doctor_still_reports_wiki_auto_off(wiki_line, value):
    assert wiki_line(env=value).endswith("auto-ingest=off")
