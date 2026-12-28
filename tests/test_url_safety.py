
import pytest

from harness.url_safety import (
    is_safe_browser_url,
    is_safe_url,
    is_safe_url_pinned,
    sanitize_url_for_display,
)
from harness.url_safety import (
    _strip_zone_id,
    is_safe_browser_url,
    is_safe_url,
    is_safe_url_pinned,
    normalize_url_for_request,
    redact_sensitive_query_params,
    sanitize_url_for_display,
)


def _patch_resolve(monkeypatch, ip):
    """Force socket.getaddrinfo to resolve any host to the given IP."""
    def fake_getaddrinfo(host, port, *args, **kwargs):
        fam = 10 if ":" in ip else 2  # AF_INET6 / AF_INET
        return [(fam, 1, 6, "", (ip, port or 0))]

    monkeypatch.setattr("harness.url_safety.socket.getaddrinfo", fake_getaddrinfo)



def test_sanitize_url_for_display_redacts_query_params():
    out = sanitize_url_for_display("https://x.example/?token=secret&q=ok")
    assert "secret" not in out
    assert "token=REDACTED" in out
    assert "q=ok" in out


def test_sanitize_url_for_display_redacts_userinfo():
    out = sanitize_url_for_display("https://alice:supersecret@example.com/doc.pdf")
    assert "supersecret" not in out
    assert "alice:REDACTED@" in out
    assert "example.com/doc.pdf" in out



# -- is_safe_url_pinned tests (TOCTOU DNS-rebinding fix) ---------------------

def test_pinned_public_url(monkeypatch):
    _patch_resolve(monkeypatch, "93.184.216.34")
    ok, reason, pinned = is_safe_url_pinned("https://example.com/page")
    assert ok, reason
    assert pinned == "93.184.216.34"



@pytest.mark.parametrize("resolved_ip,url", [
    pytest.param(None, "http://10.0.0.5/", id="ip_literal_private"),
    pytest.param(None, "http://169.254.169.254/latest/meta-data/", id="metadata_ip"),
    pytest.param(None, "file:///etc/passwd", id="non_http_scheme"),
    pytest.param("169.254.169.254", "http://metadata.google.internal/computeMetadata/v1/",
                 id="metadata_hostname"),
    pytest.param("127.0.0.1", "http://127.0.0.1:8080/", id="loopback_ip"),
    pytest.param("127.0.0.1", "http://localhost/admin", id="localhost"),
])
def test_is_safe_url_pinned_blocked_table(monkeypatch, resolved_ip, url):
    if resolved_ip is not None:
        _patch_resolve(monkeypatch, resolved_ip)
    ok, reason, pinned = is_safe_url_pinned(url)
    assert not ok
    assert pinned is None


def test_pinned_dns_rebind_to_private_blocked(monkeypatch):
    _patch_resolve(monkeypatch, "10.1.2.3")
    ok, reason, pinned = is_safe_url_pinned("https://evil.example.com/")
    assert not ok
    assert pinned is None
    assert "resolved" in reason




# -- RFC 6598 CGNAT (100.64.0.0/10) ------------------------------------------


# -- IPv6-mapped IPv4 SSRF bypass (::ffff:x.x.x.x) ----------------------------
# Explicit unwrap in _ip_is_blocked_range / _ip_is_metadata; do not rely on
# newer ipaddress treating mapped addresses as private/loopback.


def test_ipv6_mapped_loopback_blocked():
    """::ffff:127.0.0.1 must be blocked on all supported Python floors."""
    ok, reason = is_safe_url("http://[::ffff:127.0.0.1]/")
    assert not ok
    ok2, _, pinned = is_safe_url_pinned("http://[::ffff:127.0.0.1]/")
    assert not ok2
    assert pinned is None



def test_browser_url_allows_loopback_without_private_hatch(monkeypatch):
    monkeypatch.delenv("HARNESS_ALLOW_PRIVATE_URLS", raising=False)
    monkeypatch.delenv("HARNESS_BROWSER_ALLOW_LOOPBACK", raising=False)
    _patch_resolve(monkeypatch, "127.0.0.1")
    ok, reason = is_safe_browser_url("http://127.0.0.1:8080/")
    assert ok, reason
    ok2, reason2 = is_safe_browser_url("http://localhost/admin")
    assert ok2, reason2
    ok3, _ = is_safe_url("http://127.0.0.1:8080/")
    assert not ok3


