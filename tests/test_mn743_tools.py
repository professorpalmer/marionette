"""Faults of the Python cells, the browser, the web tools and the MCP clients."""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
import traceback
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

import harness.browser as browser
import harness.browser_real_profile as rp
import harness.desktop_browser as desktop_browser
import harness.session_repl as repl
import harness.url_safety as url_safety
import harness.web_tools as web_tools
from harness.ipython_kernel import get_or_create_kernel
from harness.mcp_client import McpError
from harness.mcp_http_client import HttpMcpClient

posix_only = pytest.mark.skipif(os.name == "nt", reason="Windows has no SIGINT to a child")
PUBLIC_IP = "93.184.216.34"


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


@posix_only
def test_stop_ends_a_cell_and_keeps_the_variables(session):
    kernel = get_or_create_kernel(session)
    assert kernel.execute("keep = 41").ok
    timer = threading.Timer(0.3, session._cancel.set)
    timer.start()
    started = time.monotonic()
    result = get_or_create_kernel(session).execute("import time; time.sleep(30)")
    assert time.monotonic() - started < 15
    assert (result.ok, result.error, result.timed_out) == (False, "interrupted", False)
    session._cancel.clear()
    assert kernel.execute("keep + 1").output == "42"



# ---- names of bound texts ---------------------------------------------------


def test_clear_frees_the_text_and_leaves_other_variables(session):
    kernel = get_or_create_kernel(session)
    kernel.execute("mine = 7")
    repl.bind_text(session, "one", "1")
    repl.bind_text(session, "two", "2")
    repl.clear_bindings(session, "one")
    assert kernel.execute("'one' in globals(), 'two' in globals()").output == "(False, True)"
    assert repl.clear_bindings(session) == 1
    assert kernel.execute("'two' in globals(), mine").output == "(False, 7)"



def test_an_encrypted_session_writes_no_name_in_plain(session, tmp_path, monkeypatch):
    pytest.importorskip("cryptography")
    from harness import seal

    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path))
    master = b"k" * 32
    os.makedirs(seal.seal_dir(), exist_ok=True)
    Path(seal.config_path()).write_text(
        json.dumps({"key_id": seal.key_id(master).hex(), "enabled": True}), encoding="utf-8")
    seal.unlock(master)
    try:
        seal.create_session("s1")
        repl.bind_text(session, "very_private_name", "x")
        assert [row["name"] for row in repl.list_bindings(session)] == ["very_private_name"]
        for path in tmp_path.rglob("*"):
            assert not path.is_file() or b"very_private_name" not in path.read_bytes()
    finally:
        seal.lock()
        seal._sealed_ids.clear()


# ---- browser ----------------------------------------------------------------

@pytest.fixture
def engine(tmp_path, monkeypatch):
    """The real engine with a session of its own, and a file in the place of Chrome."""
    chrome = tmp_path / "chrome"
    chrome.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    chrome.chmod(0o755)
    monkeypatch.setenv("PM_BROWSER_CHROME", str(chrome))
    monkeypatch.setenv("PM_BROWSER_CDP_PORT", "9")
    monkeypatch.setenv("PM_BROWSER_USER_DATA_DIR", str(tmp_path / "profile"))
    monkeypatch.setattr(desktop_browser, "_endpoint", None)
    eng = browser._engine
    monkeypatch.setattr(eng, "_SESSION", eng._Session())
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("a browser started"))
    return eng


class _Page:
    """The DevTools socket of a page. *broken* fails each read, as a closed one does."""

    def __init__(self, broken=False, value="page text"):
        self.broken, self.value, self.sent = broken, value, {}

    def send(self, text):
        if self.broken:
            raise ConnectionError("ws closed")
        self.sent = json.loads(text)

    def recv(self):
        return json.dumps({"id": self.sent["id"], "result": {"result": {"value": self.value}}})

    def close(self):
        self.broken = True



