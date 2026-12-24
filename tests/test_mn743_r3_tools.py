"""Third round of faults: the profile copy, the Python cells, addresses and web pages."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

import harness.browser_real_profile as rp
import harness.ipython_child as ipython_child
import harness.url_safety as url_safety
import harness.web_tools as web_tools
from harness.text_clean import finite_json


# ---- copy of the browser profile ---------------------------------------------

@pytest.fixture
def chrome(tmp_path, monkeypatch):
    monkeypatch.setenv(rp.REAL_PROFILE_ENV, "1")
    monkeypatch.setattr(rp.Path, "home", classmethod(lambda cls: tmp_path / "home"))
    root = tmp_path / "real"
    (root / "Profile 1").mkdir(parents=True)
    (root / "Profile 1" / "Preferences").write_text("{}", encoding="utf-8")
    (root / "Local State").write_text(
        json.dumps({"profile": {"last_used": "Profile 1"}}), encoding="utf-8")
    yield root
    for path in tmp_path.rglob("*"):  # Windows deletes no read-only file.
        if path.is_file():
            os.chmod(path, 0o600)


@pytest.mark.parametrize("name", ["Local State", "Profile 1/Preferences"])
def test_a_read_only_file_of_the_browser_is_copied(chrome, name):
    os.chmod(chrome / name, 0o400)
    for _ in range(2):  # The second copy goes over the first one.
        copy_dir, error = rp.snapshot_real_profile("chrome", src=chrome)
        assert error is None
    state = json.loads(Path(copy_dir, "Local State").read_text(encoding="utf-8"))
    assert state["profile"]["last_used"] == "Default"


def test_a_read_only_copy_of_an_earlier_version_is_replaced(tmp_path):
    source, copy = tmp_path / "source", tmp_path / "copy"
    source.write_text("{}", encoding="utf-8")
    copy.write_text("old", encoding="utf-8")
    os.chmod(copy, 0o400)
    rp._copy_local_state(source, copy, "Default")
    assert json.loads(copy.read_text(encoding="utf-8"))["profile"]["last_used"] == "Default"


# ---- Python cells -----------------------------------------------------------

@pytest.mark.parametrize("last", ["yield x", "await x"])
def test_a_cell_with_an_error_in_its_last_expression_does_not_run(monkeypatch, last):
    # None in sys.modules makes the import of IPython fail.
    monkeypatch.setitem(sys.modules, "IPython", None)
    monkeypatch.setitem(sys.modules, "IPython.core.interactiveshell", None)
    runner = ipython_child._Runner()
    reply = runner.run("x = 1\nprint(x)\n" + last)
    assert not reply["ok"] and "SyntaxError" in reply["error"]
    assert reply["output"] == "" and "x" not in runner.ns
    assert runner.run("x = 1\nx + 1")["output"] == "2"


# ---- JSON -------------------------------------------------------------------

@pytest.mark.parametrize("layout", [{"indent": 2}, {}, {"separators": (",", ":")}])
def test_the_json_text_keeps_its_layout(layout):
    def value(number, low):
        return {"a": number, "b": [1, low], 'NaN "\\': 'say "NaN", -Infinity\\', "c": "é"}

    text = json.dumps(value(float("nan"), float("-inf")), **layout)
    assert finite_json(text) == json.dumps(value(None, None), **layout)


# ---- addresses --------------------------------------------------------------

@pytest.mark.parametrize("query,shown", [
    ("next=http://u:p@c/x", "next=http://REDACTED@c/x"),
    ("next=http%3A%2F%2Fu%3Ap%40c%2Fx", "next=http%3A%2F%2FREDACTED%40c%2Fx"),
    ("next=http%3a//u%3ap%252Fw%40c/x", "next=http%3a//REDACTED%40c/x"),
    ("next=http://u:p%2Fw@c/x", "next=http://REDACTED@c/x"),
    ("next=http%3A%2F%2Fh%2Fa%40b", "next=http%3A%2F%2Fh%2Fa%40b"),
    ("next=http://h/a@b&to=a@b", "next=http://h/a@b&to=a@b"),
])
@pytest.mark.parametrize("start", ["http://h/?", "http://[::1/?"])
def test_the_password_of_a_nested_address_is_hidden(start, query, shown):
    assert url_safety.sanitize_url_for_display(start + query) == start + shown


@pytest.mark.parametrize("query", ["a=%E4&b=1", "q=a%20b+c", "flag&a=1", "q=é&&r=%zz", "a=x?y=1"])
def test_the_shown_query_keeps_its_bytes(query):
    url = "http://h/?" + query
    assert url_safety.sanitize_url_for_display(url) == url
    assert url_safety.sanitize_url_for_display(url + "&token=abc#top") == (
        url + "&token=REDACTED#top")


@pytest.mark.parametrize("start", ["http://h/?", "http://[::1/?"])
def test_an_encoded_name_of_a_secret_param_is_found(start):
    shown = url_safety.sanitize_url_for_display(start + "a=1&tok%65n=abc")
    assert shown == start + "a=1&tok%65n=REDACTED"


@pytest.mark.parametrize("host,sent", [
    ("a‍‍b.com", "ab.com"),
    ("a‌‍‌b.com", "ab.com"),
    # Between other letters each joiner stays.
    ("نامه‌ای.com", "xn--mgba3gch31f060k.com"),
    ("ü‍‍ü.com", "xn--" + "ü‍‍ü".encode("punycode").decode("ascii") + ".com"),
])
def test_joiners_in_ascii_text_are_noise(host, sent):
    assert url_safety.normalize_url_for_request("http://" + host + "/") == "http://" + sent + "/"


# ---- web tools --------------------------------------------------------------

@pytest.mark.parametrize("tail", ["blob/main/src/", "raw/main/src/", "blob/main/src/?x=1", "blob/main/src/#a"])
def test_a_github_folder_has_no_raw_file(tail):
    url = "https://github.com/o/r/" + tail
    assert web_tools.github_fetch_candidates(url) == [url]


def test_a_slash_in_the_query_of_a_github_file_is_no_folder():
    url = "https://github.com/o/r/blob/main/a.py?x=/"
    assert web_tools.github_fetch_candidates(url) == [
        "https://raw.githubusercontent.com/o/r/main/a.py?x=/", url]


def _text(page):
    parser = web_tools.HTMLToTextParser()
    parser.feed(page)
    parser.close()
    return parser.get_text()


@pytest.mark.parametrize("page,text", [
    ("<html><head><title>T</title><body><p>Hello</p></body></html>", "Hello"),
    ("<head><meta charset=utf-8><title>T</title><p>Hello", "Hello"),
    ("<head><title>T</title><script>x</script></head><body>Hello", "Hello"),
    ("<head><template><p>no</p></template><title>T</title></head><p>Hello", "Hello"),
])
def test_a_page_with_no_end_of_its_head_has_its_text(page, text):
    assert _text(page) == text


@pytest.mark.parametrize("hidden", ["</p>", "<p>x</p>", "<br>", "<table><tr><td>x</td></tr></table>"])
def test_a_hidden_tag_does_not_split_a_line(hidden):
    assert _text("a<noscript>" + hidden + "</noscript>b") == "ab"
    assert _text("<p>a</p><noscript>" + hidden + "</noscript><p>b</p>") == "a\nb"
