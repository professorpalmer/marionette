"""Faults that needed a change in the files of two groups."""
from __future__ import annotations

import json
import os
import sys
import types

import pytest

from harness import billing_envelope, session_runners, wiki_grounding_savings
from harness.api import sessions as sessions_api


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path))
    return tmp_path


@pytest.mark.parametrize("cap", [float("inf"), float("nan"), 10 ** 400])
def test_a_month_limit_is_a_finite_number(state, cap):
    from harness.api.usage import post_usage

    billing_envelope.set_envelope(cap_usd=5)
    assert post_usage({"cap_usd": cap})[0] == 400
    assert billing_envelope.load_envelope()["cap_usd"] == 5


def test_a_stored_limit_that_is_no_number_does_not_reach_the_reply(state):
    for month in (billing_envelope.month_key(), "2001-01"):
        (state / "billing_envelope.json").write_text(
            '{"month": "%s", "cap_usd": 1e400, "spent_usd": "x", "auto_reload": {"enabled": true, "amount_usd": NaN}}' % month,
            encoding="utf-8")
        public = json.dumps(billing_envelope.envelope_public(), allow_nan=False)
        assert json.loads(public)["cap_usd"] is None


def test_a_cut_write_keeps_the_month_limit(state, monkeypatch):
    billing_envelope.set_envelope(cap_usd=5)
    monkeypatch.setattr(os, "replace", lambda *a: (_ for _ in ()).throw(OSError("no space")))
    with pytest.raises(OSError):
        billing_envelope.set_envelope(cap_usd=7)
    assert billing_envelope.load_envelope()["cap_usd"] == 5


def test_one_odd_wiki_row_does_not_hide_the_others():
    good = {"kind": "wiki_grounding", "session_id": "s", "chars": 10, "tokens_fed": 3, "pages": 1}
    summary = wiki_grounding_savings.aggregate_records([good, dict(good, pages="x"), dict(good, chars=float("inf")), good])
    assert (summary.record_count, summary.chars_fed, summary.pages_fed) == (2, 20, 2)


def test_the_output_before_an_error_and_a_secret_in_it(monkeypatch):
    from harness import ipython_kernel, secret_vault

    monkeypatch.setattr(secret_vault, "mask_secret_values", lambda text: text.replace("hunter22", "[secret]"))
    assert ipython_kernel._reply_text({"output": "a hunter22"}, "output", 100) == "a [secret]"


def test_a_session_that_goes_ends_its_python():
    closed = []
    runners = session_runners.SessionRunnerRegistry.__new__(session_runners.SessionRunnerRegistry)
    runners.__dict__.update(_runners={}, _order=[], _active_view_id=None, _on_drop=None,
                            metadata_view=types.SimpleNamespace(lock=__import__("threading").RLock(), invalidate=lambda: None))
    for notify, count in ((False, 0), (True, 1)):
        runners._runners["s"] = types.SimpleNamespace(
            _ipython_kernel=types.SimpleNamespace(close=lambda: closed.append(1)), release_warm_acp=lambda reason: None)
        runners._order.append("s")
        assert runners.drop("s", notify=notify) is not None
        assert len(closed) == count


def test_second_opinions_of_deleted_sessions_go_at_the_start(tmp_path):
    import hashlib

    folder = tmp_path / "session_advice"
    folder.mkdir()
    keep, gone = (folder / (hashlib.sha256(s.encode()).hexdigest() + ".sqlite") for s in ("kept", "deleted"))
    for f in (keep, gone):
        f.write_text("x", encoding="utf-8")
        os.utime(f, (1, 1))
    assert sessions_api.sweep_orphan_session_files(str(tmp_path), ["kept"]) == 1
    assert keep.exists() and not gone.exists()


def test_the_handoff_asks_the_guard_of_the_browser(monkeypatch):
    from harness import browser, browser_auth

    monkeypatch.setattr(browser_auth, "ensure_shared_browser_env", lambda **k: None)
    monkeypatch.setattr(browser, "_guard", lambda: "browser is not available")
    monkeypatch.setattr(browser, "browser_navigate", lambda url: "opened")
    monkeypatch.setattr(browser, "_engine", None)
    assert browser_auth.browser_auth_handoff("https://example.test") == "browser is not available"


def _claude(monkeypatch, code, **options):
    from pmharness.drivers.claude_cli import ClaudeCliDriver

    driver = ClaudeCliDriver("t", "m", **options)
    monkeypatch.setattr(driver, "_build_cmd", lambda **_k: [sys.executable, "-c", code])
    return driver


def test_a_line_separator_in_an_answer_of_claude(monkeypatch):
    text = "one\u2028two"
    rows = [{"type": "result", "subtype": "success", "is_error": False, "result": text, "session_id": "s1"}]
    code = "import sys; sys.stdout.buffer.write(%r)" % "\n".join(json.dumps(r, ensure_ascii=False) for r in rows).encode("utf-8")
    assert _claude(monkeypatch, code).chat([{"role": "user", "content": "hi"}]).text == text


def test_the_text_before_the_time_limit_stays(monkeypatch):
    row = json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "half"}]}})
    code = "import time; print(%r, flush=True); time.sleep(60)" % row
    reply = _claude(monkeypatch, code, timeout=3).chat([{"role": "user", "content": "hi"}])
    assert reply.text == "half" and "timed out" in reply.error


