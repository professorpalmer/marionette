"""Second round of faults: the profile copy, the Python cells, addresses and web pages."""
from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

import pytest

import harness.browser_real_profile as rp
import harness.url_safety as url_safety
import harness.web_tools as web_tools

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



# ---- addresses --------------------------------------------------------------


@pytest.mark.parametrize("url,shown", [
    ("http:/user:pw@host/p", "http:/user:REDACTED@host/p"),
    ("http:user:pw@host/p", "http:user:REDACTED@host/p"),
    ("HTTPS:///user:pw@host/p?token=abc", "HTTPS:///user:REDACTED@host/p?token=REDACTED"),
    ("http:\\\\user:pw@host/p", "http:\\\\user:REDACTED@host/p"),
    ("http:\n/user:pw@host/p", "http:/user:REDACTED@host/p"),
    ("http:/user:p[w@host/p", "http:/REDACTED@host/p"),
    ("http:/host/a@b", "http:/host/a@b"),
    ("http:", "http:"),
    ("http:/?q=1", "http:/?q=1"),
])
def test_an_address_with_the_wrong_slashes_hides_its_password(url, shown):
    assert url_safety.sanitize_url_for_display(url) == shown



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


def test_a_host_that_has_no_ascii_form_is_refused():
    ok, reason, _ = url_safety.is_safe_url_pinned("https://" + "ß" * 80 + ".de/")
    assert not ok and "could not be resolved" in reason
