"""SSRF and URL-safety hardening for the pm-harness rig.

Stdlib-only. Blocks requests to private, loopback, link-local, and reserved
IP ranges, and always blocks cloud metadata endpoints. Adapted in spirit from
Hermes url_safety / website_policy / threat_patterns, but rewritten to depend
only on the standard library.
"""
from __future__ import annotations

import ipaddress
import os
import re
import socket
import threading
import time
import urllib.parse
from encodings.idna import dots, nameprep
from typing import Optional, Tuple

_DNS_CACHE: dict[str, tuple[float, list]] = {}
_DNS_CACHE_LOCK = threading.Lock()
_DNS_CACHE_TTL = 60.0
_DNS_CACHE_MAX = 256


def _cached_getaddrinfo(host: str, port, *, use_cache: bool) -> list:
    """Resolve host via getaddrinfo, optionally serving a short-lived cache hit."""
    if use_cache:
        now = time.monotonic()
        with _DNS_CACHE_LOCK:
            entry = _DNS_CACHE.get(host)
            if entry is not None and entry[0] > now:
                return entry[1]
    infos = socket.getaddrinfo(host, port or None, proto=socket.IPPROTO_TCP)
    if use_cache and infos:
        with _DNS_CACHE_LOCK:
            if len(_DNS_CACHE) >= _DNS_CACHE_MAX:
                _DNS_CACHE.pop(next(iter(_DNS_CACHE)))
            _DNS_CACHE[host] = (time.monotonic() + _DNS_CACHE_TTL, infos)
    return infos

# Cloud metadata endpoints. These are ALWAYS blocked, regardless of any
# escape hatch, because they are the classic SSRF credential-theft target.
METADATA_HOSTS = {
    "metadata.google.internal",
    "metadata",
}
METADATA_IPS = {
    "169.254.169.254",
    "fd00:ec2::254",
    "100.100.100.200",  # Alibaba Cloud, inside the CGNAT range
}

# RFC 6598 Carrier-Grade NAT. Python's ipaddress does not classify this as
# private/reserved/loopback (is_private=False for 100.64.0.1), so SSRF
# checks that rely only on those flags miss it.
_CGNAT_NETWORK = ipaddress.ip_network("100.64.0.0/10")

# Query parameter names that may carry secrets and should be redacted when a
# URL is logged or echoed back.
_SENSITIVE_PARAM_RE = re.compile(
    r"(?:token|secret|password|passwd|pwd|api[_-]?key|apikey|access[_-]?key|"
    r"auth|authorization|session|sig|signature|credential)",
    re.IGNORECASE,
)

_REDACTED = "REDACTED"


def _is_truthy_value(value) -> bool:
    """Local inline of a Hermes-style truthiness check (no dependency)."""
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    return str(value).strip().lower() in {"1", "true", "yes", "on", "y", "t"}


def allow_private_urls() -> bool:
    """True when the private-range escape hatch is enabled via env."""
    return _is_truthy_value(os.environ.get("HARNESS_ALLOW_PRIVATE_URLS"))


def browser_allow_loopback() -> bool:
    """True when interactive browser tools may open loopback hosts.

    Product default is on. web_fetch / is_safe_url stay blocked for
    127.0.0.1 and localhost so SSRF does not ride the same hatch.
    Opt out with HARNESS_BROWSER_ALLOW_LOOPBACK=0.
    """
    raw = os.environ.get("HARNESS_BROWSER_ALLOW_LOOPBACK")
    if raw is None or str(raw).strip() == "":
        return True
    return _is_truthy_value(raw)


def _host_is_loopback(host: str) -> bool:
    host_lc = (host or "").lower().rstrip(".")
    if host_lc in {"localhost", "ip6-localhost", "ip6-loopback"}:
        return True
    try:
        ip = _unwrap_ipv4_mapped(ipaddress.ip_address(host_lc))
    except ValueError:
        return False
    return bool(ip.is_loopback)


