"""Faults of the profile copy, the Python cells, the web tools and the HTTP MCP client."""
from __future__ import annotations

import io
import json
import os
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



# ---- names of bound texts ---------------------------------------------------


def test_a_name_that_is_not_bound_is_named_in_the_reply(session):
    assert repl.serialize_bindings(session, ["zz"]) == "(kernel bindings empty)"
    repl.bind_text(session, "one", "1")
    repl.bind_text(session, "two", "2")
    assert repl.serialize_bindings(session, ["zz"]) == "(not bound: zz. Bound names: one, two)"
    # show_kernel itself names the missing ones beside a value that it shows.
    assert repl.serialize_bindings(session, ["one", "zz"]) == "## one\n'1'"



# ---- addresses --------------------------------------------------------------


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



@pytest.mark.parametrize("tail", ["#page=2", "?v=1#page=2", ""])
def test_a_pdf_address_with_a_fragment_is_a_pdf(pages, monkeypatch, tail):
    _pdf(monkeypatch, 3)
    url = "https://site.example.com/doc.pdf" + tail
    pages[url] = _Response(b"%PDF-1.4 raw", "application/octet-stream")
    assert web_tools.web_fetch(url) == "aaa"



# ---- MCP over HTTP ----------------------------------------------------------

@pytest.fixture
def mcp_names(monkeypatch):
    """``mcp.test`` is 10.0.0.1 and each other name is 10.0.0.9."""
    monkeypatch.setattr(
        url_safety.socket, "getaddrinfo",
        lambda host, port, *a, **k: [
            (2, 1, 6, "", ("10.0.0.1" if host == "mcp.test" else "10.0.0.9", port or 0))])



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
