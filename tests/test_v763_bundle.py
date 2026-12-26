"""0.9.763: context parts, usage job rows, and the faults of the second audit."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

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


# ---- Fixes of the third audit ----

def test_a_new_file_in_a_tracked_node_modules_folder_is_part_of_the_patch(tmp_path):
    from harness.edit_engines import finalize_worktree_patch

    def git(*args):
        subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *args], cwd=tmp_path, check=True)

    def put(name, data):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    git("init", "-q")
    put("pkg/node_modules/a/x.js", b"1\n")
    put("main.js", b"1\n")
    git("add", ".")
    git("commit", "-qm", "init")
    put("pkg/node_modules/a/x.js", b"2\n")
    put("pkg/node_modules/a/new.js", b"3\n")
    put("node_modules/installed/y.js", b"4\n")
    patch, files = finalize_worktree_patch(str(tmp_path))
    assert files == ["pkg/node_modules/a/new.js", "pkg/node_modules/a/x.js"]
    assert "installed" not in patch


def test_a_strict_session_with_no_worker_route_shows_no_flow_tool(tmp_path, monkeypatch):
    from harness import sealed_workers
    from harness.config import HarnessConfig
    from harness.conversation import ConversationalSession

    monkeypatch.setattr(sealed_workers, "is_strict", lambda sid: True)
    monkeypatch.setattr(ConversationalSession, "_worker_delegation_available", lambda self: False)
    session = ConversationalSession(HarnessConfig(state_dir=str(tmp_path), driver="stub-oracle-v2"))
    session._tool_catalog.activated.update({"flow_control", "run_flow"})
    names = {t.get("function", t).get("name") for t in session._build_visible_tools_schema()}
    assert "read_file" in names
    assert not names & {"flow_control", "run_flow"}


def test_the_plan_step_of_a_nested_chat_is_sealed_on_disk(monkeypatch):
    from harness import sessions

    class Codec:
        def seal_text(self, purpose, text):
            return "sealed"

    monkeypatch.setattr(sessions.seal, "codec_for", lambda sid: Codec())
    row = {"id": "a", "title": "t", "sealed": True, "nest": {"todo": "secret step", "report": "secret report", "status": "done"}}
    assert sessions._disk_row(row)["nest"] == {"todo": "sealed", "report": "sealed", "status": "done"}


def test_a_failed_save_leaves_no_nested_chat(tmp_path, monkeypatch):
    from harness.sessions import SessionStore

    store = SessionStore(str(tmp_path / "s.json"))
    parent = store.create("p", repo="/w")["id"]

    def fail(**_):
        raise OSError("disk full")

    monkeypatch.setattr(store, "_save", fail)
    with pytest.raises(OSError):
        store.create_child(parent, title="c", nest={"name": "c"}, workspace_root="/w")
    assert [r["id"] for r in store.list()] == [parent]


def test_a_new_skill_does_not_replace_an_approved_one(tmp_path):
    from harness.skill_distiller import distill_session
    from harness.skill_store import Skill, SkillStore

    store = SkillStore(str(tmp_path))
    store.save(Skill(name="Restart pods", description="how to restart", body="old steps", state="active"))
    reply = {"name": "Restart pods", "description": "zebra quilt", "cue": "When a pod hangs, use this skill",
             "body": "1. new steps", "evidence": ["pod hung on deploy"]}

    class Pilot:
        def complete(self, prompt, system=""):
            return type("R", (), {"text": json.dumps(reply), "error": None})()

    findings = [{"headline": "pod hung on deploy"}, {"headline": "restart fixed the pod"}]
    out = distill_session(Pilot(), "goal", findings, store)
    assert out["status"] == "proposed", out
    kept = store.get("restart-pods")
    assert (kept.state, kept.body) == ("active", "old steps")
    assert store.get(out["slug"]).body == "1. new steps"


def test_wiki_pages_are_not_lost():
    from harness import wiki_distill
    from harness.wiki_orchestrator import prepare_pages

    long = "How do I restart the pods of the payment service in the staging cluster "
    assert wiki_distill._slugify(long + "today") != wiki_distill._slugify(long + "tomorrow")
    assert wiki_distill._slugify("short one") == "short-one"
    pages = [{"kind": k, "title": "Redis", "body": "text"} for k in ("entity", "decision", "entity")]

    class Pilot:
        text, error = json.dumps({"pages": pages}), None

        def complete(self, prompt, system=""):
            return self

    assert [p["kind"] for p in prepare_pages(Pilot(), "o", "digest")["pages"]] == ["entity", "decision"]

    class Session(wiki_distill.WikiDistillMixin):
        class _wiki:
            configured, sent = True, []

            @classmethod
            def ingest(cls, slug, digest, **_):
                cls.sent.append(slug)

        _wiki_auto, _first_objective, _wiki_prepared_hwm = True, "", 0
        pilot = type("P", (), {"error": "down", "text": "", "complete": lambda self, *a, **k: self})()

        def __init__(self):
            self._session_findings = []

        def export_display_transcript(self):
            return []

    session = Session()
    session._maybe_ingest("q", [], [{"headline": "  "}])
    assert session._wiki.sent == []
    session._maybe_ingest("q", [], [{"headline": "found"}])
    assert session._wiki.sent == ["harness-q"]
    for _ in range(2):
        out = session.prepare_wiki_pages()
        assert (out["status"], out["reason"]) == ("error", "down")


def test_a_draft_that_is_too_long_does_not_delete_the_kept_one(tmp_path, monkeypatch):
    from harness import sealed_drafts, session_files

    monkeypatch.setattr(sealed_drafts.seal, "is_sealed", lambda sid: True)
    monkeypatch.setattr(session_files, "sealed_data_path", lambda sid, name: str(tmp_path / name))
    monkeypatch.setattr(session_files, "write_json", lambda path, data, sid, purpose: Path(path).write_text(json.dumps(data)))
    assert sealed_drafts.save("s", {"text": "kept"})
    with pytest.raises(ValueError):
        sealed_drafts.save("s", {"text": "x" * (sealed_drafts.MAX_CHARS + 1)})
    assert "kept" in (tmp_path / "draft.json").read_text()
    assert sealed_drafts.save("s", {"text": "", "quotes": [{"quote": " ", "reply": ""}]})
    assert not (tmp_path / "draft.json").exists()


def test_a_blank_state_folder_counts_as_not_set(tmp_path, monkeypatch):
    from harness.config import HarnessConfig

    monkeypatch.setenv("HARNESS_CONFIG", str(tmp_path / "none.json"))
    monkeypatch.setenv("HARNESS_STATE_DIR", "   ")
    assert HarnessConfig.from_env().state_dir == ""


def test_a_strict_session_with_no_folder_names_the_folder():
    from harness.sealed_workers import adapter_refused

    assert "project folder" in adapter_refused("agentic")
    assert "'codex' keeps its own plain history" in adapter_refused("codex")