def test_a_new_connection_to_our_own_browser_still_owns_it(engine, monkeypatch):
    session = engine._SESSION
    proc = types.SimpleNamespace(pid=None, poll=lambda: 0)
    session.ws, session.proc = _Page(broken=True), proc
    session.owns_proc, session.profile_dir = True, "/own/profile"
    monkeypatch.setattr(engine, "_wait_for_page_ws", lambda port, seconds: "ws://page")
    monkeypatch.setattr(engine, "_WS", lambda url: _Page())
    browser.browser_get_text()
    assert browser.browser_get_text() == "page text"
    assert (session.proc, session.owns_proc, session.profile_dir) == (proc, True, "/own/profile")


@pytest.mark.parametrize("shared", [True, False])
def test_the_browser_gets_no_key(engine, monkeypatch, tmp_path, shared):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    monkeypatch.setenv("HARNESS_TOKEN", "test-token")
    monkeypatch.setenv("KEPT_FOR_CHROME", "yes")
    if not shared:
        monkeypatch.delenv("PM_BROWSER_CDP_PORT")
        monkeypatch.delenv("PM_BROWSER_USER_DATA_DIR")
        monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    started = []

    def popen(args, **kwargs):
        started.append(kwargs.get("env"))
        return types.SimpleNamespace(pid=None, poll=lambda: 0)

    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(engine, "_wait_for_page_ws", lambda port, seconds: None)
    browser.browser_get_text()
    assert len(started) == 1 and started[0] is not None
    assert started[0]["KEPT_FOR_CHROME"] == "yes"
    assert not {"OPENROUTER_API_KEY", "HARNESS_TOKEN"} & set(started[0])



def test_a_sign_in_page_with_half_an_emoji_is_valid_text(engine, monkeypatch):
    from harness.browser_auth import browser_auth_handoff

    monkeypatch.setenv("PM_BROWSER_HEADED", "1")
    monkeypatch.setattr(engine, "_JANITOR", False)
    monkeypatch.setattr(engine.time, "sleep", lambda seconds: None)
    engine._SESSION.ws, engine._SESSION.headed = _Page(value="cut \ud83d"), True
    assert "Title: cut \ufffd\n" in browser_auth_handoff("http://127.0.0.1:9/")


def test_two_pictures_in_one_second_are_two_files(engine, tmp_path, monkeypatch):
    monkeypatch.setattr(engine.time, "time", lambda: 1000.0)
    engine._SESSION.ws = _Page()
    texts = []
    for data in ("b25l", "dHdv"):  # "one" and "two"
        monkeypatch.setattr(engine._SESSION, "_cmd", lambda *a, data=data, **k: {"data": data})
        texts.append(browser.browser_screenshot(str(tmp_path / "shots")))
    paths = [Path(t[len("Saved screenshot to "):t.index(" (view it")]) for t in texts]
    assert [p.read_bytes() for p in paths] == [b"one", b"two"]



