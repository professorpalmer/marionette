"""Tree-green release gate: same code is enough; SHA identity is not required."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from ci_release_gate import (  # noqa: E402
    _flatten_installer_files,
    linux_release_has_appimage,
    parse_mac_codesign_dump,
    should_skip_push_suite,
)


TREES = {"dev-head": "tree-a", "this-push": "tree-a", "other": "tree-b"}


def test_only_a_commit_in_main_with_a_tested_tree_skips_the_suite():
    green = {"headSha": "dev-head", "databaseId": 11, "conclusion": "success"}

    def skip(run, in_main=True, tree="tree-a"):
        return should_skip_push_suite(in_main, tree, [run], TREES.get, "22")

    assert skip(green)
    assert not skip(green, in_main=False)
    assert not skip(green, tree="tree-conflict")
    assert not skip(green, tree="")
    assert not skip(dict(green, conclusion="failure"))
    assert not skip(dict(green, headSha="this-push", databaseId=22))


def test_the_tag_takes_the_installers_and_feeds_of_the_pull_request(tmp_path):
    built, out = tmp_path / "built", tmp_path / "out"
    built.mkdir()
    out.mkdir()
    (built / "Marionette-1.0.0.AppImage").write_bytes(b"app")
    for feed in ("feed-linux-x64.json", "latest-linux.yml"):
        (built / feed).write_text("{}")
    _flatten_installer_files(str(built), str(out))
    assert linux_release_has_appimage(str(out))
    # The desktop app updates from the first file, an installed Electron app from the second.
    assert (out / "feed-linux-x64.json").exists() and (out / "latest-linux.yml").exists()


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
