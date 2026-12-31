import os
import re
import socket
import tempfile
import pytest

from harness.web_tools import web_search, web_fetch, read_pdf


class FakeResponse:
    def __init__(self, content: bytes, headers: dict = None):
        self.content = content
        self.headers = headers if headers is not None else {}

    def read(self, amt=None):
        # Mirror http.client.HTTPResponse.read(amt=None): an optional byte cap.
        # web_tools now does bounded reads (response.read(MAX_BYTES + 1)) to
        # guard against memory exhaustion, so the mock must accept the arg.
        if amt is None:
            return self.content
        return self.content[:amt]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass


@pytest.fixture
def mock_urlopen(monkeypatch):
    """Fixture to mock urllib.request.urlopen."""
    calls = []

    def _mock(req, timeout=None, pinned_ip=None):
        # web_tools routes all fetches through _safe_urlopen(req, timeout) (an
        # SSRF-safe opener that re-validates redirect hops). Accept timeout
        # positionally-or-by-keyword and pinned_ip so this mock matches that call shape.
        url = req.full_url if hasattr(req, "full_url") else req
        calls.append(url)
        
        if "duckduckgo.com" in url:
            html = """
            <html>
            <body>
            <div class="result results_links results_links_deep web-result">
                <h2 class="result__title">
                    <a class="result__a" href="https://example1.com">Example 1</a>
                </h2>
                <span class="result__snippet">This is the first mock search result snippet.</span>
            </div>
            <div class="result results_links results_links_deep web-result">
                <h2 class="result__title">
                    <a class="result__a" href="https://example2.com">Example 2</a>
                </h2>
                <span class="result__snippet">This is the second mock search result snippet.</span>
            </div>
            </body>
            </html>
            """
            return FakeResponse(html.encode("utf-8"), {"Content-Type": "text/html"})
        elif "testpage.com" in url:
            html = """
            <html>
            <head><title>Test Page</title><style>body { color: red; }</style></head>
            <body>
            <script>console.log("hello");</script>
            <h1>Main Heading</h1>
            <p>This is a paragraph of text on the test page.</p>
            </body>
            </html>
            """
            return FakeResponse(html.encode("utf-8"), {"Content-Type": "text/html"})
        elif "testpdf.com" in url:
            return FakeResponse(b"%PDF-1.4 mock pdf data", {"Content-Type": "application/pdf"})
        elif "testjson.com" in url:
            return FakeResponse(b'{"key": "value"}', {"Content-Type": "application/json"})
        else:
            return FakeResponse(b"Bare text response", {"Content-Type": "text/plain"})

    def _mock_getaddrinfo(host, port, *args, **kwargs):
        return [
            (
                socket.AF_INET,
                socket.SOCK_STREAM,
                socket.IPPROTO_TCP,
                "",
                ("93.184.216.34", port or 0),
            )
        ]

    monkeypatch.setattr("harness.url_safety.socket.getaddrinfo", _mock_getaddrinfo)
    import harness.web_tools as _wt; monkeypatch.setattr(_wt, "_safe_urlopen", _mock)
    return calls


def test_web_search_success(mock_urlopen):
    res = web_search("test query")
    assert "Example 1" in res
    assert "https://example1.com" in res
    assert "This is the first mock search result snippet." in res
    assert "Example 2" in res
    assert "https://example2.com" in res



def test_web_fetch_html(mock_urlopen):
    res = web_fetch("http://testpage.com")
    assert "Main Heading" in res
    assert "This is a paragraph" in res
    assert "color: red" not in res
    assert "console.log" not in res



def test_the_rest_of_a_long_page_stays_readable(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from harness import web_tools
    from harness.config import HarnessConfig
    from harness.conversation import ConversationalSession

    lines = [f"line {i}: " + "x" * 60 for i in range(1, 1001)] + ["the answer is 42"]
    page = "\n".join(lines).encode()

    class Response:
        headers = {"Content-Type": "text/plain"}

        def read(self, _limit):
            return page

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    monkeypatch.setattr(web_tools, "is_safe_url_pinned", lambda _url: (True, "", "93.184.216.34"))
    monkeypatch.setattr(web_tools, "_safe_urlopen", lambda *_a, **_k: Response())
    session = ConversationalSession(HarnessConfig(state_dir=str(tmp_path), repo=str(tmp_path)))
    session.harness_session_id = "web-page"
    ok, _, text = session._do_web_fetch(SimpleNamespace(url="https://docs.example/a", tool_call_id="c1"))
    assert ok and "the answer is 42" not in text
    address = re.search(r"spill://\S+(?=:)", text).group(0)
    start = int(re.search(r"start_line (\d+)", text).group(1))
    # The first line of the rest is the one that the cut went through.
    assert f"line {start}: " in text and f"line {start + 1}: " not in text
    ok, _, rest = session._do_read_file(SimpleNamespace(path=address, start_line=990, limit=20, arguments={}))
    assert ok and "the answer is 42" in rest

    # A page of one long line has a second part to read too.
    page = b"x" * 90_000 + b"the answer is 43"
    _, _, text = session._do_web_fetch(SimpleNamespace(url="https://docs.example/b", tool_call_id="c2"))
    address = re.search(r"spill://\S+(?=:)", text).group(0)
    ok, _, rest = session._do_read_file(SimpleNamespace(path=address, start_line=40, limit=10, arguments={}))
    assert ok and "the answer is 43" in rest and len(rest) < 15_000


def test_read_pdf_confinement_logic():
    with tempfile.TemporaryDirectory() as tmpdir:
        real_tmp = os.path.realpath(tmpdir)
        res = read_pdf("../outside.pdf", workspace_repo=real_tmp)
        assert "Path traversal attempt rejected" in res



# -- TOCTOU DNS-rebinding: pinned IP tests -----------------------------------

def _patch_resolve(monkeypatch, ip):
    """Force socket.getaddrinfo to resolve any host to the given IP."""
    def fake_getaddrinfo(host, port, *args, **kwargs):
        fam = 10 if ":" in ip else 2  # AF_INET6 / AF_INET
        return [(fam, 1, 6, "", (ip, port or 0))]
    monkeypatch.setattr("harness.url_safety.socket.getaddrinfo", fake_getaddrinfo)



def test_fetch_one_blocked_url_no_request(monkeypatch):
    """Verify that a blocked URL never reaches _safe_urlopen."""
    _patch_resolve(monkeypatch, "10.0.0.5")
    called = []

    def mock_safe_urlopen(req, timeout, pinned_ip=None):
        called.append(True)
        return FakeResponse(b"", {"Content-Type": "text/plain"})

    import harness.web_tools as wt
    monkeypatch.setattr(wt, "_safe_urlopen", mock_safe_urlopen)

    from harness.web_tools import _fetch_one
    result = _fetch_one("http://10.0.0.5/secret", 5)
    assert "unsafe URL" in result
    assert not called, "_safe_urlopen should not be called for blocked URLs"


# -- Redirect SSRF: pinned validation + re-pin across hops --------------------


def test_redirect_to_metadata_blocked_even_with_hatch(monkeypatch):
    import urllib.error
    import urllib.request
    from harness.web_tools import _SafeRedirectHandler

    monkeypatch.setenv("HARNESS_ALLOW_PRIVATE_URLS", "1")
    handler = _SafeRedirectHandler()
    req = urllib.request.Request("https://example.com/start")
    with pytest.raises(urllib.error.HTTPError):
        handler.redirect_request(
            req, fp=None, code=302, msg="Found",
            headers={}, newurl="http://169.254.169.254/latest/meta-data/",
        )
