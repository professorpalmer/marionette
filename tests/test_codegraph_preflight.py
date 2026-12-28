"""Hermetic tests for CodeGraph huge-workspace preflight."""
from __future__ import annotations

from pathlib import Path

import harness.codegraph_preflight as pf



def test_ashita_like_scope_recommended(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(pf, "SCOPE_BYTES_THRESHOLD", 1000)
    monkeypatch.setattr(pf, "SCOPE_FILES_THRESHOLD", 50)
    monkeypatch.setattr(pf, "MIN_INDEXABLE_FOR_SCOPE", 5)

    pol = tmp_path / "polplugins"
    pol.mkdir()
    for i in range(80):
        (pol / f"blob_{i}.DAT").write_bytes(b"x" * 100)

    addons = tmp_path / "addons"
    addons.mkdir()
    for i in range(10):
        (addons / f"addon_{i}.lua").write_text(f"-- addon {i}\n", encoding="utf-8")

    result = pf.preflight_workspace(str(tmp_path))
    assert result["verdict"] == "scope_recommended"
    assert "addons" in result["suggested_roots"]
    assert "polplugins" in result["suggested_excludes"]
    assert "addons" in result["reason"]


def test_unlikely_when_no_indexable(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(pf, "SCOPE_BYTES_THRESHOLD", 100)
    monkeypatch.setattr(pf, "SCOPE_FILES_THRESHOLD", 10)
    monkeypatch.setattr(pf, "MIN_INDEXABLE_FOR_SCOPE", 5)

    dump = tmp_path / "assets"
    dump.mkdir()
    for i in range(20):
        (dump / f"a_{i}.DAT").write_bytes(b"y" * 50)

    result = pf.preflight_workspace(str(tmp_path))
    assert result["verdict"] == "unlikely"
    assert result["indexable_files"] == 0
    assert "almost no" in result["reason"].lower() or "huge" in result["reason"].lower()



def test_only_the_press_of_the_user_writes_into_the_project(tmp_path: Path, monkeypatch):
    from harness.api import codegraph_index

    monkeypatch.setattr(pf, "preflight_workspace", lambda root: {
        "verdict": "scope_recommended", "reason": "", "suggested_excludes": ["assets"], "suggested_roots": []})
    assert codegraph_index.prepare_codegraph_scope(str(tmp_path))["verdict"] == "scope_recommended"
    assert codegraph_index.codegraph_suggested_action == {"kind": "write_excludes", "excludes": ["assets"]}
    assert list(tmp_path.iterdir()) == []


def test_child_exclude_globs():
    assert pf.child_exclude_globs(["polplugins", "logs"]) == [
        "**/polplugins/**",
        "**/logs/**",
    ]
