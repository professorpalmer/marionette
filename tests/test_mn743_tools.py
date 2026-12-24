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
from harness.ipython_kernel import PersistentPythonKernel, get_or_create_kernel
from harness.mcp_client import McpError, StdioMcpClient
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


def test_stop_of_a_cell_that_ignores_the_interrupt_says_that_the_user_stopped_it(session):
    kernel = get_or_create_kernel(session)
    kernel.execute("1")
    threading.Timer(0.5, session._cancel.set).start()
    result = kernel.execute(
        "import signal, time\nsignal.signal(signal.SIGINT, signal.SIG_IGN)\ntime.sleep(60)", timeout=30)
    assert result.error.startswith("Stopped by the user.") and "variables are gone" in result.error
    assert not result.timed_out


@pytest.mark.parametrize("cell", [
    "class Bad:\n    def __repr__(self): raise ValueError('no text')\nBad()",
    "class Bad:\n    def __repr__(self): raise SystemExit(2)\nBad()",
    "import sys; sys.stdout.close()",
])
def test_a_value_that_has_no_text_keeps_the_variables(session, cell):
    kernel = get_or_create_kernel(session)
    kernel.execute("keep = 1")
    failed = kernel.execute(cell)
    assert not failed.ok and failed.error.startswith("Traceback")
    assert kernel.execute("keep").output == "1"


def test_half_of_a_surrogate_pair_does_not_reach_the_history(session):
    kernel = get_or_create_kernel(session)
    assert kernel.execute(r"print('a\ud800b')").output == "a\ufffdb"
    error = kernel.execute(r"raise ValueError('x\udc00')").error
    assert error.encode("utf-8") and error.endswith("x\ufffd")
    assert kernel.execute(r"print('\ud83d\ude00')").output == "\U0001f600"


def test_a_kernel_that_ends_in_a_cell_is_no_time_limit(tmp_path, monkeypatch):
    kernel = PersistentPythonKernel(str(tmp_path))
    kernel.execute("1")
    # The system can still count the process as alive when its pipe is closed.
    monkeypatch.setattr(kernel._child, "alive", lambda: True)
    result = kernel.execute("import os; os._exit(3)")
    assert "exited during the cell" in result.error and not result.timed_out
    kernel.close()


# ---- names of bound texts ---------------------------------------------------

def test_a_binding_with_the_name_of_a_builtin_breaks_no_later_call(session):
    for name in ("globals", "next", "print", "pprint"):
        repl.bind_text(session, name, "text of " + name)
    repl.bind_text(session, "after", "still works")
    shown = repl.serialize_bindings(session)
    for name in ("globals", "next", "print", "pprint"):
        assert "'text of " + name + "'" in shown
    assert "still works" in shown and "Traceback" not in shown


@pytest.mark.parametrize("name", ["class", "__import__", "__builtins__"])
def test_a_python_word_is_refused_with_a_short_reason(session, name):
    repl.bind_text(session, "before", "still here")
    with pytest.raises(repl.SessionReplError) as caught:
        repl.bind_text(session, name, "x")
    assert str(caught.value) == "kernel binding name is a word of Python: '%s'" % name
    assert "still here" in repl.serialize_bindings(session)


def test_an_emoji_in_a_bound_text_stays_one_character(session):
    repl.bind_text(session, "face", "a \U0001f600 b")
    assert "a \U0001f600 b" in repl.serialize_bindings(session, ["face"])
    assert get_or_create_kernel(session).execute("len(face)").output == "5"


def test_clear_frees_the_text_and_leaves_other_variables(session):
    kernel = get_or_create_kernel(session)
    kernel.execute("mine = 7")
    repl.bind_text(session, "one", "1")
    repl.bind_text(session, "two", "2")
    repl.clear_bindings(session, "one")
    assert kernel.execute("'one' in globals(), 'two' in globals()").output == "(False, True)"
    assert repl.clear_bindings(session) == 1
    assert kernel.execute("'two' in globals(), mine").output == "(False, 7)"


def test_a_name_in_the_file_is_never_code(session):
    Path(session.state_dir, repl.BINDINGS_FILENAME).write_text('{"6*7": {}}', encoding="utf-8")
    assert repl.serialize_bindings(session) == "## 6*7\n'<missing>'"


def test_a_damaged_list_of_names_is_kept_and_blocks_nothing(session):
    path = Path(session.state_dir, repl.BINDINGS_FILENAME)
    path.write_bytes(b'{"a\xff')
    repl.bind_text(session, "fresh", "1")
    assert [row["name"] for row in repl.list_bindings(session)] == ["fresh"]
    kept = list(path.parent.glob(repl.BINDINGS_FILENAME + ".corrupt.*"))
    assert [p.read_bytes() for p in kept] == [b'{"a\xff']


