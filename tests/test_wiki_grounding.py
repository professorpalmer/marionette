"""Tests for automatic per-turn wiki grounding injection and savings ledger."""
import json
import os


from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.task_profile import STANDARD
from harness.wiki import WikiClient
from harness.wiki_grounding_savings import (
    JSONL_FILENAME,
    REINFERENCE_BASELINE_PER_PAGE,
    session_grounding_payload,
    try_record_grounding,
)


def _session(tmp_path, *, wiki_url="", wiki_token="", repo=""):
    cfg = HarnessConfig(
        driver="stub-oracle-v2",
        state_dir=str(tmp_path),
        repo=repo,
    )
    s = ConversationalSession(cfg)
    s.harness_session_id = "sess-wiki"
    if wiki_url or wiki_token:
        s._wiki = WikiClient(base_url=wiki_url, token=wiki_token)
    return s



def test_wiki_section_non_empty_with_mocked_search(tmp_path, monkeypatch):
    s = _session(
        tmp_path,
        wiki_url="https://wiki.example.com",
        wiki_token="tok",
        repo=str(tmp_path / "marionette"),
    )

    def fake_search(query, *, limit=5):
        assert "marionette" in query
        assert "default driver" in query
        return [
            {
                "title": "Driver decision",
                "slug": "driver-decision",
                "snippet": "We chose stub-oracle-v2 as the default driver.",
            }
        ]

    monkeypatch.setattr(s._wiki, "search_pages", fake_search)
    monkeypatch.setattr(s._wiki, "page_body", lambda slug: "")
    section = s._build_turn_wiki_section("what about the default driver?")
    assert section
    assert "WIKI HAS ALREADY BEEN QUERIED" in section
    assert "Driver decision" in section
    assert "stub-oracle-v2" in section



def test_fail_soft_on_wiki_exception(tmp_path, monkeypatch):
    s = _session(
        tmp_path,
        wiki_url="https://wiki.example.com",
        wiki_token="tok",
    )

    def boom(*args, **kwargs):
        raise RuntimeError("wiki down")

    monkeypatch.setattr(s._wiki, "search_pages", boom)
    assert s._build_turn_wiki_section("anything") == ""

    ledger_path = os.path.join(str(tmp_path), JSONL_FILENAME)
    assert not os.path.isfile(ledger_path)


def test_wiki_grounding_fields_in_usage(tmp_path):
    s = _session(
        tmp_path,
        wiki_url="https://wiki.example.com",
        wiki_token="tok",
    )
    try_record_grounding(
        state_dir=str(tmp_path),
        session_id="sess-wiki",
        chars=400,
        pages=1,
        price_in=2.0,
    )
    fields = s._wiki_grounding_fields()
    assert fields["wiki_groundings"] == 1
    assert fields["wiki_tokens_fed"] == 100
    assert fields["wiki_pages_fed"] == 1
    assert fields["wiki_estimated_reinference_tokens"] == REINFERENCE_BASELINE_PER_PAGE


def test_session_grounding_payload_shape(tmp_path):
    try_record_grounding(
        state_dir=str(tmp_path),
        session_id="x",
        chars=800,
        pages=2,
        price_in=1.5,
    )
    payload = session_grounding_payload(str(tmp_path), "x", price_in=1.5)
    assert payload["wiki_groundings"] == 1
    assert payload["wiki_tokens_fed"] == 200
    assert payload["wiki_pages_fed"] == 2
    assert "wiki_estimated_savings_usd" in payload



def test_hydrated_search_reads_the_top_page_in_one_round_trip(tmp_path, monkeypatch):
    """The wiki returns the top hit's body with the search (?hydrate=1), so a
    turn waits for one wiki call, not a search and then a page read."""
    calls = []

    class FakeResp:
        status = 200

        def __init__(self, payload):
            self.payload = payload

        def read(self):
            return json.dumps(self.payload).encode()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    body = "Intro.\n" + ("A" * 3000) + "\nThe prevention is reserving a unique path for each worker.\n"

    def fake_urlopen(req, timeout=20):
        calls.append(req.full_url)
        if "/wiki/search" in req.full_url and "hydrate=1" in req.full_url:
            return FakeResp({"results": [
                {"title": "Incident", "slug": "incident", "excerpt": "Intro.", "body": body},
                {"title": "Other", "slug": "other", "excerpt": "Other excerpt."},
            ]})
        if "/wiki/search" in req.full_url:
            return FakeResp({"results": [
                {"title": "Incident", "slug": "incident", "excerpt": "Intro."},
                {"title": "Other", "slug": "other", "excerpt": "Other excerpt."},
            ]})
        return FakeResp({"slug": "incident", "body": body})

    monkeypatch.setattr("harness.wiki._wiki_safe_urlopen", fake_urlopen)
    s = _session(tmp_path, wiki_url="https://wiki.example.com", wiki_token="tok",
                 repo=str(tmp_path / "marionette"))
    s._task_profile = STANDARD
    section = s._build_turn_wiki_section("how do we prevent the worker path incident")
    assert "reserving a unique path for each worker" in section
    assert len(calls) == 1 and "/wiki/search" in calls[0]
