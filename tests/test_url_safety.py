
import pytest

from harness.url_safety import (
    is_safe_browser_url,
    is_safe_url,
    is_safe_url_pinned,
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
