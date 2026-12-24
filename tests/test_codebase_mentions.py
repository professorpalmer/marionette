"""@codebase mention: first-class token + CodeGraph resolve honesty."""
from __future__ import annotations

import os
import tempfile
import threading
import urllib.parse
import unicodedata
import urllib.request
from http.server import ThreadingHTTPServer
from unittest.mock import MagicMock, patch

from harness.mention_context import (
    _in_address,
    _unspaced,
    codebase_mention_query,
    expand_codebase_mention,
    extract_mention_tokens,
    format_codebase_mention_block,
    format_codebase_mention_failure,
    format_codebase_mention_skip,
    is_codebase_mention,
)

import pytest


@pytest.fixture(autouse=True)
def _workspace_owns_its_codegraph_index(monkeypatch):
    # These fixtures fake CodeGraph readiness for a temp repo with no index.
    monkeypatch.setattr("harness.codegraph_inject.index_in_scope", lambda repo: True)


def _server():
    import harness.server as srv

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.Handler)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    return httpd, port, srv


def _get(port, path, headers=None):
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", headers=headers or {}, method="GET"
    )
    return urllib.request.urlopen(req, timeout=10)


def test_extract_mention_tokens_codebase():
    assert extract_mention_tokens("use @codebase please") == ["codebase"]
    assert extract_mention_tokens("@codebase:AuthService") == ["codebase:AuthService"]
    assert extract_mention_tokens('@codebase:"spaced query"') == ["codebase:spaced query"]
    assert extract_mention_tokens("@codebase @folder:src @symbol:Foo") == [
        "codebase",
        "folder:src",
        "symbol:Foo",
    ]
    # Must not treat bare file token "codebase" as a path when typed as @codebase
    assert is_codebase_mention("codebase")
    assert is_codebase_mention("codebase:Auth")
    assert not is_codebase_mention("src/codebase.ts")
    assert codebase_mention_query("codebase") == ""
    assert codebase_mention_query("codebase:Auth") == "Auth"


def test_format_codebase_mention_honesty_helpers():
    block = format_codebase_mention_block("codebase", "CG BODY")
    assert "--- Codebase: @codebase ---" in block
    assert "CG BODY" in block
    assert "skipped" in format_codebase_mention_skip(
        "codebase:Auth", reason="CodeGraph unavailable",
    )
    assert "@codebase:Auth" in format_codebase_mention_skip(
        "codebase:Auth", reason="x",
    )
    assert "failed to resolve" in format_codebase_mention_failure(
        "codebase", error="boom",
    )


def test_expand_codebase_mention_skip_when_unavailable():
    with tempfile.TemporaryDirectory() as tmpdir:
        repo = os.path.realpath(tmpdir)
        with patch("puppetmaster.codegraph.codegraph_available", return_value=False):
            block = expand_codebase_mention(repo, "codebase")
        assert "--- Codebase: @codebase ---" in block
        assert "skipped" in block
        assert "CodeGraph unavailable" in block


def test_expand_codebase_mention_skip_when_not_ready():
    with tempfile.TemporaryDirectory() as tmpdir:
        repo = os.path.realpath(tmpdir)
        with patch("puppetmaster.codegraph.codegraph_available", return_value=True), patch(
            "puppetmaster.codegraph.codegraph_ready", return_value=False
        ):
            block = expand_codebase_mention(repo, "codebase:Auth")
        assert "@codebase:Auth" in block
        assert "skipped" in block
        assert "not ready" in block


def test_expand_codebase_mention_skip_when_empty():
    with tempfile.TemporaryDirectory() as tmpdir:
        repo = os.path.realpath(tmpdir)
        with patch("puppetmaster.codegraph.codegraph_available", return_value=True), patch(
            "puppetmaster.codegraph.codegraph_ready", return_value=True
        ), patch(
            "puppetmaster.codegraph.codegraph_context", return_value=None
        ):
            block = expand_codebase_mention(repo, "codebase", task_fallback="find Auth")
        assert "skipped" in block
        assert "no context" in block


def test_expand_codebase_mention_success():
    with tempfile.TemporaryDirectory() as tmpdir:
        repo = os.path.realpath(tmpdir)
        with patch("puppetmaster.codegraph.codegraph_available", return_value=True), patch(
            "puppetmaster.codegraph.codegraph_ready", return_value=True
        ), patch(
            "puppetmaster.codegraph.codegraph_context",
            return_value="- **Foo** in bar.py",
        ) as mock_ctx, patch(
            "puppetmaster.codegraph.codegraph_prompt_section",
            return_value="Shared CodeGraph context for this task:\n```\n- **Foo**\n```",
        ):
            block = expand_codebase_mention(repo, "codebase:Foo")
        mock_ctx.assert_called_once_with(task="Foo", cwd=repo)
        assert "--- Codebase: @codebase:Foo ---" in block
        assert "Shared CodeGraph context" in block
        assert "skipped" not in block
        assert "failed" not in block


