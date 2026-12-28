"""Files, the project list, anchors and internal addresses: third round."""
from __future__ import annotations

import json

import pytest

from harness import codegraph_preflight, hash_edit
from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.internal_uri import InternalUriContext, resolve_internal_uri
from harness.pilot import PilotAction


@pytest.fixture(autouse=True)
def _scratch_home(tmp_path, monkeypatch):
    home = tmp_path / "user"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path / "state"))
    (tmp_path / "state").mkdir()


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    return root



# -- the branch --------------------------------------------------------------



# -- codegraph.json ----------------------------------------------------------


@pytest.mark.parametrize("value", ["{}", '""', "0", "false"])
def test_an_exclude_that_is_no_list_is_not_written_over(repo, value):
    config = repo / "codegraph.json"
    text = '{"exclude": %s, "include": ["src/**"]}' % value
    config.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match="not a list"):
        codegraph_preflight.merge_codegraph_excludes(str(repo), ["a/**"])
    assert config.read_text(encoding="utf-8") == text


@pytest.mark.parametrize("text", ["{}", '{"exclude": null}', '{"exclude": []}'])
def test_no_exclude_yet_takes_the_new_ones(repo, text):
    config = repo / "codegraph.json"
    config.write_text(text, encoding="utf-8")
    codegraph_preflight.merge_codegraph_excludes(str(repo), ["a/**"])
    assert json.loads(config.read_text(encoding="utf-8")) == {"exclude": ["a/**"]}


# -- anchors -----------------------------------------------------------------


@pytest.fixture
def read(repo, tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_HASH_EDIT", "1")
    session = ConversationalSession(HarnessConfig(
        repo=str(repo.resolve()), swarm_adapter="demo", state_dir=str(tmp_path / "state")))

    def run(name, **kw):
        ok, _, shown = session._do_read_file(PilotAction(kind="read_file", path=name, **kw))
        assert ok, shown
        return shown

    return run


def test_the_anchor_of_an_empty_file_takes_an_insert(repo, read):
    path = repo / "empty.txt"
    path.write_text("", encoding="utf-8")
    mark = hash_edit.content_hash("")
    assert read("empty.txt") == f"[@anchor file hash={mark} lines=0-0]\n[@/anchor]\n"
    assert f"[@anchor range hash={mark} lines=0-0]" in read("empty.txt", start_line=1, limit=5)

    op = hash_edit.HashEditOp.from_dict({"op": "insert", "after_line": 0, "anchor": mark, "text": "one"})
    assert hash_edit.apply_hash_edits_to_file(str(path), [op]).ok
    assert path.read_text(encoding="utf-8") == "one"



# -- conflicts ---------------------------------------------------------------


def _conflict(repo, tmp_path, text, uri):
    (repo / "a.txt").write_text(text, encoding="utf-8")
    ctx = InternalUriContext(state_dir=str(tmp_path / "state"), repo=str(repo))
    return resolve_internal_uri(uri, ctx).content



@pytest.mark.parametrize("strategy", ["ours", "theirs"])
def test_a_divider_does_not_hide_or_cut_a_conflict(repo, tmp_path, strategy):
    # Each side has lines that only look like markers.
    ours = "=======text\n|||||||text\nours\n"
    theirs = ">>>>>>>\n>>>>>>>text\ntheirs\n"
    text = f"<<<<<<<\n<<<<<<< o\n{ours}=======\n{theirs}>>>>>>> t\nend\n"
    shown = _conflict(repo, tmp_path, text, f"conflict://resolve/a.txt?strategy={strategy}")
    assert "would_change_file: True" in shown
    side = ours if strategy == "ours" else theirs
    assert shown.split("\n\n", 1)[1] == f"<<<<<<<\n{side}end\n"
    regions = json.loads(_conflict(repo, tmp_path, text, "conflict://a.txt"))["regions"]
    assert regions == [{"start_line": 2, "end_line": 10}]
