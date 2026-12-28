"""Tree-green release gate: same code is enough; SHA identity is not required."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from ci_release_gate import (  # noqa: E402
    parse_mac_codesign_dump,
    should_skip_push_suite,
)


def _tree_map(mapping):
    def tree_for(sha):
        return mapping.get(sha)

    return tree_for



def test_should_skip_push_suite_only_on_push_with_other_green_tree():
    runs = [
        {"headSha": "pr-head", "databaseId": 11, "conclusion": "success"},
        {"headSha": "this-push", "databaseId": 22, "conclusion": "success"},
    ]
    trees = {"pr-head": "tree-dest", "this-push": "tree-dest"}
    assert should_skip_push_suite(
        "pull_request", "tree-dest", runs, _tree_map(trees), current_run_id=22
    ) is False
    assert should_skip_push_suite(
        "push", "tree-dest", runs, _tree_map(trees), current_run_id=22
    ) is True
    assert should_skip_push_suite(
        "push", "tree-conflict", runs, _tree_map(trees), current_run_id=22
    ) is False
    assert should_skip_push_suite(
        "push",
        "tree-dest",
        [{"headSha": "this-push", "databaseId": 22, "conclusion": "success"}],
        _tree_map(trees),
        current_run_id=22,
    ) is False
    assert should_skip_push_suite(
        "push",
        "tree-dest",
        [{"headSha": "pr-head", "databaseId": 11, "conclusion": "failure"}],
        _tree_map(trees),
        current_run_id=22,
    ) is False



def test_parse_mac_codesign_dump_rejects_adhoc_electron_identity():
    dump = """
Identifier=Electron
Format=app bundle with Mach-O universal (x86_64 arm64)
Signature=adhoc
TeamIdentifier=not set
"""
    parsed = parse_mac_codesign_dump(dump)
    assert parsed["ok"] is False
    assert parsed["adhoc"] is True
    assert parsed["identifier"] == "Electron"