def test_two_sessions_that_bind_at_once_lose_no_name(tmp_path, monkeypatch):
    load = repl.SessionReplStore._load

    def slow_load(self):
        data = load(self)
        time.sleep(0.05)
        return data

    monkeypatch.setattr(repl.SessionReplStore, "_load", slow_load)
    threads = [
        threading.Thread(
            target=lambda n=n: repl.SessionReplStore(str(tmp_path)).register("n%d" % n, kind="text"))
        for n in range(5)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(repl.SessionReplStore(str(tmp_path)).list_meta()) == 5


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


def test_a_broken_browser_connection_is_made_again(engine, monkeypatch):
    engine._SESSION.ws = _Page(broken=True)
    monkeypatch.setattr(engine, "_wait_for_page_ws", lambda port, seconds: "ws://page")
    monkeypatch.setattr(engine, "_WS", lambda url: _Page())
    assert "ConnectionError" in browser.browser_get_text()
    assert browser.browser_get_text() == "page text"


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


def test_a_page_text_with_half_an_emoji_is_valid_text(engine):
    engine._SESSION.ws = _Page(value="cut \ud83d")
    assert browser.browser_get_text() == "cut \ufffd"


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


@pytest.fixture
def raw_bridge(monkeypatch):
    """A desktop bridge that answers with the bytes in ``reply``."""
    state = types.SimpleNamespace(reply=b"")

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.wfile.write(state.reply)
            self.close_connection = True

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(desktop_browser, "_endpoint", (server.server_port, "a" * 64))
    yield state
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize("body,shown", [
    (b'{"ok": true, "result": "\\ud800x"}', "\ufffdx"),
    (b'{"ok": false, "error": "\\ud800x"}', "desktop browser bridge failed: \ufffdx"),
])
def test_a_desktop_reply_with_half_a_pair_is_valid_text(raw_bridge, body, shown):
    raw_bridge.reply = b"HTTP/1.0 200 OK\r\n\r\n" + body
    assert desktop_browser.call("s", "get_text") == shown


def test_a_damaged_desktop_reply_warns_before_a_second_try(raw_bridge):
    raw_bridge.reply = b"HELLO\r\n\r\n"
    assert "Inspect the page before retrying" in desktop_browser.call("s", "click", {"ref": "@e1"})


def _cookies(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE cookies (value TEXT)")
    conn.execute("INSERT INTO cookies VALUES (?)", (value,))
    conn.commit()
    conn.close()


def test_a_locked_cookie_file_keeps_the_earlier_copy(tmp_path):
    src, dst = tmp_path / "src" / "Cookies", tmp_path / "copy" / "Cookies"
    _cookies(src, "signed in")
    assert rp._copy_auth_db(src, dst) is None
    before = dst.read_bytes()
    locker = sqlite3.connect(str(src))
    locker.execute("BEGIN EXCLUSIVE")
    try:
        assert rp._copy_auth_db(src, dst, timeout_s=0.2) == rp._PROFILE_LOCKED
        assert rp._copy_auth_db(src, tmp_path / "new" / "Cookies", timeout_s=0.2) == rp._PROFILE_LOCKED
    finally:
        locker.close()
    assert dst.read_bytes() == before
    assert os.listdir(str(dst.parent)) == ["Cookies"]
    assert os.listdir(str(tmp_path / "new")) == []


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


def test_an_address_that_cannot_be_read_is_shown_with_no_secret():
    # An older Python reads this address, so the user name stays.
    shown = url_safety.sanitize_url_for_display("http://me:word@[x]/a.pdf?q=1&token=abc")
    assert shown.replace("me:REDACTED", "REDACTED") == "http://REDACTED@[x]/a.pdf?q=1&token=REDACTED"


@pytest.mark.parametrize("url,host", [
    ("http://[2606:4700::1111]/", "[2606:4700::1111]"),
    ("http://[2606:4700::1111]:8080/", "[2606:4700::1111]:8080"),
])
def test_an_ipv6_address_keeps_its_brackets(no_proxy, monkeypatch, url, host):
    asked = []

    def connect(address, *_args, **_kwargs):
        asked.append(address)
        raise OSError("no connection")

    monkeypatch.setattr(web_tools.socket, "create_connection", connect)
    web_tools.web_fetch(url)
    assert asked[0] == ("2606:4700::1111", 8080 if "8080" in url else 80)
    assert url_safety.normalize_url_for_request(url) == "http://%s/" % host


def test_a_site_local_address_is_private():
    assert url_safety.is_safe_url("http://[fec0::1]/") == (
        False, "blocked private or reserved IP address fec0::1")


def test_an_empty_class_does_not_end_a_search():
    parser = web_tools.DDGParser()
    parser.feed('<div class="result"><a class="result__a" href="https://a.example/">One</a>'
                '<a class>x</a><b class>y</b></div>')
    assert parser.get_results()[0]["title"] == "One"


def _use_proxy(monkeypatch, port):
    monkeypatch.setenv("http_proxy", "http://me:word@127.0.0.1:%d" % port)


def test_plain_http_goes_to_the_proxy(no_proxy, public_names, web_server, monkeypatch):
    _use_proxy(monkeypatch, web_server.port)
    assert web_tools.web_fetch("http://site.example.com/page") == "hello"
    assert web_server.seen == [("http://site.example.com/page", "site.example.com")]


def test_plain_http_goes_to_a_proxy_that_is_https(no_proxy, public_names, monkeypatch):
    asked = []

    def connect(address, *_args, **_kwargs):
        asked.append(address)
        raise OSError("no connection")

    monkeypatch.setenv("http_proxy", "https://127.0.0.1:3129")
    monkeypatch.setattr(web_tools.socket, "create_connection", connect)
    web_tools.web_fetch("http://site.example.com/")
    with pytest.raises(McpError):
        HttpMcpClient("m", "http://mcp.example.com/rpc").call_tool("t", {})
    assert asked == [("127.0.0.1", 3129)] * 2


def test_a_damaged_proxy_address_does_not_show_its_password(no_proxy, public_names, monkeypatch):
    monkeypatch.setenv("https_proxy", "http:/me:pa55word@host:1")
    client = HttpMcpClient("m", "https://mcp.example.com/rpc")
    with pytest.raises(McpError) as caught:
        client.start()
    texts = [
        web_tools.web_fetch("https://site.example.com/"),
        web_tools.web_search("x"),
        web_tools.read_pdf("https://site.example.com/a.pdf"),
        str(caught.value),
    ]
    for text in texts:
        assert "proxy URL" in text and "pa55word" not in text


@pytest.fixture
def fake_pdf(monkeypatch):
    page = types.SimpleNamespace(extract_text=lambda: "half \ud83d end")
    monkeypatch.setitem(sys.modules, "pypdf", types.SimpleNamespace(
        PdfReader=lambda path: types.SimpleNamespace(pages=[page])))


def test_a_pdf_with_half_an_emoji_is_valid_text(fake_pdf, tmp_path):
    path = tmp_path / "a.pdf"
    path.write_bytes(b"%PDF")
    assert web_tools.read_pdf(str(path)) == "half \ufffd end"


def test_a_pdf_address_can_have_a_space_and_an_accent(no_proxy, fake_pdf, web_server, monkeypatch):
    monkeypatch.setenv("HARNESS_ALLOW_PRIVATE_URLS", "1")
    text = web_tools.read_pdf("http://me:word@127.0.0.1:%d/a caf\u00e9.pdf" % web_server.port)
    assert text == "half \ufffd end"
    assert web_server.seen == [("/a%20caf%C3%A9.pdf", "127.0.0.1:%d" % web_server.port)]


# ---- MCP --------------------------------------------------------------------

_HALF_REPLY = {"jsonrpc": "2.0", "id": 1, "result": {"content": [{"type": "text", "text": "\ud800x"}]}}


def test_an_http_mcp_server_behind_a_proxy(no_proxy, public_names, web_server, monkeypatch):
    _use_proxy(monkeypatch, web_server.port)
    web_server.reply, web_server.type = json.dumps(_HALF_REPLY).encode(), "application/json"
    client = HttpMcpClient("m", "http://mcp.example.com/rpc")
    assert client.call_tool("t", {})["content"][0]["text"] == "\ufffdx"
    assert web_server.seen == [("http://mcp.example.com/rpc", "mcp.example.com")]


def test_an_mcp_address_with_a_password_does_not_show_it(no_proxy, public_names, monkeypatch):
    def refuse(*_args, **_kwargs):
        raise OSError("no connection")

    monkeypatch.setattr(web_tools.socket, "create_connection", refuse)
    client = HttpMcpClient("m", "http://user:pa55word@mcp.example.com/rpc")
    with pytest.raises(McpError) as caught:
        client.call_tool("t", {})
    assert "no connection" in str(caught.value) and "pa55word" not in str(caught.value)


def test_an_mcp_header_that_cannot_be_sent_does_not_show_its_key(no_proxy, web_server):
    client = HttpMcpClient(
        "m", "http://127.0.0.1:%d/rpc" % web_server.port, headers={"X-Api-Key": "abc123secret\n"})
    with pytest.raises(McpError) as caught:
        client.start()
    assert "header cannot hold" in str(caught.value)
    assert "abc123secret" not in "".join(traceback.format_exception(
        type(caught.value), caught.value, None))
    assert web_server.seen == []


def test_a_stdio_mcp_result_with_half_a_pair_is_valid_text():
    server = (
        "import json, sys\n"
        "for line in sys.stdin:\n"
        "    m = json.loads(line)\n"
        "    if 'id' in m:\n"
        "        print(json.dumps({'jsonrpc': '2.0', 'id': m['id'], 'result': {'text': '\\ud800x'}}), flush=True)\n"
    )
    client = StdioMcpClient("m", sys.executable, ["-c", server])
    client.start()
    try:
        assert client.call_tool("t", {}) == {"text": "\ufffdx"}
    finally:
        client.stop()
