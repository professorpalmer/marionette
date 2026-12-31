from __future__ import annotations

import os
import re
import socket
import urllib.request
import urllib.parse
import urllib.error
import html.parser
from typing import Callable, Optional

from harness.url_safety import (
    _strip_zone_id,
    is_safe_url_pinned,
    normalize_url_for_request,
    redact_userinfo,
)
from harness.paths import is_safe_path
from harness.text_clean import replace_lone_surrogates
from pmharness.drivers.stoppable_net import (
    StoppableHTTPConnection, StoppableHTTPHandler, StoppableHTTPSConnection, StoppableHTTPSHandler,
    open_connection,
)

WEB_FETCH_LIMIT = 16000
WEB_FETCH_MAX_BYTES = 8 * 1024 * 1024  # 8 MiB


class _PinnedIP:
    """Mutable pinned-IP holder shared by redirect + transport handlers.

    Redirects re-resolve and update ``.ip`` so the next hop connects to the
    newly validated address rather than the original pin (DNS-rebinding /
    cross-host redirect safety).
    """

    __slots__ = ("ip",)

    def __init__(self, ip: Optional[str] = None):
        self.ip = ip


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Re-validate EVERY redirect hop with is_safe_url_pinned.

    urlopen()'s default opener silently follows 30x redirects, so a
    safe-looking URL can 302 to an internal address (cloud metadata
    169.254.169.254, localhost, RFC-1918) and defeat the initial check.
    Each hop is re-validated with a fresh DNS resolve; when a shared
    ``_PinnedIP`` is present the pin is updated so the next connection
    matches the validated target.
    """

    def __init__(self, pin: Optional[_PinnedIP] = None, *args, **kwargs):
        self._pin = pin
        super().__init__(*args, **kwargs)

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        ok, reason, pinned_ip = is_safe_url_pinned(newurl)
        if not ok:
            raise urllib.error.HTTPError(
                newurl, code, f"unsafe redirect target ({reason})", headers, fp
            )
        if self._pin is not None and pinned_ip:
            self._pin.ip = _strip_zone_id(pinned_ip)
        # Normalize the vetted target the same way direct fetches are normalized.
        newurl = normalize_url_for_request(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


# Module-level opener that re-checks redirect hops for SSRF safety. Used for all
# outbound fetches instead of the bare urllib.request.urlopen.
_SAFE_OPENER = urllib.request.build_opener(
    StoppableHTTPHandler, StoppableHTTPSHandler, _SafeRedirectHandler)


def connect_pinned(conn) -> socket.socket:
    """Connect to the pinned address, else to another validated address of the host.

    A name can have one address where nothing listens (``localhost`` is ``::1``
    and ``127.0.0.1``). Each other address must pass the rule that the pinned
    address passed.
    """
    from .url_safety import _check_ip

    pinned = conn._pinned_ip
    try:
        return open_connection((pinned, conn.port), conn.timeout, conn.source_address)
    except OSError:
        allow_private = not _check_ip(pinned, False)[0]
        try:
            infos = socket.getaddrinfo(conn.host, conn.port, type=socket.SOCK_STREAM)
        except (OSError, UnicodeError):
            infos = []
        for address in dict.fromkeys(_strip_zone_id(info[4][0]) for info in infos):
            if address == pinned or not _check_ip(address, allow_private)[0]:
                continue
            try:
                return open_connection(
                    (address, conn.port), conn.timeout, conn.source_address)
            except OSError:
                continue
        raise


class _Pinned:
    """Connects to *pinned_ip* and not to the address of the host name.

    The host name stays for the Host header, TLS SNI and the certificate.
    """

    def __init__(self, *args, pinned_ip=None, **kwargs):
        self._pinned_ip = pinned_ip
        super().__init__(*args, **kwargs)

    def dial(self, address, timeout, source_address):
        # With a proxy, ``host`` is the proxy and the pin is the target.
        if self._pinned_ip and not self._tunnel_host:
            return connect_pinned(self)
        return super().dial(address, timeout, source_address)


class _PinnedIPHTTPConnection(_Pinned, StoppableHTTPConnection):
    pass


class _PinnedIPHTTPSConnection(_Pinned, StoppableHTTPSConnection):
    pass


class _PinnedIPHTTPHandler(urllib.request.HTTPHandler):
    """HTTPHandler that injects a pinned-IP transport."""

    def __init__(self, pin: Optional[_PinnedIP] = None, *args, **kwargs):
        self._pin = pin if pin is not None else _PinnedIP()
        super().__init__(*args, **kwargs)

    def http_open(self, req):
        # With a proxy, the connection goes to the proxy and not to the pin.
        pinned_ip = None if req.has_proxy() else self._pin.ip
        return self.do_open(
            lambda *a, **kw: _PinnedIPHTTPConnection(
                *a, pinned_ip=pinned_ip, **kw
            ),
            req,
        )


class _PinnedIPHTTPSHandler(urllib.request.HTTPSHandler):
    """HTTPSHandler that injects a pinned-IP transport."""

    def __init__(self, pin: Optional[_PinnedIP] = None, *args, **kwargs):
        self._pin = pin if pin is not None else _PinnedIP()
        super().__init__(*args, **kwargs)

    def https_open(self, req):
        # Plain HTTP through an HTTPS proxy comes here with no tunnel.
        pinned_ip = None if req.has_proxy() else self._pin.ip
        return self.do_open(
            lambda *a, **kw: _PinnedIPHTTPSConnection(
                *a, pinned_ip=pinned_ip, **kw
            ),
            req,
        )


def _make_pinned_opener(pinned_ip: str):
    """Build an opener that connects to *pinned_ip* while preserving the
    original hostname in HTTP Host headers and HTTPS SNI / certificate
    verification. Redirect hops re-validate with is_safe_url_pinned and
    update the shared pin so validation and connection always match.
    """
    pin = _PinnedIP(_strip_zone_id(pinned_ip))
    return urllib.request.build_opener(
        _PinnedIPHTTPHandler(pin=pin),
        _PinnedIPHTTPSHandler(pin=pin),
        _SafeRedirectHandler(pin=pin),
    )


def _safe_urlopen(req, timeout, pinned_ip=None):
    """urlopen replacement that validates redirect targets (SSRF guard).

    When *pinned_ip* is provided the opener connects to that IP instead of
    re-resolving the hostname, closing the TOCTOU DNS-rebinding window.
    """
    if pinned_ip:
        opener = _make_pinned_opener(pinned_ip)
        return opener.open(req, timeout=timeout)
    return _SAFE_OPENER.open(req, timeout=timeout)


# The first part of a github.com address that is a page of GitHub and no owner.
_GITHUB_PAGES = frozenset({
    "about", "account", "advisories", "apps", "codespaces", "collections", "contact", "customer-stories", "dashboard",
    "discussions", "enterprise", "events", "explore", "features", "issues", "join", "login", "logout", "marketplace",
    "new", "notifications", "organizations", "orgs", "password_reset", "pricing", "pulls", "readme", "resources",
    "search", "security", "sessions", "settings", "signup", "site", "solutions", "sponsors", "stars", "team", "topics",
    "trending", "users", "watching", "why-github",
})


def github_fetch_candidates(url: str) -> list[str]:
    """Rewrite a GitHub web-UI URL to raw.githubusercontent.com candidates.

    The github.com HTML pages are almost entirely navigation chrome, so fetching
    them for their text yields noise and blows the truncation budget. The raw
    host returns the actual file, which is what a fetch of a repo/file wants.
    Another page (an issue, a pull request, a subfolder) has no raw file.
    Returns an ordered list to try; the original URL is always the last fallback.
    """
    match = re.match(r"https?://github\.com/([^/?#]+)/([^/?#]+)(.*)$", url, re.IGNORECASE)
    if not match:
        return [url]
    owner, repo = match.group(1), match.group(2)
    if owner.lower() in _GITHUB_PAGES:
        return [url]
    if repo.endswith(".git"):
        repo = repo[: -len(".git")]
    rest = match.group(3)
    page = re.split(r"[?#]", rest)[0]

    file_match = re.match(r"/(?:blob|raw)/([^/]+)/(.+)$", rest)
    if file_match and not page.endswith("/"):  # A slash at the end: a folder.
        ref, path = file_match.group(1), file_match.group(2)
        return [f"https://raw.githubusercontent.com/{owner}/{repo}/{ref}/{path}", url]

    page = page.rstrip("/")  # "/?tab=readme" is the repo too.
    tree_match = re.match(r"/tree/([^/]+)$", page)
    if page and not tree_match:
        return [url]
    refs = [tree_match.group(1)] if tree_match else ["main", "master"]
    candidates = [
        f"https://raw.githubusercontent.com/{owner}/{repo}/{ref}/README.md" for ref in refs
    ]
    candidates.append(url)
    return candidates


class DDGParser(html.parser.HTMLParser):
    def __init__(self):
        super().__init__()
        self.results = []
        self.current_result = None
        self.stack = []  # stack of (tag, attrs_dict)

    def handle_starttag(self, tag, attrs):
        attrs_dict = dict(attrs)
        self.stack.append((tag, attrs_dict))
        cls = str(attrs_dict.get("class") or "")

        # html.duckduckgo.com check
        if tag == "div" and "result" in cls.split():
            if self.current_result:
                self.results.append(self.current_result)
            self.current_result = {"title": "", "url": "", "snippet": "", "_title_chunks": [], "_snippet_chunks": []}
        # lite.duckduckgo.com check
        elif tag == "table" and "result-table" in cls.split():
            if self.current_result:
                self.results.append(self.current_result)
            self.current_result = {"title": "", "url": "", "snippet": "", "_title_chunks": [], "_snippet_chunks": []}

        if self.current_result:
            if tag == "a":
                href = str(attrs_dict.get("href") or "")
                if href.startswith("/l/") or "uddg=" in href:
                    parsed = urllib.parse.urlparse(href)
                    qs = urllib.parse.parse_qs(str(parsed.query))
                    if "uddg" in qs:
                        href = qs["uddg"][0]
                if "result__a" in cls.split() or "result-link" in cls.split():
                    self.current_result["url"] = href

    def handle_data(self, data):
        if not self.current_result or not self.stack:
            return
        
        for tag, attrs in reversed(self.stack):
            cls = attrs.get("class") or ""
            if tag == "a" and ("result__a" in cls.split() or "result-link" in cls.split()):
                self.current_result["_title_chunks"].append(data)
                break
            elif "result__snippet" in cls.split() or "result-snippet" in cls.split():
                self.current_result["_snippet_chunks"].append(data)
                break

    def handle_endtag(self, tag):
        # A void tag such as <br> has no end tag: it goes with its parent.
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                return

    def get_results(self):
        last = [self.current_result] if self.current_result else []

        final_results = []
        for r in self.results + last:
            title = "".join(r.get("_title_chunks", [])).strip()
            snippet = "".join(r.get("_snippet_chunks", [])).strip()
            if title or r.get("url"):
                final_results.append({
                    "title": title or "No Title",
                    "url": r.get("url", ""),
                    "snippet": snippet or "No Snippet"
                })
        return final_results


_LINE_TAGS = (
    "p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "li", "dt", "dd", "caption", "option",
    "section", "article", "header", "footer", "nav", "main", "aside", "address", "blockquote", "pre",
    "ul", "ol", "dl", "table", "form", "fieldset", "legend", "figure", "figcaption", "details", "summary", "hr",
)
_HEAD_TAGS = ("title", "base", "link", "meta", "script", "style", "noscript", "template")


class HTMLToTextParser(html.parser.HTMLParser):
    def __init__(self):
        super().__init__()
        self.text_parts = []
        self.ignore_stack = []

    def _end_open_head(self, tag):
        """A page can leave out </head>. Then a tag of the body, or plain text, ends the head."""
        if self.ignore_stack == ["head"] and tag not in _HEAD_TAGS:
            self.ignore_stack.pop()

    def handle_starttag(self, tag, attrs):
        self._end_open_head(tag)
        if tag in ("script", "style", "head", "noscript", "iframe", "template") or (
                tag == "title" and self.ignore_stack):
            self.ignore_stack.append(tag)
        elif self.ignore_stack:
            return
        elif tag in _LINE_TAGS or tag == "br":
            self.text_parts.append("\n")
        elif tag in ("td", "th"):
            self.text_parts.append(" ")

    def handle_data(self, data):
        if data.strip():
            self._end_open_head(None)
        if not self.ignore_stack:
            self.text_parts.append(data)

    def handle_endtag(self, tag):
        if self.ignore_stack and self.ignore_stack[-1] == tag:
            self.ignore_stack.pop()
            return
        self._end_open_head(tag)
        if tag in _LINE_TAGS and not self.ignore_stack:
            self.text_parts.append("\n")

    def get_text(self) -> str:
        raw_text = "".join(self.text_parts)
        lines = []
        for line in raw_text.splitlines():
            cleaned = line.strip()
            if cleaned:
                lines.append(cleaned)
        return "\n".join(lines)


def web_search(query: str, timeout: int = 10) -> str:
    try:
        query_encoded = urllib.parse.quote_plus(query)
        url = f"https://html.duckduckgo.com/html/?q={query_encoded}"
        ok, reason, pinned_ip = is_safe_url_pinned(url)
        if not ok:
            return f"Refused to search the web: unsafe URL ({reason})."
        url = normalize_url_for_request(url)
        req = urllib.request.Request(url, headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/115.0.0.0 Safari/537.36"
        })
        with _safe_urlopen(req, timeout, pinned_ip=pinned_ip) as response:
            # Cap the read to WEB_FETCH_MAX_BYTES to prevent memory exhaustion.
            raw_bytes = response.read(WEB_FETCH_MAX_BYTES + 1)
            if len(raw_bytes) > WEB_FETCH_MAX_BYTES:
                raw_bytes = raw_bytes[:WEB_FETCH_MAX_BYTES]
                html_content = raw_bytes.decode("utf-8", errors="replace")
                html_content += f"\n\n... (truncated to {WEB_FETCH_MAX_BYTES} bytes)"
            else:
                html_content = raw_bytes.decode("utf-8", errors="replace")
        
        parser = DDGParser()
        parser.feed(html_content)
        parser.close()
        results = parser.get_results()[:5]
        if not results:
            return "No results found. (DuckDuckGo may have rate-limited or blocked this request. Please try again or use another search query.)"
        
        lines = []
        for i, r in enumerate(results, 1):
            lines.append(f"{i}. Title: {r['title']}")
            lines.append(f"   URL: {r['url']}")
            lines.append(f"   Snippet: {r['snippet']}")
            lines.append("")
        return "\n".join(lines).strip()
    except Exception as e:
        return f"Error searching the web: {redact_userinfo(e)}"


# read_file goes by lines, so a page that is one long line (JSON, minified text)
# must have line ends in the saved copy. Without them only its start is readable.
_SAVED_LINE_CHARS = 2000
_LONG_LINE = re.compile(r"[^\n]{%d}(?=[^\n])" % _SAVED_LINE_CHARS)


def _truncate(text: str, source_url: str, save: Optional[Callable[[str], str]] = None) -> str:
    """The first part of a long page. *save* keeps the whole text and gives its address."""
    if len(text) <= WEB_FETCH_LIMIT:
        return text
    from harness.api.redaction import redact_key_shapes

    # The text above the cut is the start of the saved copy, so the line number is right for both.
    text, splits = _LONG_LINE.subn(lambda m: m.group(0) + "\n", redact_key_shapes(text))
    if len(text) <= WEB_FETCH_LIMIT:
        return text
    address = save(text) if save is not None else ""
    if address:
        note = f"Lines are split after {_SAVED_LINE_CHARS:,} characters there. " if splits else ""
        shown = text[:WEB_FETCH_LIMIT]
        # The cut is inside this line, so it is the first one that is not complete.
        line = shown.count("\n") + 1
        return shown + (
            f"\n\n... [the page has {len(text):,} characters and {text.count(chr(10)) + 1:,} lines; "
            f"only the first {WEB_FETCH_LIMIT:,} characters are above. The text above does not show what "
            f"the rest says. {note}The whole page is at {address}: use read_file on it with start_line {line} "
            f"{'and a limit ' if splits else ''}"
            "before you conclude that something is not there]"
        )
    hint = (
        f"\n\n... (truncated to {WEB_FETCH_LIMIT} chars). To read more, fetch a more "
        "specific URL -- e.g. a raw file on raw.githubusercontent.com, or a "
        "documentation subpage -- rather than re-fetching the same page."
    )
    return text[:WEB_FETCH_LIMIT] + hint


_CHARSET = re.compile(r"charset\s*=\s*[\"']?\s*([\w.:-]+)", re.IGNORECASE)
_DECLARED = re.compile(rb"<(?:meta|\?xml)\b[^>]*?(?:charset|encoding)\s*=\s*[\"']?\s*([\w.:-]+)", re.IGNORECASE)


def _page_text(raw: bytes, content_type: str, is_markup: bool) -> str:
    """The text of a page in the character set that its header, or the page itself, names."""
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw[3:].decode("utf-8", errors="replace")
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", errors="replace")
    named = _CHARSET.search(content_type)
    name = named.group(1) if named else ""
    if not name and is_markup:
        declared = _DECLARED.search(raw[:4096])
        name = declared.group(1).decode("ascii", "replace") if declared else ""
    # Browsers read Latin-1 as its Windows form, which has more characters.
    if name.lower() in ("iso-8859-1", "latin-1", "latin1", "us-ascii", "ascii"):
        name = "windows-1252"
    try:
        return raw.decode(name or "utf-8", errors="replace")
    except (LookupError, ValueError):
        return raw.decode("utf-8", errors="replace")


def _fetch_one(url: str, timeout: int, save: Optional[Callable[[str], str]] = None) -> str:
    ok, reason, pinned_ip = is_safe_url_pinned(url)
    if not ok:
        return f"Refused to fetch web page: unsafe URL ({reason})."
    url = normalize_url_for_request(url)
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/115.0.0.0 Safari/537.36"
    })
    with _safe_urlopen(req, timeout, pinned_ip=pinned_ip) as response:
        content_type = response.headers.get("Content-Type", "").lower()

        if "application/pdf" in content_type or urllib.parse.urlsplit(url).path.lower().endswith(".pdf"):
            # Cap the read to WEB_FETCH_MAX_BYTES to prevent memory exhaustion.
            pdf_data = response.read(WEB_FETCH_MAX_BYTES + 1)
            if len(pdf_data) > WEB_FETCH_MAX_BYTES:
                return f"Refused to fetch PDF: exceeds {WEB_FETCH_MAX_BYTES // 1024 // 1024} MiB size cap."
            import tempfile
            with tempfile.NamedTemporaryFile(delete=False, suffix=".pdf") as tmp:
                tmp.write(pdf_data)
                tmp_path = tmp.name
            try:
                return read_pdf(tmp_path)
            finally:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)

        # Cap the read to WEB_FETCH_MAX_BYTES to prevent memory exhaustion.
        raw_bytes = response.read(WEB_FETCH_MAX_BYTES + 1)
        truncation_note = ""
        if len(raw_bytes) > WEB_FETCH_MAX_BYTES:
            raw_bytes = raw_bytes[:WEB_FETCH_MAX_BYTES]
            truncation_note = f"\n\n... (truncated to {WEB_FETCH_MAX_BYTES} bytes)"

        # JSON and raw text (e.g. raw.githubusercontent.com) need no HTML parse.
        is_markup = "text/html" in content_type or "xml" in content_type
        text_body = _page_text(raw_bytes, content_type, is_markup) + truncation_note
        if not is_markup:
            return _truncate(text_body, url, save)

        parser = HTMLToTextParser()
        parser.feed(text_body)
        parser.close()
        return _truncate(parser.get_text(), url, save)


def web_fetch(url: str, timeout: int = 12, save: Optional[Callable[[str], str]] = None) -> str:
    candidates = github_fetch_candidates(url)
    last_error = None
    for candidate in candidates:
        try:
            text = _fetch_one(candidate, timeout, save)
            if text and text.strip():
                return text
        except Exception as e:  # try the next candidate (e.g. 404 on main -> master)
            last_error = e
    return f"Error fetching web page: {redact_userinfo(last_error)}" if last_error else "Error fetching web page: empty response"


def read_pdf(path_or_url: str, workspace_repo: Optional[str] = None) -> str:
    if path_or_url.lower().startswith(("http://", "https://")):
        ok, reason, pinned_ip = is_safe_url_pinned(path_or_url)
        if not ok:
            return f"Refused to fetch PDF: unsafe URL ({reason})."
        try:
            req = urllib.request.Request(normalize_url_for_request(path_or_url), headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/115.0.0.0 Safari/537.36"
            })
            with _safe_urlopen(req, 12, pinned_ip=pinned_ip) as response:
                # Cap the read to WEB_FETCH_MAX_BYTES to prevent memory exhaustion.
                pdf_data = response.read(WEB_FETCH_MAX_BYTES + 1)
                if len(pdf_data) > WEB_FETCH_MAX_BYTES:
                    return f"Refused to fetch PDF: exceeds {WEB_FETCH_MAX_BYTES // 1024 // 1024} MiB size cap."
            import tempfile
            with tempfile.NamedTemporaryFile(delete=False, suffix=".pdf") as tmp:
                tmp.write(pdf_data)
                tmp_path = tmp.name
            try:
                text = read_pdf(tmp_path, workspace_repo=None)
            finally:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            return text
        except Exception as e:
            return f"Error downloading/reading remote PDF: {redact_userinfo(e)}"

    if workspace_repo:
        target_path = path_or_url
        if not os.path.isabs(target_path):
            target_path = os.path.join(workspace_repo, target_path)
        if not is_safe_path(target_path, workspace_repo):
            return f"Error: Path traversal attempt rejected: {path_or_url}"
        path_or_url = target_path

    try:
        import pypdf
    except ImportError:
        return "Error: pypdf library is not installed."

    try:
        if not os.path.exists(path_or_url):
            return f"Error: File not found: {path_or_url}"
        if os.path.isdir(path_or_url):
            return f"Error: Path is a directory: {path_or_url}"

        reader = pypdf.PdfReader(path_or_url)
        text_parts = []
        total_chars = -1  # The first page has no newline before it.
        for page in reader.pages:
            page_text = page.extract_text() or ""
            text_parts.append(page_text)
            total_chars += 1 + len(page_text)
            if total_chars > 12000:
                break

        extracted = "\n".join(text_parts)
        if total_chars > 12000:
            extracted = extracted[:12000] + "\n\n... (PDF content truncated to 12000 characters) ..."
        return replace_lone_surrogates(extracted)
    except Exception as e:
        return f"Error extracting PDF: {e}"
