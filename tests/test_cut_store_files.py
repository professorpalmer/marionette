"""A database file that a full disk or a crash damaged must not stop the start of the app."""
from __future__ import annotations

import pytest

from harness.memory_store import MemoryStore
from harness.memory_graph import MemoryGraph


@pytest.fixture(scope="module")
def whole(tmp_path_factory):
    folder = tmp_path_factory.mktemp("graph")
    memory = MemoryStore(str(folder / "memory.json"))
    graph = MemoryGraph(memory, str(folder / "graph.sqlite"))
    rows = [(f"e{n}", f"a{n}" * 20, f"b{n}" * 20, "related", float(n)) for n in range(900)]
    with graph._lock:
        graph._conn.executemany("INSERT INTO edges VALUES (?, ?, ?, ?, ?)", rows)
        graph._conn.commit()
        graph._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    graph._conn.close()
    return (folder / "graph.sqlite").read_bytes()


@pytest.mark.parametrize("filler", [b"\0", b"\xff"])
def test_a_lost_page_does_not_stop_the_start(tmp_path, whole, filler):
    kept = 0
    for page in range(1, len(whole) // 4096):
        folder = tmp_path / str(page)
        folder.mkdir()
        path = folder / "graph.sqlite"
        path.write_bytes(whole[: page * 4096] + filler * 4096 + whole[(page + 1) * 4096:])
        path.with_suffix(".jsonl").write_text(
            '{"edge": {"id": "e1", "source": "a", "target": "b", "rel": "r", "created_at": 1}}\n', encoding="utf-8")
        graph = MemoryGraph(MemoryStore(str(folder / "memory.json")), str(path))
        edges = graph.graph()["edges"]
        aside = list(folder.glob("graph.sqlite.unreadable-*"))
        assert len(edges) == (1 if aside else 900)
        kept += len(aside)
        graph._conn.close()
    assert kept > 10


@pytest.mark.parametrize("tenths", range(1, 10))
def test_a_cut_memory_graph_is_kept_beside_a_new_one(tmp_path, whole, tenths):
    path = tmp_path / "graph.sqlite"
    path.write_bytes(whole[: len(whole) * tenths // 10 // 4096 * 4096])
    path.with_suffix(".jsonl").write_text(
        '{"edge": {"id": "e1", "source": "a", "target": "b", "rel": "r", "created_at": 1}}\n', encoding="utf-8")
    graph = MemoryGraph(MemoryStore(str(tmp_path / "memory.json")), str(path))
    assert [edge["id"] for edge in graph.graph()["edges"]] == ["e1"]
    assert len(list(tmp_path.glob("graph.sqlite.unreadable-*"))) == 1
    graph._conn.close()


@pytest.mark.parametrize("tenths", range(1, 10))
def test_a_cut_schedule_file_does_not_stop_the_start(tmp_path, tenths):
    from harness.schedule_store import ScheduleStore

    path = tmp_path / "schedules.sqlite"
    store = ScheduleStore(str(path))
    store._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    store._conn.close()
    data = path.read_bytes()
    path.write_bytes(data[: max(4096, len(data) * tenths // 10 // 4096 * 4096)])
    again = ScheduleStore(str(path))
    assert again.list() == []
    again._conn.close()
