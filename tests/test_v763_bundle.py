"""0.9.763: context parts, usage job rows, and the faults of the second audit."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from harness import private_files, wiki_config
from test_waiting_messages import busy, post_session_queue, queue, services, session, steer, texts  # noqa: F401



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



def test_the_plan_step_of_a_nested_chat_is_sealed_on_disk(monkeypatch):
    from harness import sessions

    class Codec:
        def seal_text(self, purpose, text):
            return "sealed"

    monkeypatch.setattr(sessions.seal, "codec_for", lambda sid: Codec())
    row = {"id": "a", "title": "t", "sealed": True, "nest": {"todo": "secret step", "report": "secret report", "status": "done"}}
    assert sessions._disk_row(row)["nest"] == {"todo": "sealed", "report": "sealed", "status": "done"}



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