def is_safe_browser_url(url: str) -> Tuple[bool, str]:
    """URL gate for Chrome CDP navigation.

    Allows loopback when browser_allow_loopback() is on. Metadata endpoints
    stay blocked. RFC1918 / CGNAT stay blocked unless HARNESS_ALLOW_PRIVATE_URLS
    is set. Public http(s) uses the same rules as is_safe_url.
    """
    if allow_private_urls():
        return is_safe_url(url)
    if not browser_allow_loopback():
        return is_safe_url(url)
    ok, reason, pinned = _is_safe_url_impl(
        url, use_dns_cache=True, allow_private=True
    )
    if not ok:
        return False, reason
    parsed = urllib.parse.urlsplit((url or "").strip())
    host = (parsed.hostname or "").lower().rstrip(".")
    if _host_is_loopback(host) or (pinned and _host_is_loopback(pinned)):
        return True, ""
    return is_safe_url(url)


def _unwrap_ipv4_mapped(ip: ipaddress._BaseAddress) -> ipaddress._BaseAddress:
    """Return the embedded IPv4 address for ::ffff:x.x.x.x, else *ip*.

    Python's ipaddress flags for IPv6-mapped addresses have varied across
    versions; always unwrap before range / metadata checks so SSRF gates do
    not depend on interpreter behavior.
    """
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    return ip


_NAT64_WELL_KNOWN = ipaddress.ip_network("64:ff9b::/96")
_IPV4_COMPATIBLE = ipaddress.ip_network("::/96")
# SIIT IPv4-translated addresses (RFC 2765) carry the IPv4 address in the
# last 32 bits.
_IPV4_TRANSLATED = ipaddress.ip_network("::ffff:0:0:0/96")
# Local-use NAT64 (RFC 8215). The operator picks a prefix of /48 or longer,
# so read each RFC 6052 position for such a prefix.
_NAT64_LOCAL_USE = ipaddress.ip_network("64:ff9b:1::/48")


def _rfc6052_ipv4s(ip: ipaddress.IPv6Address) -> list:
    b = ip.packed
    # Bits 64-71 (byte 8) are the reserved u octet and never carry the address.
    spans = (b[6:8] + b[9:11], b[7:8] + b[9:12], b[9:13], b[12:16])
    return [ipaddress.IPv4Address(s) for s in spans]


def _embedded_ipv4s(ip: ipaddress._BaseAddress) -> list:
    """*ip* and each IPv4 address that an IPv6 form carries.

    A NAT64 gateway, a 6to4 relay or a Teredo relay delivers the packet to
    the inner IPv4 address, so a metadata check must read it there too.
    A zone id is dropped, because the request later goes to the bare address.
    """
    if isinstance(ip, ipaddress.IPv6Address) and ip.scope_id is not None:
        ip = ipaddress.IPv6Address(str(ip).split("%")[0])
    found = [ip]
    if not isinstance(ip, ipaddress.IPv6Address):
        return found
    if ip.ipv4_mapped is not None:
        found.append(ip.ipv4_mapped)
    if ip.sixtofour is not None:
        found.append(ip.sixtofour)
    if ip.teredo is not None:
        found.extend(ip.teredo)
    if ip in _NAT64_WELL_KNOWN or ip in _IPV4_COMPATIBLE or ip in _IPV4_TRANSLATED:
        found.append(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
    if ip in _NAT64_LOCAL_USE:
        found.extend(_rfc6052_ipv4s(ip))
    return found


def _ip_is_metadata(ip: ipaddress._BaseAddress) -> bool:
    return any(str(check) in METADATA_IPS for check in _embedded_ipv4s(ip))


def _ip_is_cgnat(ip: ipaddress._BaseAddress) -> bool:
    """True when *ip* is in RFC 6598 CGNAT space (100.64.0.0/10)."""
    check = _unwrap_ipv4_mapped(ip)
    try:
        return check in _CGNAT_NETWORK
    except TypeError:
        return False


def _ip_is_blocked_range(ip: ipaddress._BaseAddress) -> bool:
    # Unwrap ::ffff:x.x.x.x once so is_private/is_loopback/etc. see the
    # embedded IPv4 address (mirrors _ip_is_cgnat). Without this, older
    # Python floors can miss mapped loopback/private literals.
    ip = _unwrap_ipv4_mapped(ip)
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
        or getattr(ip, "is_site_local", False)  # fec0::/10; IPv4 has no such flag
        or _ip_is_cgnat(ip)
    )


