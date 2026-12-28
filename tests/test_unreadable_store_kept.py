"""A store file that does not parse is copied aside before a save replaces it."""
from __future__ import annotations

import json
import os

import pytest

from harness.mcp_manager import McpManager
from harness.memory_store import MemoryStore


def _copies(path):
    return sorted(path.parent.glob(path.name + ".unreadable-*"))


def test_a_cut_memory_file_is_kept_when_a_new_memory_is_saved(tmp_path):
    path = tmp_path / "memory.json"
    store = MemoryStore(str(path))
    store.add("the user likes short replies")
    cut = path.read_text()[:-3]
    path.write_text(cut)

    store.add("new fact")

    assert [e.text for e in store.list()] == ["new fact"]
    (copy,) = _copies(path)
    assert copy.read_text() == cut
    if os.name != "nt":
        assert copy.stat().st_mode & 0o777 == 0o600



@pytest.mark.parametrize("prefix", [b"", b"\xef\xbb\xbf"])
def test_mcp_save_and_remove_keep_the_rest_of_the_document(tmp_path, prefix):
    path = tmp_path / "mcp.json"
    path.write_bytes(prefix + json.dumps(
        {"mcpServers": {"a": {"command": "x"}}, "inputs": [1]}).encode())
    manager = McpManager(str(path))

    manager.save_server("b", {"command": "z"})
    manager.remove_server("a")

    assert json.loads(path.read_text()) == {
        "mcpServers": {"b": {"command": "z"}}, "inputs": [1]}



def test_provider_keys_survive_a_damaged_keys_file(tmp_path):
    from harness import keys

    path = tmp_path / "keys.json"
    path.write_text('{"openrouter": "k1", }')
    keys._write_keys_file(str(path), {"anthropic": "k2"})
    assert _copies(path)[0].read_text() == '{"openrouter": "k1", }'
