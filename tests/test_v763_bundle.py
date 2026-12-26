"""0.9.763: context parts, usage job rows, and the faults of the second audit."""
from __future__ import annotations

import os

import pytest

from harness import keys, private_files, wiki_config
from harness.conversation import _fit_context_parts
from test_api_usage_peel import _svc
from test_waiting_messages import busy, post_session_queue, queue, services, session, steer, texts  # noqa: F401


@pytest.mark.parametrize("total,fixed,talk,want", [
    (820, [5, 5], [0, 372], ([5, 5], [0, 810])),   # the provider counts twice the estimate
    (1000, [10], [100, 200], ([10], [330, 660])),
    (500, [10], [0, 0], ([10], [0, 490])),
    (50, [40, 40], [0, 20], ([20, 20], [0, 10])),
    (0, [5], [1, 2], ([5], [1, 2])),
])
def test_the_context_parts_add_up_to_the_total(total, fixed, talk, want):
    got = _fit_context_parts(total, fixed, talk)
    assert got == want
    if total:
        assert sum(got[0]) + sum(got[1]) == total


@pytest.mark.parametrize("name,env_var", [("gemini", "GOOGLE_API_KEY"), ("zai", "ZAI_API_KEY")])
def test_a_shell_key_under_its_second_name_is_kept(tmp_path, monkeypatch, name, env_var):
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path))
    from harness.providers import PROVIDERS
    for provider in (PROVIDERS.values() if isinstance(PROVIDERS, dict) else PROVIDERS):
        for var in provider.env_vars or ():
            monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv(env_var, "k-1234567890-abcdef")
    assert keys.persist_env_api_keys() == [name]
    assert keys._read_keys()[name] == "k-1234567890-abcdef"


def test_a_damaged_wiki_file_stays_and_the_shell_address_stays(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("WIKI_API_BASE", "http://127.0.0.1:8000")
    path = tmp_path / "wiki.json"
    path.write_text('{"api_base": "https://x.example", "owner_tok')
    assert private_files.damaged(str(path))
    wiki_config.load_wiki_config_on_startup()
    assert path.read_text() == '{"api_base": "https://x.example", "owner_tok'
    assert os.environ["WIKI_API_BASE"] == "http://127.0.0.1:8000"
    path.write_text("{}")
    assert not private_files.damaged(str(path))


def test_send_now_keeps_the_step_of_the_goal(busy):  # noqa: F811
    first = post_session_queue({"text": "A"}, services(busy))[1]["item"]["id"]
    busy.enqueue_prompt("goal step", source="goal_mode")
    post_session_queue({"text": "B"}, services(busy))
    code, _ = post_session_queue({"send_now": first}, services(busy))
    assert code == 200
    assert texts(queue(busy)["items"]) == ["A", "goal step", "B"]


def test_the_step_of_the_goal_can_go_now(busy):  # noqa: F811
    post_session_queue({"text": "A"}, services(busy))
    step = busy.enqueue_prompt("goal step", source="goal_mode")["id"]
    code, reply = post_session_queue({"send_now": step}, services(busy))
    assert (code, reply["item"]["text"]) == (200, "goal step")
    assert texts(queue(busy)["items"]) == ["goal step", "A"]


def test_a_stop_holds_the_step_of_the_goal(busy):  # noqa: F811
    busy.enqueue_prompt("goal step", source="goal_mode")
    busy.interrupt()
    assert queue(busy)["items"] == []


def _usage_with_kept_rows(**state):
    from harness.api.usage import get_usage

    svc, _ = _svc()
    state.update({"meters": 0, "store": 1, "owner": (), "sid": "a", "reads": 0, "fail": False})

    def scoped(repo_root=None):
        state["reads"] += 1
        if state["fail"]:
            raise OSError("busy")
        return [], None, None

    svc.scoped_jobs_with_stores = scoped
    svc.job_rows_cache = {}
    svc.boot_usage_meters = lambda: {"_tokens_used": state["meters"]}
    svc.active_session_id = lambda: state["sid"]
    svc.active_session_total = lambda *args: {"session_id": state["sid"]}
    svc.active_session_fingerprint = lambda: (state["sid"], state["meters"])
    svc.usage_store_fingerprint = lambda repo, roots: state["store"]
    svc.job_owner_fingerprint = lambda: state["owner"]

    def read(**change):
        state.update(change)
        state["meters"] += 1  # a turn runs: no reply is the same as the one before
        before = state["reads"]
        body = get_usage("", svc)[1]
        return state["reads"] - before, body

    return read


def test_a_running_turn_does_not_list_the_jobs_again():
    read = _usage_with_kept_rows()
    assert read()[0] >= 1
    assert read()[0] == 0
    assert read(sid="b")[0] >= 1
    assert read(sid="a")[0] == 0  # back to the first chat
    assert read(store=2)[0] >= 1
    assert read(owner=("job-1",))[0] >= 1


def test_a_failed_job_list_is_not_kept():
    read = _usage_with_kept_rows()
    assert read(fail=True)[1]["session"]["read_status"] == "unavailable"
    reads, body = read(fail=False)
    assert reads >= 1 and "read_status" not in body["session"]
