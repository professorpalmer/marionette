"""Faults of the profile copy, the Python cells, the web tools and the HTTP MCP client."""
from __future__ import annotations

import io
import json
import os
import queue
import sqlite3
import sys
import threading
import types
import urllib.error
import urllib.request
import urllib.response
from email.message import Message
from pathlib import Path

import pytest

import harness.browser_real_profile as rp
import harness.ipython_child as ipython_child
import harness.session_repl as repl
import harness.url_safety as url_safety
import harness.web_tools as web_tools
from harness.ipython_kernel import PersistentPythonKernel, get_or_create_kernel
from harness.mcp_http_client import HttpMcpClient, SafeRedirectHandler

posix_only = pytest.mark.skipif(os.name == "nt", reason="Windows has no SIGINT to a child")


# ---- copy of the browser profile ---------------------------------------------

def _set_last_used(root: Path, name: str) -> None:
    (root / "Local State").write_text(
        json.dumps({"os_crypt": {"k": "v"}, "profile": {"last_used": name, "last_active_profiles": [name]}}),
        encoding="utf-8")


def _cookie(path: Path) -> str:
    conn = sqlite3.connect(str(path))
    try:
        return conn.execute("SELECT value FROM cookies").fetchone()[0]
    finally:
        conn.close()


@pytest.fixture
def chrome(tmp_path, monkeypatch):
    """A browser folder with two profiles. ``Default`` was used last."""
    monkeypatch.setenv(rp.REAL_PROFILE_ENV, "1")
    monkeypatch.setattr(rp.Path, "home", classmethod(lambda cls: tmp_path / "home"))
    root = tmp_path / "real"
    for name in ("Default", "Profile 1"):
        profile = root / name
        profile.mkdir(parents=True)
        for rel in ("Bookmarks", "Preferences"):
            (profile / rel).write_text(name, encoding="utf-8")
        conn = sqlite3.connect(str(profile / "Cookies"))
        conn.execute("CREATE TABLE cookies (value TEXT)")
        conn.execute("INSERT INTO cookies VALUES (?)", (name,))
        conn.commit()
        conn.close()
    (root / "Default" / "Only in Default").write_text("x", encoding="utf-8")
    _set_last_used(root, "Default")
    return root


def _contents(copy_dir):
    profile = Path(copy_dir, "Default")
    texts = {(profile / rel).read_text(encoding="utf-8") for rel in ("Bookmarks", "Preferences")}
    return texts | {_cookie(profile / "Cookies")}


def test_a_change_of_the_last_used_profile_copies_all_of_the_new_one(chrome):
    copy_dir, error = rp.snapshot_real_profile("chrome", src=chrome)
    assert error is None and _contents(copy_dir) == {"Default"}
    _set_last_used(chrome, "Profile 1")
    copy_dir, error = rp.snapshot_real_profile("chrome", src=chrome)
    assert error is None and _contents(copy_dir) == {"Profile 1"}
    assert not Path(copy_dir, "Default", "Only in Default").exists()
    assert rp.existing_real_profile_copy("chrome") == copy_dir


def test_a_failed_change_of_the_profile_keeps_the_earlier_copy_whole(chrome, monkeypatch):
    copy_dir, _ = rp.snapshot_real_profile("chrome", src=chrome)
    _set_last_used(chrome, "Profile 1")
    with monkeypatch.context() as patch:
        patch.setattr(rp, "_copy_auth_db", lambda *a, **k: rp._PROFILE_LOCKED)
        assert rp.snapshot_real_profile("chrome", src=chrome) == (copy_dir, None)
    assert _contents(copy_dir) == {"Default"}
    assert not Path(copy_dir, "Default.part").exists()
    rp.snapshot_real_profile("chrome", src=chrome)
    assert _contents(copy_dir) == {"Profile 1"}


def test_the_copy_opens_the_profile_that_it_holds(chrome):
    _set_last_used(chrome, "Profile 1")
    copy_dir, _ = rp.snapshot_real_profile("chrome", src=chrome)
    state = json.loads(Path(copy_dir, "Local State").read_text(encoding="utf-8"))
    assert state == {
        "os_crypt": {"k": "v"},
        "profile": {"last_used": "Default", "last_active_profiles": ["Default"]},
    }
    assert Path(copy_dir, state["profile"]["last_used"]).is_dir()


# ---- Python cells -----------------------------------------------------------