def test_expand_codebase_mention_failure_honesty():
    with tempfile.TemporaryDirectory() as tmpdir:
        repo = os.path.realpath(tmpdir)
        with patch("puppetmaster.codegraph.codegraph_available", return_value=True), patch(
            "puppetmaster.codegraph.codegraph_ready", return_value=True
        ), patch(
            "puppetmaster.codegraph.codegraph_context",
            side_effect=RuntimeError("cg boom"),
        ):
            block = expand_codebase_mention(repo, "codebase")
        assert "failed to resolve" in block
        assert "cg boom" in block


def test_at_codebase_resolution_on_send_success(owned_server, monkeypatch):
    with tempfile.TemporaryDirectory() as tmpdir:
        real_tmp = os.path.realpath(tmpdir)
        mock_pilot = owned_server._pilot
        mock_pilot.send = MagicMock(side_effect=lambda *_a, **_k: (_ for _ in ()))
        mock_pilot.drain_swarm_results = MagicMock(return_value=[])

        with patch("harness.server._pilot", mock_pilot), patch(
            "harness.server._pilot_preflight", return_value=None
        ), patch(
            "puppetmaster.codegraph.codegraph_available", return_value=True
        ), patch(
            "puppetmaster.codegraph.codegraph_ready", return_value=True
        ), patch(
            "puppetmaster.codegraph.codegraph_context",
            return_value="- **Auth** in auth.py",
        ), patch(
            "puppetmaster.codegraph.codegraph_prompt_section",
            return_value="Shared CodeGraph context:\n```\n- **Auth**\n```",
        ):
            httpd, port, srv_inst = _server()
            try:
                monkeypatch.setattr(srv_inst._cfg, "repo", real_tmp)
                headers = {
                    "Content-Type": "application/json",
                    "X-Harness-Token": srv_inst._TOKEN,
                }
                assert srv_inst._runners.get(srv_inst._sessions.active) is mock_pilot

                msg = "  Explain @codebase:Auth\n\t"
                res = _get(
                    port,
                    "/api/chat?message=" + urllib.parse.quote(msg),
                    headers,
                )
                while True:
                    line = res.readline().decode()
                    if not line or '{"kind": "done"}' in line or '{"kind": "error"' in line:
                        break

                mock_pilot.send.assert_called_once()
                sent_msg = mock_pilot.send.call_args[0][0]
                receipt, = mock_pilot.input_receipts()
                assert receipt["original_text"] == msg
                assert mock_pilot.send.call_args.kwargs["input_id"] == receipt["id"]
                assert sent_msg != receipt["original_text"]
                assert "Referenced codebase:" in sent_msg
                assert "--- Codebase: @codebase:Auth ---" in sent_msg
                assert "Shared CodeGraph context" in sent_msg
                assert "Explain @codebase:Auth" in sent_msg
                # Must not fall through to symbol search for "codebase:Auth"
                assert "Referenced symbols:" not in sent_msg
            finally:
                httpd.shutdown()


def test_at_codebase_resolution_on_send_skip_unavailable(owned_server, monkeypatch):
    with tempfile.TemporaryDirectory() as tmpdir:
        real_tmp = os.path.realpath(tmpdir)
        mock_pilot = owned_server._pilot
        mock_pilot.send = MagicMock(side_effect=lambda *_a, **_k: (_ for _ in ()))
        mock_pilot.drain_swarm_results = MagicMock(return_value=[])

        with patch("harness.server._pilot", mock_pilot), patch(
            "harness.server._pilot_preflight", return_value=None
        ), patch(
            "puppetmaster.codegraph.codegraph_available", return_value=False
        ):
            httpd, port, srv_inst = _server()
            try:
                monkeypatch.setattr(srv_inst._cfg, "repo", real_tmp)
                headers = {
                    "Content-Type": "application/json",
                    "X-Harness-Token": srv_inst._TOKEN,
                }
                assert srv_inst._runners.get(srv_inst._sessions.active) is mock_pilot

                res = _get(
                    port,
                    "/api/chat?message=" + urllib.parse.quote("use @codebase"),
                    headers,
                )
                while True:
                    line = res.readline().decode()
                    if not line or '{"kind": "done"}' in line or '{"kind": "error"' in line:
                        break

                sent_msg = mock_pilot.send.call_args[0][0]
                receipt, = mock_pilot.input_receipts()
                assert receipt["original_text"] == "use @codebase"
                assert mock_pilot.send.call_args.kwargs["input_id"] == receipt["id"]
                assert sent_msg != receipt["original_text"]
                assert "Referenced codebase:" in sent_msg
                assert "--- Codebase: @codebase ---" in sent_msg
                assert "skipped" in sent_msg
                assert "CodeGraph unavailable" in sent_msg
                # Never silent bare-token fallthrough into symbol search
                assert "Referenced symbols:" not in sent_msg
            finally:
                httpd.shutdown()