def _cookies(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE cookies (value TEXT)")
    conn.execute("INSERT INTO cookies VALUES (?)", (value,))
    conn.commit()
    conn.close()



@posix_only
def test_a_relative_link_in_the_profile_is_copied(tmp_path, monkeypatch):
    monkeypatch.setenv(rp.REAL_PROFILE_ENV, "1")
    monkeypatch.setattr(rp.Path, "home", classmethod(lambda cls: tmp_path / "home"))
    profile = tmp_path / "real" / "Default"
    _cookies(profile / "Cookies", "x")
    (profile / "Bookmarks.real").write_text("marks", encoding="utf-8")
    (profile / "Bookmarks").symlink_to("Bookmarks.real")
    (profile / "Gone").symlink_to("nothing")
    (profile / "Zoom").write_text("last", encoding="utf-8")
    copy_dir, error = rp.snapshot_real_profile("chrome", src=tmp_path / "real")
    assert error is None
    assert Path(copy_dir, "Default", "Bookmarks").read_text(encoding="utf-8") == "marks"
    assert Path(copy_dir, "Default", "Zoom").read_text(encoding="utf-8") == "last"


# ---- web tools --------------------------------------------------------------

@pytest.fixture
def no_proxy(monkeypatch):
    for name in ("http_proxy", "https_proxy", "all_proxy", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.upper(), raising=False)


@pytest.fixture
def public_names(monkeypatch):
    """Each name has a public address. Addresses of this machine stay as they are."""
    real = url_safety.socket.getaddrinfo

    def lookup(host, port, *args, **kwargs):
        if host in ("127.0.0.1", PUBLIC_IP):
            return real(host, port, *args, **kwargs)
        return [(2, 1, 6, "", (PUBLIC_IP, port or 0))]

    monkeypatch.setattr(url_safety.socket, "getaddrinfo", lookup)


@pytest.fixture
def web_server():
    """A server on this machine that keeps each request and answers ``reply``."""
    state = types.SimpleNamespace(seen=[], reply=b"hello", type="text/plain")

    class Handler(BaseHTTPRequestHandler):
        def _answer(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            state.seen.append((self.path, self.headers["Host"]))
            self.send_response(200)
            self.send_header("Content-Type", state.type)
            self.send_header("Content-Length", str(len(state.reply)))
            self.end_headers()
            self.wfile.write(state.reply)

        do_GET = do_POST = _answer

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    state.port = server.server_port
    yield state
    server.shutdown()
    server.server_close()


def test_the_password_of_an_address_is_not_shown_and_not_sent(no_proxy, web_server, monkeypatch):
    monkeypatch.setenv("HARNESS_ALLOW_PRIVATE_URLS", "1")
    url = "http://user:pa55word@127.0.0.1:%d/page" % web_server.port
    assert web_tools.web_fetch(url) == "hello"
    assert web_server.seen == [("/page", "127.0.0.1:%d" % web_server.port)]


def test_no_error_of_a_fetch_has_the_password(no_proxy, public_names, monkeypatch):
    def refuse(*_args, **_kwargs):
        raise OSError("no connection")

    monkeypatch.setattr(web_tools.socket, "create_connection", refuse)
    for url in ("http://user:pa55word@site.example.com/", "http://user:pa55word@ho\u2100st/"):
        text = web_tools.web_fetch(url)
        assert "pa55word" not in text and "nonnumeric" not in text




@pytest.fixture
def fake_pdf(monkeypatch):
    page = types.SimpleNamespace(extract_text=lambda: "half \ud83d end")
    monkeypatch.setitem(sys.modules, "pypdf", types.SimpleNamespace(
        PdfReader=lambda path: types.SimpleNamespace(pages=[page])))



def test_a_pdf_address_can_have_a_space_and_an_accent(no_proxy, fake_pdf, web_server, monkeypatch):
    monkeypatch.setenv("HARNESS_ALLOW_PRIVATE_URLS", "1")
    text = web_tools.read_pdf("http://me:word@127.0.0.1:%d/a caf\u00e9.pdf" % web_server.port)
    assert text == "half \ufffd end"
    assert web_server.seen == [("/a%20caf%C3%A9.pdf", "127.0.0.1:%d" % web_server.port)]


# ---- MCP --------------------------------------------------------------------

_HALF_REPLY = {"jsonrpc": "2.0", "id": 1, "result": {"content": [{"type": "text", "text": "\ud800x"}]}}



def test_an_mcp_header_that_cannot_be_sent_does_not_show_its_key(no_proxy, web_server):
    client = HttpMcpClient(
        "m", "http://127.0.0.1:%d/rpc" % web_server.port, headers={"X-Api-Key": "abc123secret\n"})
    with pytest.raises(McpError) as caught:
        client.start()
    assert "header cannot hold" in str(caught.value)
    assert "abc123secret" not in "".join(traceback.format_exception(
        type(caught.value), caught.value, None))
    assert web_server.seen == []