@pytest.fixture
def session(tmp_path):
    made = types.SimpleNamespace(
        config=types.SimpleNamespace(repo=str(tmp_path), state_dir=str(tmp_path)),
        state_dir=str(tmp_path), harness_session_id="s1", _cancel=threading.Event(),
    )
    yield made
    kernel = getattr(made, "_ipython_kernel", None)
    if kernel is not None:
        kernel.close()


@pytest.mark.parametrize("source", [
    "def f(x: int): pass",
    "def f(x: int): pass\nf.__annotations__",
])
def test_an_annotation_in_a_cell_is_the_type(monkeypatch, source):
    # None in sys.modules makes the import of IPython fail.
    monkeypatch.setitem(sys.modules, "IPython", None)
    monkeypatch.setitem(sys.modules, "IPython.core.interactiveshell", None)
    runner = ipython_child._Runner()
    assert runner.backend == "stdlib"
    assert runner.run(source)["ok"]
    assert runner.ns["f"].__annotations__ == {"x": int}


@posix_only
def test_a_cell_that_handles_the_interrupt_keeps_its_result(session):
    kernel = get_or_create_kernel(session)
    kernel.execute("1")
    result = kernel.execute(
        "import time\ntry:\n    time.sleep(30)\nexcept KeyboardInterrupt:\n    pass\n6 * 7", timeout=1)
    assert (result.ok, result.output, result.error, result.timed_out) == (True, "42", "", False)


def test_a_reply_in_the_grace_time_keeps_its_own_error(tmp_path, monkeypatch):
    kernel = PersistentPythonKernel(str(tmp_path))
    kernel.execute("1")
    replies = [queue.Empty(), {"ok": False, "output": "part", "error": "ValueError: x"}]

    def reply_for(*_args):
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(kernel, "_reply_for", reply_for)
    monkeypatch.setattr(kernel._child, "interrupt", lambda: True)
    result = kernel.execute("anything", timeout=5)
    kernel.close()
    assert (result.ok, result.output, result.error, result.timed_out) == (
        False, "part", "ValueError: x", False)


@pytest.mark.parametrize("length,shown", [
    (100, "a" * 100),
    (150, "a" * 100 + "\n… [truncated 50 chars]"),
    (1001, "a" * 100 + "\n… [truncated 901 chars]"),
])
def test_the_marker_counts_each_char_that_is_not_shown(session, length, shown):
    result = get_or_create_kernel(session).execute("print('a' * %d)" % length, output_cap=100)
    assert result.output == shown


# ---- names of bound texts ---------------------------------------------------

def test_clear_of_a_name_that_is_not_bound_keeps_the_variable(session):
    kernel = get_or_create_kernel(session)
    kernel.execute("mine = 7")
    assert repl.clear_bindings(session, "mine") == 0
    assert kernel.execute("mine").output == "7"


def test_a_name_that_is_not_bound_is_named_in_the_reply(session):
    assert repl.serialize_bindings(session, ["zz"]) == "(kernel bindings empty)"
    repl.bind_text(session, "one", "1")
    repl.bind_text(session, "two", "2")
    assert repl.serialize_bindings(session, ["zz"]) == "(not bound: zz. Bound names: one, two)"
    # show_kernel itself names the missing ones beside a value that it shows.
    assert repl.serialize_bindings(session, ["one", "zz"]) == "## one\n'1'"


def test_a_long_value_says_how_much_is_not_shown(session):
    repl.bind_text(session, "big", "a" * 20000)  # The text has two quotes more.
    shown = repl.serialize_bindings(session, ["big"])
    assert shown == "## big\n'" + "a" * 11999 + "\n… [truncated 8002 chars]"


def test_a_refused_name_does_not_reach_the_kernel(session):
    store = repl._get_store(session)
    for n in range(repl.MAX_KERNEL_BINDINGS):
        store.register("n%d" % n, kind="text")
    with pytest.raises(repl.SessionReplError, match="cap reached"):
        repl.bind_text(session, "extra", "hi")
    kernel = get_or_create_kernel(session)
    assert kernel.execute("'extra' in globals()").output == "False"
    repl.bind_text(session, "n0", "a bound name can change")
    assert kernel.execute("n0").output == "'a bound name can change'"