def test_a_blank_query_is_no_query():
    from harness.mention_context import codebase_mention_query

    assert codebase_mention_query("codebase: ") == ""
    assert codebase_mention_query("codebase: auth flow ") == "auth flow"


def test_a_folder_whose_name_starts_with_two_dots_is_listed(tmp_path):
    from harness.mention_context import list_folder_entries

    (tmp_path / "..data").mkdir()
    (tmp_path / "..data" / "a.txt").write_text("a", encoding="utf-8")
    assert list_folder_entries(str(tmp_path), str(tmp_path / "..data"))[0] == ["..data/a.txt"]


@pytest.mark.parametrize("message,tokens", [
    ("please read @a.py.", ["a.py"]), ("see @src/a.py: it fails", ["src/a.py"]), ("ask @symbol:Foo.", ["symbol:Foo"]),
    ("list @.. and @src/.", ["..", "src/."]), ('open @"a b."', ["a b."]),
    ("use @codebase:auth.", ["codebase:auth"]), ('use @codebase:"a b".', ["codebase:a b"]), ("use @codebase.", ["codebase"]),
    ("open @codebase.py and @codebases", ["codebase.py", "codebases"]), ("use @codebase:", ["codebase"]),
    ("see @src/: the files", ["src/"]), ("see @src/.: x", ["src/."]), ("mail bob@example.com or a.b+c@d.org", []),
    ("@docs/\u8bf4\u660e.md @caf\u00e9.py @cafe\u0301.py", ["docs/\u8bf4\u660e.md", "caf\u00e9.py", "cafe\u0301.py"]),
    ("\u770b@a.py\u8fd9\u4e2a\uff0c@v1.2\u8bf4\u660e.md", ["a.py", "v1.2\u8bf4\u660e.md"]), ("@codebase:caf\u00e9.", ["codebase:caf\u00e9"]), ("\u770b@a.py\u8fd9\u4e2a.", ["a.py"]), ("@a.py\u8fd9\u4e2a:", ["a.py"]),
    ("@my.caf\u00e9 @my.cafe\u0301. @a.\u0444\u0430\u0439\u043b @x.b\u0444", ["my.caf\u00e9", "my.cafe\u0301", "a.\u0444\u0430\u0439\u043b", "x.b\u0444"]),
    ("@a.py\ub97c @b.py\u3092 @c.py\u0e19\u0e35\u0e49", ["a.py", "b.py", "c.py"]),
    ("jos\u00e9@example.com jose\u0301@example.com \u0438\u0432\u0430\u043d@example.com", []),
    ("@a.py\u314b\u314b @b.py\U00020000 @c.py\uff76\uff85 \u0e14\u0e39@d.py", ["a.py", "b.py", "c.py", "d.py"]),
    ("\u30b5\u30fc\u30d0\u30fc@a.py \u4eba\u3005@b.py @c.py\u30fc \uff8a\uff9e\uff70@d.py", ["a.py", "b.py", "c.py", "d.py"]),
    ("\u05d3\u05e0@example.com \u0645\u062d\u0645\u062f@example.com \u092e\u094b\u0939\u0928@example.com bob\u0663@example.com", []),
    ("@a.\u05e7\u05d5\u05d1\u05e5 @notes.txt\u05e9\u05dc", ["a.\u05e7\u05d5\u05d1\u05e5", "notes.txt\u05e9\u05dc"]),
    ("\u2460@a.py\u2461@b.py \u3031@c.py\u303c", ["a.py", "b.py", "c.py"]),
    ("@.gitignore\u8bf4\u660e @a.properties\u8bf4\u660e @.env_local\u8bf4", [".gitignore", "a.properties", ".env_local"]),
    ("@codebase\u00e9.py @codebases @codebase.py @codebase/a @codebase-x", ["codebase\u00e9.py", "codebases", "codebase.py", "codebase/a", "codebase-x"]),
    ("@codebase\u91cc\u7684\u767b\u5f55 @codebase\u8bf4\u660e.md @codebase, @codebase:a/b.", ["codebase", "codebase\u8bf4\u660e.md", "codebase", "codebase:a/b"]),
    ("@codebase:\"two words\" @codebase:\u767b\u5f55 @codebase: @folder:codebase", ["codebase:two words", "codebase:\u767b\u5f55", "codebase", "folder:codebase"]),
    ("@folder: and @symbol:", []), ("(@a.py) \u770b@b.py", ["a.py", "b.py"]), ("@folder:src @symbol:Run", ["folder:src", "symbol:Run"]),
])
def test_the_end_of_a_sentence_is_no_part_of_a_mention(message, tokens):
    from harness.mention_context import extract_mention_tokens

    assert extract_mention_tokens(message) == tokens