def _check_ip(ip_str: str, allow_private: bool) -> Tuple[bool, str]:
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return True, ""
    if _ip_is_metadata(ip):
        return False, f"blocked cloud metadata IP address {ip_str}"
    if allow_private:
        return True, ""
    if _ip_is_blocked_range(ip):
        return False, f"blocked private or reserved IP address {ip_str}"
    return True, ""


def is_safe_url(url: str) -> Tuple[bool, str]:
    """Return (ok, reason).

    Blocks:
      - non-http(s) schemes
      - cloud metadata endpoints (always, even with the escape hatch)
      - private / loopback / link-local / reserved IP ranges (unless the
        HARNESS_ALLOW_PRIVATE_URLS escape hatch is set)
    Resolves the hostname via socket.getaddrinfo and checks the resolved IPs
    too, so DNS-rebinding to a private address is caught.

    Note: this function re-resolves DNS on every call and does NOT return the
    resolved IP. To close the TOCTOU DNS-rebinding window between the safety
    check and the actual HTTP request, use is_safe_url_pinned() instead.
    """
    ok, reason, _ = _is_safe_url_impl(url, use_dns_cache=True)
    return ok, reason


def is_safe_url_pinned(
    url: str, *, allow_private: Optional[bool] = None
) -> Tuple[bool, str, Optional[str]]:
    """Return (ok, reason, pinned_ip).

    Like is_safe_url() but also returns the first validated resolved IP address
    so the caller can connect to that IP directly, closing the TOCTOU
    DNS-rebinding gap between the safety check and the actual HTTP request.

    When *ok* is True and the hostname resolved, *pinned_ip* is the first
    validated address from DNS resolution.  The caller MUST connect to
    *pinned_ip* when making the HTTP request while keeping the original hostname
    in the Host header and (for HTTPS) TLS SNI / certificate verification.
    When the hostname is already a literal IP, *pinned_ip* is that literal.
    When the hostname does not resolve, *ok* is False and *pinned_ip* is None.

    *allow_private* overrides the HARNESS_ALLOW_PRIVATE_URLS env hatch, for
    callers with their own escape hatch (the MCP client). Metadata endpoints
    stay blocked regardless.
    """
    return _is_safe_url_impl(url, use_dns_cache=False, allow_private=allow_private)


# The idna codec of Python has the rules of 2003. It changes a sharp s, a final
# sigma and a joiner, and that gives another host. In ASCII a joiner is noise.
_IDNA_KEPT = re.compile(
    "([ßς]|(?<=[^\\x00-\\x7f\N{ZERO WIDTH NON-JOINER}\N{ZERO WIDTH JOINER}])"
    "[\N{ZERO WIDTH NON-JOINER}\N{ZERO WIDTH JOINER}]+)")


def _ascii_host(parsed: urllib.parse.SplitResult) -> str:
    """The host as a browser asks for it. UnicodeError: it has no such form."""
    # hostname is in lower case, which can make a final sigma of a capital one.
    host = parsed._replace(netloc=parsed.netloc.replace("Σ", "σ")).hostname
    labels = dots.split(host or "")
    for i, label in enumerate(labels):
        parts = _IDNA_KEPT.split(label)
        if len(parts) > 1:
            parts[::2] = [nameprep(part) for part in parts[::2]]
            labels[i] = "xn--" + "".join(parts).encode("punycode").decode("ascii")
    return ".".join(labels).encode("idna").decode("ascii")