def test_a_session_with_no_folder_binds_nothing(session):
    session.state_dir = session.config.state_dir = ""
    with pytest.raises(repl.SessionReplError, match="no state_dir"):
        repl.bind_text(session, "extra", "hi")
    assert get_or_create_kernel(session).execute("'extra' in globals()").output == "False"


# ---- addresses --------------------------------------------------------------

@pytest.mark.parametrize("url,sent", [
    ("http://example.com:0/x", "http://example.com:0/x"),
    ("http://example.com:/x", "http://example.com/x"),
    ("http://example.com:99999/x", "http://example.com:99999/x"),
])
def test_the_port_of_an_address_stays(url, sent):
    assert url_safety.normalize_url_for_request(url) == sent


@pytest.mark.parametrize("url,shown", [
    ("https://ghp_abc123@github.com/x", "https://REDACTED@github.com/x"),
    ("https://ghp_abc123:@github.com/x", "https://REDACTED@github.com/x"),
    ("https://me:word@github.com/x", "https://me:REDACTED@github.com/x"),
])
def test_a_token_as_the_user_name_is_not_shown(url, shown):
    assert url_safety.sanitize_url_for_display(url) == shown


@pytest.mark.parametrize("url,shown", [
    ("http://[bad/path?email=a@b.com&q=1", "http://[bad/path?email=a@b.com&q=1"),
    ("http://me:wo@rd@[bad/a?token=abc#x@y", "http://REDACTED@[bad/a?token=REDACTED#x@y"),
    ("http://me:p[a/ss@host/x?to=a@b", "http://REDACTED@host/x?to=a@b"),
])
def test_an_unreadable_address_keeps_its_query_and_hides_its_user(url, shown):
    assert url_safety.sanitize_url_for_display(url) == shown


# ---- web tools --------------------------------------------------------------

class _Response:
    def __init__(self, body, content_type="text/html"):
        self.body, self.headers = body, {"Content-Type": content_type}

    def read(self, _limit):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


@pytest.fixture
def pages(monkeypatch):
    """The web: each address has the answer of this dict. No request leaves."""
    answers = {}

    def urlopen(req, timeout, pinned_ip=None):
        if req.full_url not in answers:
            raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, None)
        return answers[req.full_url]

    monkeypatch.setattr(web_tools, "is_safe_url_pinned", lambda url: (True, "", "93.184.216.34"))
    monkeypatch.setattr(web_tools, "_safe_urlopen", urlopen)
    return answers


@pytest.mark.parametrize("void", ["<br>", "<br/>", "<img src=x>", "</br>"])
def test_text_after_a_title_with_a_void_tag_is_not_in_it(void):
    parser = web_tools.DDGParser()
    parser.feed('<div class="result"><a class="result__a" href="http://x">Foo' + void + 'Bar</a>'
                '<span>junk</span><a class="result__snippet">sn<b>i</b>p</a><i>more</i></div>')
    assert parser.get_results() == [{"title": "FooBar", "url": "http://x", "snippet": "snip"}]


def _pdf(monkeypatch, *lengths):
    pages = [types.SimpleNamespace(extract_text=lambda n=n: "a" * n) for n in lengths]
    monkeypatch.setitem(sys.modules, "pypdf", types.SimpleNamespace(
        PdfReader=lambda path: types.SimpleNamespace(pages=pages)))


@pytest.mark.parametrize("lengths,size,cut", [
    ((6000, 6000, 6000), 12000, True),
    ((12001,), 12000, True),
    ((6000, 5999), 12000, False),
    ((5, 0, 5), 12, False),
])
def test_the_text_of_a_pdf_fits_the_limit_that_the_notice_names(tmp_path, monkeypatch, lengths, size, cut):
    _pdf(monkeypatch, *lengths)
    path = tmp_path / "a.pdf"
    path.write_bytes(b"%PDF")
    text, notice, _ = web_tools.read_pdf(str(path)).partition(
        "\n\n... (PDF content truncated to 12000 characters) ...")
    assert (len(text), bool(notice)) == (size, cut)


@pytest.mark.parametrize("tail", [
    "", "/", "#readme", "?tab=readme-ov-file", "/#readme", "/?tab=readme-ov-file",
    "/tree/main/", "/tree/main#readme", "/tree/main/#a/b", "/tree/main/?x=1",
])
def test_an_address_of_a_repository_gives_the_readme(tail):
    url = "https://github.com/o/r" + tail
    raw = "https://raw.githubusercontent.com/o/r/%s/README.md"
    refs = ["main"] if "tree" in tail else ["main", "master"]
    assert web_tools.github_fetch_candidates(url) == [raw % ref for ref in refs] + [url]


