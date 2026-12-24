"""The body of a custom command keeps its characters."""
from __future__ import annotations

import pytest

from harness.command_store import CommandStore

SEPARATORS = [chr(0x2028), chr(0x2029), chr(0x85), chr(0x0C)]


@pytest.mark.parametrize("head", ["", "description: Fix it\n", "\n# description: Fix it\n"])
def test_the_body_keeps_its_unicode_line_separators(tmp_path, head):
    body = "one" + "two".join(SEPARATORS) + "three\n\nfour $1"
    (tmp_path / "fix.md").write_text(head + body + "\n", encoding="utf-8")
    store = CommandStore(global_dir=str(tmp_path))

    command = store.get("fix")
    assert command.body == body
    if head:
        assert command.description == "Fix it"
    assert store.render("fix", "now") == body.replace("$1", "now")