def test_a_lost_copy_of_the_talk_starts_a_new_one(monkeypatch):
    driver = _claude(monkeypatch, "import sys; sys.stderr.write('No conversation found'); sys.exit(1)")
    driver._harness_session_id, driver._native_session_id = "h", "gone"
    reply = driver.chat([{"role": "user", "content": "hi"}], session_id="h")
    assert reply.error and driver._native_session_id is None


def test_two_large_images_do_not_stop_a_compaction(state):
    from harness.compaction_archive import load_compaction_archive_page
    from harness.context_budget import age_history_images
    from harness.history_compaction_journal import commit_image_aged_transcript

    def picture(size):
        return {"role": "user", "content": [
            {"type": "text", "text": "look %d" % size},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + "A" * size}}]}

    history = [picture(5_000_000), picture(5_000_001), picture(9_000_000), {"role": "user", "content": "next"}]
    target = {"history": age_history_images(history, keep_last_user=True)}
    commit_image_aged_transcript(str(state), "s", {"history": history}, target)
    rows, total = [], 1
    while len(rows) < total:  # One page has at most 8 MB.
        page, total = load_compaction_archive_page(str(state), "s", offset=len(rows), limit=20)
        assert page
        rows += page
    kept = {i: row for item in rows for i, row in zip(
        item["_image_aging_projection"]["indexes"], item["_image_aging_projection"]["rows"])}
    assert kept[0] == history[0] and kept[1] == history[1]
    assert "look 9000000" in json.dumps(kept[2])


def test_the_window_of_the_settings_file_stays_after_a_model_change(monkeypatch):
    import harness.server as server

    monkeypatch.delenv("HARNESS_MAX_CONTEXT_TOKENS", raising=False)
    monkeypatch.setattr(server, "_FILE_CONTEXT_WINDOW", True)
    monkeypatch.setattr(server._cfg, "max_context_tokens", 12345)
    server._apply_model_context_window()
    assert server._cfg.max_context_tokens == 12345


def test_a_label_and_the_text_of_a_list_do_not_break_the_tools():
    from harness.pilot import PilotAction
    from harness.tool_dispatch import ToolDispatchMixin

    class Session(ToolDispatchMixin):
        def __init__(self):
            self.config = types.SimpleNamespace(repo="")
            self._local_jobs = {}

        def _iter_job_artifact_dicts(self, job_id):
            return []

    ok, status, _ = Session()._do_job_findings(PilotAction(kind="job_findings", arguments={"job_id": "j", "max_bytes": float("inf")}))
    assert status != "exception"


def test_a_new_bedrock_model_reaches_the_programs_too(monkeypatch):
    from harness import keys

    for name in (*keys.BEDROCK_ENV_FIELDS, "ANTHROPIC_MODEL"):
        monkeypatch.setenv(name, "")
    keys._apply_bedrock_to_env({"BEDROCK_MODEL_ID": "old"})
    keys._apply_bedrock_to_env({"BEDROCK_MODEL_ID": "new"})
    assert os.environ["ANTHROPIC_MODEL"] == "new"
    monkeypatch.setenv("ANTHROPIC_MODEL", "mine")
    keys._apply_bedrock_to_env({"BEDROCK_MODEL_ID": "newer"})
    assert os.environ["ANTHROPIC_MODEL"] == "mine"


def test_an_empty_error_field_does_not_hide_a_good_result(monkeypatch):
    from harness.mcp_http_client import HttpMcpClient

    client = HttpMcpClient("m", "https://mcp.example/mcp")
    monkeypatch.setattr(client, "_post", lambda *a, **k: {"id": 1, "error": None, "result": {"a": 1}})
    assert client._request_once("tools/call", {}, 1.0) == {"a": 1}


def test_a_copied_session_in_the_background_uses_its_own_state(tmp_path, monkeypatch):
    from harness import server
    from harness.config import HarnessConfig

    seen = []

    class Stop(Exception):
        pass

    def build(config):
        seen.append(config.state_dir)
        raise Stop

    row = {"id": "copy743", "forked_from": {"session_id": "p"}, "workspace_root": str(tmp_path)}
    monkeypatch.setattr(server._sessions, "rows", lambda: [row])
    monkeypatch.setattr(server._sessions, "pilot_preferences", lambda *a, **k: {})
    monkeypatch.setattr(server, "_sessions_state_dir", lambda: str(tmp_path))
    monkeypatch.setattr(server, "_runner_config_snapshot", lambda: HarnessConfig(state_dir=str(tmp_path)))
    monkeypatch.setattr(server, "_build_conversational_pilot", build)
    with pytest.raises(Stop):
        server._ensure_background_runner("copy743")
    assert seen == [os.path.join(str(tmp_path), "fork_runtimes", "copy743")]


def test_a_reset_at_the_end_of_a_long_error_is_kept():
    import io
    from pmharness.drivers import base
    from pmharness.drivers.error_classifier import quota_reset_seconds

    text = "Quota exceeded. " + "x" * 600 + " Resets in 7200s"
    assert quota_reset_seconds(text) == 7200
    assert quota_reset_seconds(base.http_error_excerpt(io.BytesIO(text.encode()))) == 7200