def test_an_address_of_a_github_file_keeps_its_query():
    url = "https://github.com/o/r/raw/main/a/b.py?token=x"
    assert web_tools.github_fetch_candidates(url) == [
        "https://raw.githubusercontent.com/o/r/main/a/b.py?token=x", url]


@pytest.mark.parametrize("page", [
    "issues/5", "pull/7/files", "tree/main/src", "releases", "issues?q=is%3Aopen", "issues/5#note"])
def test_a_github_page_is_not_replaced_by_the_readme(pages, page):
    url = "https://github.com/o/r/" + page
    for ref in ("main", "master"):
        pages["https://raw.githubusercontent.com/o/r/%s/README.md" % ref] = _Response(b"REPO README")
    pages[url] = _Response(b"<p>the page</p>")
    assert web_tools.web_fetch(url) == "the page"
    for repo in ("https://github.com/o/r", "https://github.com/o/r/", "https://github.com/o/r/tree/main/"):
        assert web_tools.web_fetch(repo) == "REPO README"


@pytest.mark.parametrize("tail", ["#page=2", "?v=1#page=2", ""])
def test_a_pdf_address_with_a_fragment_is_a_pdf(pages, monkeypatch, tail):
    _pdf(monkeypatch, 3)
    url = "https://site.example.com/doc.pdf" + tail
    pages[url] = _Response(b"%PDF-1.4 raw", "application/octet-stream")
    assert web_tools.web_fetch(url) == "aaa"


def test_a_last_result_that_repeats_an_earlier_one_is_listed(pages):
    result = ('<div class="result"><a class="result__a" href="http://a.com">A</a>'
              '<a class="result__snippet">s</a></div>')
    pages["https://html.duckduckgo.com/html/?q=x"] = _Response((result * 2).encode())
    one = "Title: A\n   URL: http://a.com\n   Snippet: s"
    assert web_tools.web_search("x") == "1. " + one + "\n\n2. " + one


# ---- MCP over HTTP ----------------------------------------------------------

@pytest.fixture
def mcp_names(monkeypatch):
    """``mcp.test`` is 10.0.0.1 and each other name is 10.0.0.9."""
    monkeypatch.setattr(
        url_safety.socket, "getaddrinfo",
        lambda host, port, *a, **k: [
            (2, 1, 6, "", ("10.0.0.1" if host == "mcp.test" else "10.0.0.9", port or 0))])


@pytest.mark.parametrize("code", [307, 308])
def test_a_refused_redirect_does_not_move_the_pin(mcp_names, code):
    client = HttpMcpClient("m", "http://mcp.test/rpc")
    handler = SafeRedirectHandler(pin=client._pin)
    request = urllib.request.Request("http://mcp.test/rpc", data=b"{}", method="POST")
    with pytest.raises(urllib.error.HTTPError):
        handler.redirect_request(request, None, code, "Redirect", {}, "http://other.test/rpc")
    assert client._pin.ip == "10.0.0.1"


def test_a_followed_redirect_moves_only_its_own_call(mcp_names):
    client = HttpMcpClient("m", "http://mcp.test/rpc")
    used, in_other_thread = [], []

    class Transport(urllib.request.HTTPHandler):
        """No connection: it notes the pin, and ``mcp.test`` answers with a redirect."""

        def http_open(self, req):
            used.append((req.host, client._pin.ip))
            other = threading.Thread(target=lambda: in_other_thread.append(client._pin.ip))
            other.start()
            other.join()
            first = req.host == "mcp.test"
            headers = Message()
            headers["Content-Type"] = "application/json"
            if first:
                headers["Location"] = "http://other.test/rpc"
            reply = urllib.response.addinfourl(
                io.BytesIO(b'{"jsonrpc": "2.0", "id": 1, "result": {}}'),
                headers, req.full_url, 302 if first else 200)
            reply.msg = "Found" if first else "OK"
            return reply

    client._opener = urllib.request.build_opener(Transport, SafeRedirectHandler(pin=client._pin))
    client.call_tool("t", {})
    client.call_tool("t", {})
    assert used == [("mcp.test", "10.0.0.1"), ("other.test", "10.0.0.9")] * 2
    assert in_other_thread == ["10.0.0.1"] * 4