def _is_safe_url_impl(
    url: str, *, use_dns_cache: bool, allow_private: Optional[bool] = None
) -> Tuple[bool, str, Optional[str]]:
    """Shared implementation for is_safe_url and is_safe_url_pinned."""
    if not url or not isinstance(url, str):
        return False, "empty or non-string URL", None
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in url.strip()):
        return False, "URL has a control character", None

    try:
        parsed = urllib.parse.urlsplit(url.strip())
        parsed.port
    except ValueError as exc:
        # One text of urllib repeats the host part, with its password.
        detail = "its host part cannot be read" if "@" in str(exc) else exc
        return False, f"URL is not valid: {detail}", None
    # Python ends the authority only at / ? #. A browser also ends it at a
    # backslash, so http://169.254.169.254\@example.com/ names two hosts.
    # Idea from hermes-agent url_safety (MIT).
    if "\\" in parsed.netloc:
        return False, "URL has a backslash in its host part", None
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        return False, f"blocked non-http(s) URL scheme {scheme!r}", None

    host = parsed.hostname
    if not host:
        return False, "URL has no host", None
    host_lc = host.lower().rstrip(".")

    # Metadata hostnames are always blocked.
    if host_lc in METADATA_HOSTS:
        return False, f"blocked cloud metadata host {host_lc!r}", None

    if allow_private is None:
        allow_private = allow_private_urls()

    # If the host is a literal IP, check it directly (covers 127.0.0.1, 10.x,
    # 192.168.x, 169.254.169.254, etc.).
    ok, reason = _check_ip(host_lc, allow_private)
    if not ok:
        return False, reason, None

    try:
        ipaddress.ip_address(host_lc)
        # Valid IP literal — pin it directly.
        return True, "", host_lc
    except ValueError:
        pass

    # "localhost" and friends resolve to loopback; the getaddrinfo pass below
    # catches them, but block the obvious name early for a clearer message.
    if host_lc in {"localhost", "ip6-localhost", "ip6-loopback"} and not allow_private:
        return False, f"blocked loopback host {host_lc!r}", None

    # Resolve the hostname and check every resolved address.
    try:
        infos = _cached_getaddrinfo(_ascii_host(parsed), parsed.port, use_cache=use_dns_cache)
    except (socket.gaierror, socket.error, UnicodeError) as exc:
        return False, f"hostname {host_lc!r} could not be resolved: {exc}", None

    if not infos:
        return False, f"hostname {host_lc!r} could not be resolved (no addresses)", None

    for info in infos:
        sockaddr = info[4]
        resolved_ip = sockaddr[0]
        ok, reason = _check_ip(resolved_ip, allow_private)
        if not ok:
            return False, f"{reason} (resolved from host {host_lc!r})", None

    # First validated IP is the pin target.
    first_ip = infos[0][4][0]
    return True, "", first_ip


def normalize_url_for_request(url: str) -> str:
    """Normalize an IRI to a URI-safe form for an HTTP request.

    Encodes non-ASCII host labels via IDNA and percent-encodes non-ASCII path,
    query, and fragment characters. The user and the password go away: urllib
    puts them in the Host header and reads the password as a port. An IPv6 host
    keeps its brackets. Best-effort: returns the input unchanged if it cannot
    be parsed.
    """
    if not url or not isinstance(url, str):
        return url
    try:
        parsed = urllib.parse.urlsplit(url.strip())
        port_number = parsed.port
    except ValueError:
        return url

    host = parsed.hostname
    netloc = parsed.netloc
    if host:
        try:
            encoded_host = _ascii_host(parsed)
        except (UnicodeError, ValueError):
            encoded_host = host
        if ":" in encoded_host:
            encoded_host = f"[{encoded_host}]"
        port = f":{port_number}" if port_number is not None else ""
        netloc = f"{encoded_host}{port}"

    path = urllib.parse.quote(parsed.path, safe="/%:@!$&'()*+,;=~-._")
    query = urllib.parse.quote(parsed.query, safe="=&%:@!$'()*+,;/?~-._")
    fragment = urllib.parse.quote(parsed.fragment, safe="=&%:@!$'()*+,;/?~-._")

    return urllib.parse.urlunsplit((parsed.scheme, netloc, path, query, fragment))


def redact_sensitive_query_params(url: str) -> str:
    """Return the URL with the values of sensitive params redacted, in the query and after the "#" (OAuth)."""
    if not url or not isinstance(url, str):
        return url
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError:
        return url
    if not parsed.query and not parsed.fragment:
        return url

    new_query = _redact_query("?" + parsed.query)[1:]
    new_fragment = _redact_query("?" + parsed.fragment)[1:]
    return urllib.parse.urlunsplit(
        (parsed.scheme, parsed.netloc, parsed.path, new_query, new_fragment)
    )


