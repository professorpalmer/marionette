"""Second round of faults: the profile copy, the Python cells, addresses and web pages."""
from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
from pathlib import Path

import pytest

import harness.browser_real_profile as rp
import harness.ipython_child as ipython_child
import harness.url_safety as url_safety
import harness.web_tools as web_tools
from harness.ipython_kernel import PersistentPythonKernel

posix_only = pytest.mark.skipif(os.name == "nt", reason="Windows has no SIGINT to a child")


# ---- copy of the browser profile ---------------------------------------------

def _set_last_used(root: Path, name: str) -> None:
    (root / "Local State").write_text(json.dumps({
        "os_crypt": {"k": "v"},
        "profile": {
            "last_used": name,
            "last_active_profiles": [name],
            "profiles_order": ["Default", "Profile 1"],
            "info_cache": {"Default": {"name": "Other"}, "Profile 1": {"name": "Work"}},
        },
    }), encoding="utf-8")


@pytest.fixture
def chrome(tmp_path, monkeypatch):
    """A browser folder with two profiles. ``Profile 1`` was used last."""
    monkeypatch.setenv(rp.REAL_PROFILE_ENV, "1")
    monkeypatch.setattr(rp.Path, "home", classmethod(lambda cls: tmp_path / "home"))
    root = tmp_path / "real"
    for name in ("Default", "Profile 1"):
        profile = root / name
        profile.mkdir(parents=True)
        (profile / "Preferences").write_text(name, encoding="utf-8")
        conn = sqlite3.connect(str(profile / "Cookies"))
        conn.execute("CREATE TABLE cookies (value TEXT)")
        conn.commit()
        conn.close()
    _set_last_used(root, "Profile 1")
    return root


def _listed(copy_dir):
    return json.loads(Path(copy_dir, "Local State").read_text(encoding="utf-8"))["profile"]


def test_the_copy_lists_only_the_profile_that_it_holds(chrome):
    copy_dir, error = rp.snapshot_real_profile("chrome", src=chrome)
    assert error is None
    assert _listed(copy_dir) == {
        "last_used": "Default",
        "last_active_profiles": ["Default"],
        "profiles_order": ["Default"],
        "info_cache": {"Default": {"name": "Work"}},
    }


def test_a_failed_change_of_the_profile_keeps_the_earlier_name(chrome, monkeypatch):
    copy_dir, _ = rp.snapshot_real_profile("chrome", src=chrome)
    _set_last_used(chrome, "Default")
    monkeypatch.setattr(rp, "_copy_auth_db", lambda *a, **k: rp._PROFILE_LOCKED)
    assert rp.snapshot_real_profile("chrome", src=chrome) == (copy_dir, None)
    assert _listed(copy_dir)["info_cache"] == {"Default": {"name": "Work"}}


def _refuse_cookies(monkeypatch):
    real_open = open

    def refused(path, mode="r", *args, **kwargs):
        if str(path).endswith("Cookies") and mode == "rb":
            raise PermissionError("in use")
        return real_open(path, mode, *args, **kwargs)

    monkeypatch.setattr("builtins.open", refused)


def _refuse_preferences(monkeypatch):
    real_copy = rp.shutil.copy2

    def refused(src, dst, **kwargs):
        if str(src).endswith("Preferences"):
            raise PermissionError("in use")
        return real_copy(src, dst, **kwargs)

    monkeypatch.setattr(rp.shutil, "copy2", refused)


@pytest.mark.parametrize("refuse,cause", [
    (_refuse_cookies, "profile locked:"),
    (_refuse_preferences, "could not copy login data"),
])
def test_a_file_that_cannot_be_opened_keeps_the_earlier_copy(chrome, monkeypatch, refuse, cause):
    with monkeypatch.context() as patch:
        refuse(patch)
        copy_dir, error = rp.snapshot_real_profile("chrome", src=chrome)
        assert copy_dir is None and error.startswith(cause)
    copy_dir, error = rp.snapshot_real_profile("chrome", src=chrome)
    assert error is None
    refuse(monkeypatch)
    assert rp.snapshot_real_profile("chrome", src=chrome) == (copy_dir, None)


# ---- Python cells -----------------------------------------------------------

@pytest.mark.parametrize("source,lines", [
    ("# note\n\nx = 1\n\n1 / 0", [5]),
    ("# note\n\n1 / 0\nx = 1\nx", [3]),
    ("def f():\n    # note\n\n    return 1 / 0\n\nf()", [6, 4]),
    ("(1 +\n\n 1 / 0)", [3]),
])
def test_a_traceback_has_the_line_numbers_of_the_cell(monkeypatch, source, lines):
    # None in sys.modules makes the import of IPython fail.
    monkeypatch.setitem(sys.modules, "IPython", None)
    monkeypatch.setitem(sys.modules, "IPython.core.interactiveshell", None)
    reply = ipython_child._Runner().run(source)
    assert not reply["ok"]
    assert [int(n) for n in re.findall(r'"<run_ipython>", line (\d+)', reply["error"])] == lines


@pytest.fixture
def kernel(tmp_path):
    made = PersistentPythonKernel(str(tmp_path))
    yield made
    made.close()


def _is_exit(result):
    return (result.ok, result.error, result.timed_out) == (
        False, "python kernel exited during the cell; variables are gone", False)


