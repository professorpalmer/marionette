"""Hermetic MemoryGraph tests (v0.9.308)."""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from harness.api.skills import SkillsServices, get_memory_graph, post_memory_graph_edge
from harness.memory_graph import MemoryGraph
from harness.memory_store import MemoryStore


def _graph(tmp_path: Path, store: Optional[MemoryStore] = None) -> MemoryGraph:
    memory = store or MemoryStore(path=str(tmp_path / "memory.json"))
    return MemoryGraph(
        memory=memory,
        sqlite_path=str(tmp_path / "memory_graph.sqlite"),
        journal_path=str(tmp_path / "memory_graph.jsonl"),
    )



def test_get_memory_graph_handler_no_server(tmp_path: Path) -> None:
    store = MemoryStore(path=str(tmp_path / "memory.json"))
    a = store.add("durable latch fact")
    b = store.add("other memory")
    graph = _graph(tmp_path, store)
    try:
        graph.add_edge(a.id, b.id, "links")
        svc = SkillsServices(
            skills=None,
            rules=None,
            memory=store,
            get_pilot=lambda: None,
            memory_char_limit=4000,
            memory_graph=graph,
        )
        code, payload = get_memory_graph("", svc)
        assert code == 200
        assert "nodes" in payload and "edges" in payload
        assert len(payload["nodes"]) == 2
        assert len(payload["edges"]) == 1

        code2, filtered = get_memory_graph("latch", svc)
        assert code2 == 200
        assert len(filtered["nodes"]) == 1
        assert filtered["nodes"][0]["id"] == a.id
        assert len(filtered["edges"]) == 1

        code3, edge = post_memory_graph_edge(
            {"source": b.id, "target": a.id, "rel": "inverse"}, svc
        )
        assert code3 == 200
        assert edge["rel"] == "inverse"
    finally:
        graph.close()