def _strip_zone_id(ip: str) -> str:
    """Strip an IPv6 zone-id suffix (e.g. ``fe80::1%eth0`` -> ``fe80::1``)."""
    if not ip:
        return ip
    return ip.split("%")[0]


def redact_userinfo(text: object) -> str:
    """*text* with the user and password of each address in it hidden. For an
    error text, or an address that urllib cannot parse."""
    return re.sub(r"(:/+)\S*@", r"\1" + _REDACTED + "@", str(text))


def _redact_query(text: str) -> str:
    """*text* with each secret param, and the user of each nested address, hidden.
    The rest keeps its bytes: to decode and encode it can give another address."""
    text = re.sub(r"(:/+)[^\s/?#&]*@", r"\1" + _REDACTED + "@", text)
    # The same for a nested address that is percent-encoded, once or more. In one that is encoded
    # once, a "%252F" is a "/" of the password.
    for mark in ("%", "%25", "%2525"):
        text = re.sub(
            rf"((?::|{mark}3a)(?:/|{mark}2f)+)(?:(?!{mark}(?:2f|3f|23|26))[^\s/?#&])*(@|{mark}40)",
            r"\1" + _REDACTED + r"\2", text, flags=re.IGNORECASE)

    shown: list[str] = []
    done = 0
    while True:
        name = _QUERY_NAME_RE.search(text, done)
        if name is None:
            return "".join(shown) + text[done:]
        shown.append(text[done:name.end()])
        done = name.end()
        if _SENSITIVE_PARAM_RE.search(urllib.parse.unquote(urllib.parse.unquote(name.group("name")))):
            # In a value, an encoded "&" is a character. In an encoded address, it ends the value.
            # One that is encoded once more than the "=" is a character again.
            ends = rf"%(?:25){{0,{name.group('eq').count('25')}}}(?:26|23)"
            value = r"[^&#]*" if name.group("eq") == "=" else rf"(?:(?!{ends})[^&#])*"
            done = re.compile(value, re.IGNORECASE).match(text, done).end()
            shown.append(_REDACTED)


# A name in a query, also in a nested address: "?next=http://b/?token=x", "?next=http%3A%2F%2Fb%2F%3Ftoken%3Dx".
_QUERY_NAME_RE = re.compile(
    r"(?:[?&#]|%(?:25)*(?:3f|26|23))(?P<name>(?:(?!%(?:25)*(?:3f|26|23|3d))[^=&#?])*)(?P<eq>=|%(?:25)*3d)", re.IGNORECASE)


def _redact_unparsed(url: str) -> str:
    # Before the query, a password can have a "/": the address is damaged. In the
    # query, only the plain user of a nested address is hidden.
    url = re.sub(r"(?<!\S)([^\s?#]*?:/+)[^\s?#]*@", r"\1" + _REDACTED + "@", url)
    return _redact_query(url)


def sanitize_url_for_display(url: str) -> str:
    """Return a URL safe to echo in transcripts and action results.

    Redacts URL userinfo passwords, a user name with no password (it can be a
    token) and sensitive query parameter values.
    Does not alter the URL used for fetching — display only.
    """
    if not url or not isinstance(url, str):
        return url
    # A browser drops a tab or a line end inside an address, and reads "http:/me:word@host" as "http://me:word@host".
    url = re.sub(r"[\t\r\n]", "", url.strip())
    start = re.match(r"https?:[\\/]*", url, re.IGNORECASE)
    if start and start.group().lower() not in ("http://", "https://"):
        shown = sanitize_url_for_display("http://" + url[start.end():])
        return start.group() + shown[len("http://"):]
    try:
        parsed = urllib.parse.urlsplit(url)
        # No number after the ":" is no port: "http://me:pass/word@host" has a password with a "/".
        parsed.port
    except ValueError:
        return _redact_unparsed(url)

    netloc = parsed.netloc
    if "@" in netloc:
        userinfo, hostport = netloc.rsplit("@", 1)
        user, _, password = userinfo.partition(":")
        userinfo = f"{user}:{_REDACTED}" if password else _REDACTED
        netloc = f"{userinfo}@{hostport}"

    without_secrets = urllib.parse.urlunsplit(
        (parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment)
    )
    return redact_sensitive_query_params(without_secrets)