@posix_only
def test_a_cell_that_exits_on_the_interrupt_is_an_exit(kernel):
    code = "import os, time\ntry:\n    time.sleep(30)\nexcept KeyboardInterrupt:\n    os._exit(3)"
    assert _is_exit(kernel.execute(code, timeout=1))
    assert kernel.execute("1 + 1").output == "2"


def test_a_kernel_that_ends_before_the_interrupt_is_an_exit(kernel, monkeypatch):
    kernel.execute("1")
    child = kernel._child

    def ended():
        child.proc.kill()
        child.proc.wait(timeout=10)
        return False

    monkeypatch.setattr(child, "interrupt", ended)
    assert _is_exit(kernel.execute("import time\ntime.sleep(30)", timeout=0.5))


# ---- addresses --------------------------------------------------------------

@pytest.mark.parametrize("host,sent", [
    ("faß.de", "xn--fa-hia.de"),
    ("WWW.FAß.de", "www.xn--fa-hia.de"),
    ("βόλος.com", "xn--nxasmm1c.com"),
    ("نامه\N{ZERO WIDTH NON-JOINER}ای.com","xn--mgba3gch31f060k.com"),
    # A capital sigma is never the final form, and a joiner in ASCII text is noise.
    ("ΒΌΛΟΣ.com", "xn--nxasmq6b.com"),
    ("exam\N{ZERO WIDTH JOINER}ple.com","example.com"),
    ("bücher.example", "xn--bcher-kva.example"),
])
def test_the_checked_host_and_the_fetched_host_are_the_one_of_the_address(monkeypatch, host, sent):
    asked = []

    def resolve(name, port, *_args, **_kwargs):
        asked.append(name)
        return [(2, 1, 6, "", ("93.184.216.34", port or 0))]

    monkeypatch.setattr(url_safety.socket, "getaddrinfo", resolve)
    url = "https://" + host + "/"
    assert url_safety.is_safe_url_pinned(url) == (True, "", "93.184.216.34")
    assert asked == [sent]
    assert url_safety.normalize_url_for_request(url) == "https://" + sent + "/"


def test_a_host_that_has_no_ascii_form_is_refused():
    ok, reason, _ = url_safety.is_safe_url_pinned("https://" + "ß" * 80 + ".de/")
    assert not ok and "could not be resolved" in reason


@pytest.mark.parametrize("url,shown", [
    ("http:/user:pw@host/p", "http:/user:REDACTED@host/p"),
    ("http:user:pw@host/p", "http:user:REDACTED@host/p"),
    ("HTTPS:///user:pw@host/p?token=abc", "HTTPS:///user:REDACTED@host/p?token=REDACTED"),
    ("http:\\\\user:pw@host/p", "http:\\\\user:REDACTED@host/p"),
    ("http:\n/user:pw@host/p", "http:\n/user:REDACTED@host/p"),
    ("http:/user:p[w@host/p", "http:/REDACTED@host/p"),
    ("http:/host/a@b", "http:/host/a@b"),
    ("http:", "http:"),
    ("http:/?q=1", "http:/?q=1"),
])
def test_an_address_with_the_wrong_slashes_hides_its_password(url, shown):
    assert url_safety.sanitize_url_for_display(url) == shown


@pytest.mark.parametrize("text,shown", [
    ("http://[bad/x?next=http://h/p@q&page=1", "http://[bad/x?next=http://h/p@q&page=1"),
    ("http://[bad/x?next=http://h&to=a@b", "http://[bad/x?next=http://h&to=a@b"),
    # A real user in the query, or in a later address of the text, stays hidden.
    ("http://[bad/x?next=http://me:word@h/p", "http://[bad/x?next=http://REDACTED@h/p"),
    ("http://[bad/x?a=1 http://me:wo/rd@h/p", "http://[bad/x?a=1 http://REDACTED@h/p"),
])
def test_the_query_of_an_unreadable_address_keeps_its_text(text, shown):
    assert url_safety.sanitize_url_for_display(text) == shown


# ---- web tools --------------------------------------------------------------

class _Page:
    headers = {"Content-Type": "text/html"}

    def __init__(self, body):
        self.body = body

    def read(self, _limit):
        return self.body.encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


@pytest.mark.parametrize("body,text", [
    ("<table><tr><th>Name</th><th>Age</th></tr><tr><td>Bob</td><td>42</td></tr></table>",
     "Name Age\nBob 42"),
    ("<table><tr><td>Bob<td>42</table>", "Bob 42"),
    ("<dl><dt>Name</dt><dd>Bob</dd></dl>", "Name\nBob"),
    ("<p>one <b>w</b>ord</p>", "one word"),
])
def test_the_cells_of_a_table_are_separate_words(monkeypatch, body, text):
    monkeypatch.setattr(web_tools, "is_safe_url_pinned", lambda url: (True, "", "93.184.216.34"))
    monkeypatch.setattr(web_tools, "_safe_urlopen", lambda *a, **k: _Page(body))
    assert web_tools.web_fetch("https://site.example.com/") == text


@pytest.mark.parametrize("start", ["https://GitHub.com", "HTTPS://GITHUB.COM"])
def test_the_case_of_the_github_host_does_not_matter(start):
    raw = "https://raw.githubusercontent.com/Own/Repo/"
    url = start + "/Own/Repo"
    assert web_tools.github_fetch_candidates(url) == [
        raw + "main/README.md", raw + "master/README.md", url]
    assert web_tools.github_fetch_candidates(url + "/blob/main/A.py") == [
        raw + "main/A.py", url + "/blob/main/A.py"]
