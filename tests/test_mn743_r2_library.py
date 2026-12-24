"""Third round: blank and null fields in the replies to a wiki query."""
from __future__ import annotations

import json

import pytest

from harness.wiki import WikiClient

BASE = "https://a.example.com"


class _Response:
    status = 200

    def __init__(self, data):
        self.data = data

    def read(self):
        return json.dumps(self.data).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _query(monkeypatch, replies):
    def urlopen(req, timeout=0):
        path = req.full_url[len(BASE):].split("?")[0]
        if path not in replies:
            raise OSError("no route")
        return _Response(replies[path])

    monkeypatch.setattr("harness.wiki._wiki_safe_urlopen", urlopen)
    return WikiClient(base_url=BASE, token="secret").query("why")


@pytest.mark.parametrize("path", ["/wiki/query", "/wiki/chat"])
@pytest.mark.parametrize("key", ["response", "result", "content"])
def test_a_blank_answer_does_not_hide_the_next_field(monkeypatch, path, key):
    assert _query(monkeypatch, {path: {"answer": " \n", key: "yes"}}) == "yes"


def test_the_first_field_with_text_is_the_answer(monkeypatch):
    reply = {"answer": " first ", "response": "second"}
    assert _query(monkeypatch, {"/wiki/query": reply}) == " first "


@pytest.mark.parametrize("page, line", [
    ({"slug": "p1", "title": None, "description": "d"}, "- p1 (p1): d"),
    ({"slug": "p1", "title": " ", "description": "d"}, "- p1 (p1): d"),
    ({"slug": "p1", "description": "d"}, "- p1 (p1): d"),
    ({"slug": None, "title": "T", "description": "d"}, "- T (): d"),
    ({"slug": "p1", "title": "T", "description": " ", "note": "n"}, "- T (p1): n"),
])
def test_a_manifest_line_skips_null_and_blank_fields(monkeypatch, page, line):
    text = _query(monkeypatch, {"/wiki/manifest.json": {"pages": [page]}})
    assert text.splitlines()[1:] == [line]


def test_a_manifest_with_null_pages_is_an_empty_index(monkeypatch):
    text = _query(monkeypatch, {"/wiki/manifest.json": {"pages": None}})
    assert text.endswith("Fallback wiki index summary:")


@pytest.mark.parametrize("hit, line", [
    ({"slug": "p1", "title": " ", "excerpt": "d"}, "- p1 (p1): d"),
    ({"slug": None, "title": "T", "excerpt": "d"}, "- T (): d"),
])
def test_a_search_line_skips_null_and_blank_fields(monkeypatch, hit, line):
    text = _query(monkeypatch, {"/wiki/search": {"results": [hit]}})
    assert text.splitlines()[1:] == [line]