def test_browser_url_still_blocks_metadata_and_rfc1918(monkeypatch):
    monkeypatch.delenv("HARNESS_ALLOW_PRIVATE_URLS", raising=False)
    _patch_resolve(monkeypatch, "169.254.169.254")
    ok, reason = is_safe_browser_url("http://169.254.169.254/latest/meta-data/")
    assert not ok
    assert "metadata" in reason.lower()
    _patch_resolve(monkeypatch, "10.0.0.5")
    ok2, _ = is_safe_browser_url("http://10.0.0.5/")
    assert not ok2



def test_a_backslash_in_the_host_part_is_refused_before_any_lookup():
    # Python reads the host as example.com, a browser reads 169.254.169.254.
    url = "http://169.254.169.254\\@example.com/"
    assert is_safe_url(url) == (False, "URL has a backslash in its host part")
    assert is_safe_browser_url(url) == (False, "URL has a backslash in its host part")
    assert is_safe_url("http://1.1.1.1/a\\b") == (True, "")


def _clear_dns_cache():
    import harness.url_safety as us
    with us._DNS_CACHE_LOCK:
        us._DNS_CACHE.clear()


def test_dns_cache_re_resolves_after_expiry(monkeypatch):
    calls = []
    clock = [0.0]

    def fake_getaddrinfo(host, port, *args, **kwargs):
        calls.append(host)
        fam = 2
        return [(fam, 1, 6, "", ("93.184.216.34", port or 0))]

    monkeypatch.setattr("harness.url_safety.socket.getaddrinfo", fake_getaddrinfo)
    monkeypatch.setattr("harness.url_safety.time.monotonic", lambda: clock[0])
    _clear_dns_cache()
    url = "https://dns-cache-expire.example.com/page"
    ok1, _ = is_safe_url(url)
    assert ok1
    assert len(calls) == 1
    clock[0] = 30.0
    ok2, _ = is_safe_url(url)
    assert ok2
    assert len(calls) == 1
    clock[0] = 61.0
    ok3, _ = is_safe_url(url)
    assert ok3
    assert len(calls) == 2


def test_a_control_character_is_refused():
    assert is_safe_url("http://1.1.1.1/\tx") == (False, "URL has a control character")
    assert is_safe_url("http://1.1.1.1/\x7f") == (False, "URL has a control character")


def test_a_bad_port_or_bracket_is_a_refusal_not_an_error():
    ok, reason = is_safe_url("http://1.1.1.1:99999/")
    assert not ok and reason.startswith("URL is not valid")
    assert is_safe_url("http://[::1/")[0] is False


@pytest.mark.parametrize("host", ["::ffff:0:a9fe:a9fe", "64:ff9b:1::a9fe:a9fe", "64:ff9b:1:a9fe:a9:fe00::"])
def test_translated_and_local_nat64_metadata_forms_are_refused(host):
    ok, reason, _ = is_safe_url_pinned(f"http://[{host}]/", allow_private=True)
    assert not ok and "metadata" in reason


def test_strip_zone_id():
    assert _strip_zone_id("fe80::1%eth0") == "fe80::1"
    assert _strip_zone_id("1.1.1.1") == "1.1.1.1"
    assert _strip_zone_id("") == ""


def test_unresolvable_host_empty_dns(monkeypatch):
    def fake_getaddrinfo(host, port, *args, **kwargs):
        return []
    monkeypatch.setattr("harness.url_safety.socket.getaddrinfo", fake_getaddrinfo)
    ok, reason = is_safe_url("http://doesnotexist.example.com/")
    assert not ok
    assert "no addresses" in reason
    ok2, reason2, pinned = is_safe_url_pinned("http://doesnotexist.example.com/")
    assert not ok2
    assert pinned is None
    assert "no addresses" in reason2