def test_an_absolute_path_is_not_a_folder_of_the_workspace(tmp_path):
    from harness.mention_context import resolve_repo_dir

    (tmp_path / "etc").mkdir()
    inside = os.path.realpath(tmp_path / "etc")
    assert resolve_repo_dir(str(tmp_path), "/etc") is None
    assert resolve_repo_dir(str(tmp_path), "etc/") == resolve_repo_dir(str(tmp_path), inside) == inside


def test_a_sentence_end_never_changes_a_mention():
    import itertools

    from harness.mention_context import extract_mention_tokens

    ends = ["".join(marks) for n in range(5) for marks in itertools.product(".:", repeat=n)]
    for end in ends:
        dots = end.split(":")[0]  # "@src/." and "@.." are names, and a colon is in no name.
        assert extract_mention_tokens("in @src/" + end) == ["src/" + dots], end
        assert extract_mention_tokens("in @src/a.py" + end) == ["src/a.py"], end
        assert extract_mention_tokens("in @codebase:auth" + end) == ["codebase:auth"], end
        assert extract_mention_tokens("in @codebase" + end) == ["codebase"], end
        assert extract_mention_tokens("in @" + end) == ([dots] if dots else []), end
    parts = ("a", "b.py", "/", ".", "\u8fd9", "\u00e9", "v1.2", "-")
    for name in map("".join, itertools.product(parts, repeat=4)):
        if name[-1] in "/.":  # "@.." and "@src/." are names themselves.
            continue
        (token,) = extract_mention_tokens("@" + name)
        assert name.startswith(token) and extract_mention_tokens("@" + token) == [token], name
        assert token == name or "\u8fd9" in name[len(token):], name  # Only Chinese words are cut.
        for end in (".", ":", "...", " x", ".:", "\u3002"):
            assert extract_mention_tokens("@" + name + end) == [token], (name, end)


def test_the_rule_for_text_beside_a_mention_holds_in_each_unicode_block():
    # Thai and Lao, Burmese, Korean, Khmer, Japanese and Chinese. The code reads names, this test reads blocks.
    unspaced = ((0xe00, 0xeff), (0x1000, 0x109f), (0x1100, 0x11ff), (0x1780, 0x17ff), (0x2e80, 0x31ff),
                (0x3400, 0x4dbf), (0x4e00, 0xa4cf), (0xa960, 0xa97f), (0xac00, 0xd7ff), (0xf900, 0xfaff),
                (0xff66, 0xffdc), (0x20000, 0x3ffff))
    # Latin, Greek, Cyrillic, Hebrew, Arabic, the scripts of India, Georgian, Ethiopic, Cherokee, Mongolian.
    spaced = ((0x80, 0xdff), (0x10a0, 0x10ff), (0x1200, 0x167f), (0x1800, 0x18af), (0x1e00, 0x1fff), (0xff10, 0xff5a))
    seen = {True: 0, False: 0}
    for beside, blocks in ((True, unspaced), (False, spaced)):
        for code in (code for first, last in blocks for code in range(first, last + 1)):
            char = chr(code)
            if not char.isalnum():
                continue
            if char.isdecimal():  # A digit is part of an address or a name in each script.
                assert not _unspaced(char) and _in_address("x" + char), hex(code)
                continue
            # Each letter gets the two rules. Whole messages, which are slower, take one letter in 40 of Chinese and Korean.
            assert _unspaced(char) is beside and _in_address("x" + char) is not beside, hex(code)
            seen[beside] += 1
            if seen[beside] % 40 == 0 or not 0x3400 <= code:
                assert extract_mention_tokens(char + "@a.py") == (["a.py"] if beside else []), hex(code)
                assert extract_mention_tokens("@a.py" + char) == ["a.py" if beside else "a.py" + char], hex(code)
    assert seen[True] > 80_000 and seen[False] > 3_000
