from __future__ import annotations

import os

from harness.cli_job_merge import open_cli_durable_at


def test_a_second_look_at_the_jobs_writes_nothing(tmp_path):
    folder = str(tmp_path / "project")
    open_cli_durable_at(folder).store.init()
    file = tmp_path / "project" / "state.sqlite3"
    open_cli_durable_at(folder, busy_timeout_ms=400).list_jobs()
    os.utime(file, (1_000_000_000, 1_000_000_000))
    for _ in range(3):
        assert open_cli_durable_at(folder, busy_timeout_ms=400).list_jobs() == []
    assert file.stat().st_mtime == 1_000_000_000
    assert open_cli_durable_at(folder, busy_timeout_ms=700).store.busy_timeout_ms == 700
    assert open_cli_durable_at(folder, busy_timeout_ms=400).store.busy_timeout_ms == 400


def test_a_new_database_in_the_same_place_is_opened_again(tmp_path):
    folder, other = str(tmp_path / "project"), str(tmp_path / "other")
    for place in (folder, other):
        open_cli_durable_at(place).store.init()
    assert open_cli_durable_at(folder).list_jobs() == []
    job = open_cli_durable_at(other).store.create_job("the new one")
    for name in os.listdir(folder):
        if name.startswith("state.sqlite3"):
            os.remove(os.path.join(folder, name))
    os.replace(os.path.join(other, "state.sqlite3"), os.path.join(folder, "state.sqlite3"))
    assert [row["id"] for row in open_cli_durable_at(folder).list_jobs()] == [job.id]
