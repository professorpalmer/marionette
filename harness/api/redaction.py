"""Redact obvious secrets from peeled HTTP list/status JSON responses."""

from __future__ import annotations

import re
from hashlib import sha256
from typing import Any, Callable, TypedDict

from harness.egress_redact import SLACK_TOKEN
from harness.secret_vault import mask_secret_values
from pmharness.drivers.base import scrub_account_ids

_REDACTED = "REDACTED"
_MAX_LABEL = 40
_MAX_SUMMARY = 240
_SECRET_KEYS = {"env", "headers", "authorization", "cookie", "set-cookie", "access_token", "refresh_token", "client_secret", "api_key", "password", "secret", "token"}
# The value can start with an auth scheme ("Authorization: Bearer <token>"): the scheme and the token go.
# The value of a secret key is redacted whole. A quoted value that ends
# cleanly (JSON "password": "x", token='x') keeps its quotes. Any other
# value is one shell-like word: quoted parts (escaped quotes included, an
# unclosed one runs to the line end) and plain characters, up to the first
# space outside quotes. Neither the separator nor a scheme word crosses a
# line end, and a value that the URL pass already redacted is left alone.
# A backslash escapes the next character; a lone one at the line end is kept.
_KV_ESC = r"\\(?:[^\r\n]|(?=[\r\n])|$)"
_KV_DQ = r'"(?:' + _KV_ESC + r'|[^"\\\r\n])*(?:"|(?=[\r\n])|$)'
_KV_SQ = r"'(?:" + _KV_ESC + r"|[^'\\\r\n])*(?:'|(?=[\r\n])|$)"
_KV_CLOSED = re.compile(r'"(?:\\[^\r\n]|[^"\\\r\n])*"|\'(?:\\[^\r\n]|[^\'\\\r\n])*\'')
_KV_PART = r"(?:" + _KV_DQ + "|" + _KV_SQ + "|" + _KV_ESC + r"|[^\s\"'\\])"
# The value grammar of every secret pattern below: one shell-like word.
_KV_WORD = _KV_PART + "+"
_SECRET_KV_RE = re.compile(
    # A name that ends in a secret word (aws_secret_access_key, "secret_key").
    # "dbpassword" needs no separator. JSON inside a JSON string escapes its quotes.
    # The length limits keep a long "a-a-a-..." line from quadratic time.
    r"(?i)(\b(?:[\w.-]{0,200}?(?=password|passwd)|(?:[\w.-]{0,200}?[_.-])?)(?:api[_-]?key|access[_-]?key|secret[_-]?key|private[_-]?key"
    r"|secret|password|passwd|token|bearer|authorization|cookie(?=\\*[\"']))(?:\\*[\"'])?[ \t]*[=:][ \t]*)"
    r"(?!(?:(?:bearer|basic|token)[ \t]+)?REDACTED(?:[&#<>]|\s|$|[\"'](?:[\s,)}\];|&]|$)))"
    r"((?:(?:bearer|basic|token)[ \t]+)?"
    # A string in escaped quotes ends at the same escaped quote.
    r"(?:(?P<escaped>\\+[\"'])(?:(?!(?<!\\)(?P=escaped))[^\r\n])*(?P=escaped)(?=[\s,;}\])\"']|$)|(?:" + _KV_DQ + "|" + _KV_SQ + r")(?=[\s,;}\])]|$)|" + _KV_PART + r"+))"
)


def _redact_kv(match: "re.Match[str]", value: str) -> str:
    escaped = re.fullmatch(r"(\\+[\"'])[^\r\n]*\1", value)
    if escaped:
        return match.group(1) + escaped.group(1) + _REDACTED + escaped.group(1)
    closed = _KV_CLOSED.fullmatch(value)
    return match.group(1) + (value[0] + _REDACTED + value[0] if closed else _REDACTED)


def _open_quote(text: str, quote: str = "", prose: bool = False) -> str:
    """The quote that is open after ``text``, or "". ``quote`` is open before it.

    In prose, a quote after a letter does not open one ("don't").
    """
    for found in re.finditer(r"\\[^\r\n]|['\"\r\n]", text):
        char = found.group()
        if quote == "'" and len(char) == 2:
            char = char[1]  # A backslash in single quotes is a plain character.
        if char in "\r\n":
            quote = ""
        elif char == quote:
            quote = ""
        elif char in ("'", '"') and not quote and not (prose and re.match(r"\w", text[found.start() - 1:found.start()])):
            quote = char
    return quote


def _sub_words(pattern: "re.Pattern[str]", text: str, mask: Callable[["re.Match[str]", str], str]) -> str:
    """Mask each value, which is one shell word and the last group of ``pattern``.

    A word pattern does not know that `sh -c 'TOKEN=x'` opened a quote before
    the value. The quote that closes it, and the text after it, are no part of
    the value.
    """
    out = []
    pos = 0
    quote = ""
    while True:
        match = pattern.search(text, pos)
        if match is None:
            return "".join(out) + text[pos:]
        value = match.group(match.lastindex or 0)
        start = match.end() - len(value)
        quote = _open_quote(text[pos:start], quote, prose=True)
        if quote:
            # In an open quote, the other quote is a plain character.
            for part in re.finditer(quote if quote == "'" else r'\\[^\r\n]|"', value):
                if part.group() == quote and re.match(r"[\s;|&),}\]:]|$", text[start + part.end():][:1]):
                    value = value[:part.start()]
                    break
        # "TOKEN=x; ls": the ";" ends the command.
        if value.endswith(";") and [part.group() for part in re.finditer(_KV_PART, value)][-1] == ";":
            value = value.rstrip(";")
        end = start + len(value)
        quote = _open_quote(value, quote)
        out += [text[pos:match.start()], mask(match, value)]
        if end <= pos:
            return "".join(out) + text[end:]
        pos = end


# A quote before a space, a comma or a bracket ends the URL.
_URL_CREDENTIAL_RE = re.compile(r"(?i)([?&](?:api[_-]?key|access_token|refresh_token|client_secret|password|secret|token|key)=(?:[^&#\s\"'<>]|[\"'](?![\s,)}\]]|$))*)")
# Keys and tokens that no source code looks like (the kinds of egress_redact).
_KEY_TOKEN = (
    r"(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|glpat-[A-Za-z0-9_-]{20,}|hf_[A-Za-z0-9]{30,}"
    r"|npm_[A-Za-z0-9]{20,}|sk_live_[A-Za-z0-9]{10,}|eyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]{10,}|" + SLACK_TOKEN + ")"
)
_TOKENISH_RE = re.compile(r"(?i)\b(sk-[A-Za-z0-9_-]{8,}|" + _KEY_TOKEN + r"|Bearer\s+\S+|Basic\s+\S+)(?!\w)")
# Case-sensitive vendor key shapes: AWS access key id, Google API key.
_VENDOR_KEY_RE = re.compile(
    r"(?<![A-Za-z0-9])((?:AKIA|ASIA)[0-9A-Z]{16}(?![0-9A-Za-z])|AIza[0-9A-Za-z_-]{35}(?![0-9A-Za-z_-]))"
)
# Shell credential shapes (idea from OpenClaw ec65643df6e, MIT): an env name
# that ends in a secret word (AWS_SECRET_ACCESS_KEY=..., not MAX_TOKENS=...), a password flag with
# its value after a space, curl -u user:pass, and URL user:password@.
# The rest of a word in quotes, when the quote ends the word. The quote itself stays.
_IN_SQ = r"[^'\r\n]*(?='(?:[\s;|&),}\]:]|$))"
_IN_DQ = r'(?:\\[^\r\n]|[^"\\\r\n])*(?="(?:[\s;|&),}\]:]|$))'
_ENV_NAME = r"[A-Z0-9_]*(?:SECRET|SECRET_KEY|ACCESS_KEY|PASSWORD|PASSWD|TOKEN|API_?KEY|PRIVATE_KEY)="
_SECRET_ENV_ASSIGN_RE = re.compile(
    "(?<=')(" + _ENV_NAME + ")(" + _IN_SQ + ')|(?<=")(' + _ENV_NAME + ")(" + _IN_DQ
    + r")|\b(" + _ENV_NAME + r")((?:(?i:bearer|basic|token)[ \t]+)?" + _KV_WORD + ")"
)
_SECRET_FLAG_RE = re.compile(
    r"(?i)((?<![\w-])--?(?:[\w-]*-)?(?:password|passwd|passphrase|token|api[_-]?key|access[_-]?key|secret[_-]?key|secret)"
    r"(?:=|[ \t]+(?!-)))((?:(?:bearer|basic|token)[ \t]+)?" + _KV_WORD + ")"
)
# A header in shell quotes ends at that quote. Any other one ends with its line.
_COOKIE_RE = re.compile(
    r"(?i)((?<=')(?:set-)?cookie:)[^'\r\n]*|((?<=\")(?:set-)?cookie:)(?:\\[^\r\n]|[^\"\\\r\n])*"
    r"|((?<![\w'\"-])(?:set-)?cookie:)[^\r\n]*"
)
_HEADER_NAME = r"[\w-]*(?:authorization|api[_-]?key|token|secret|password):[ \t]*"
_CURL_USER_RE = re.compile(
    # curl also takes -ubob:x and -sSu bob:x. Other programs have their own -u.
    r"(\bcurl\b(?:(?!\bcurl\b)(?:[^\r\n]|\\\r?\n))*?[ \t]-[A-Za-z0-9]{0,8}u[ \t]*"
    # docker run -u 1000:1000 has two numbers and no password.
    r"|(?<![\w-])(?:-u[ \t]+|--user[ \t=]+)(?!\d+:\d+(?:\s|$)))"
    # The word has a colon, in quotes or not.
    r"(?=(?:'[^':\r\n]*'|\"[^\":\r\n]*\"|\\[^\r\n]|[^\s:'\"\\])*(?::|'[^':\r\n]*:|\"[^\":\r\n]*:))("
    + _KV_WORD + ")"
)
# curl -H "Authorization: Bearer x" URL: the URL is not a part of the value.
_QUOTED_HEADER_RE = re.compile(
    r"(?i)(?<=')(" + _HEADER_NAME + ")" + _IN_SQ + r'|(?<=")(' + _HEADER_NAME + ")" + _IN_DQ
    # The value of these schemes has more than one word.
    + r"|(authorization:[ \t]*)(?:digest|negotiate|ntlm|oauth|hawk|aws4-hmac-sha256)[ \t][^\r\n]*"
)
# The last "@" of the authority ends the password ("p@ss" is one password).
_URL_USERINFO_RE = re.compile(r"(?i)(\b[a-z][a-z0-9+.-]{0,40}://[^/\s:@]*:)([^/\s?#]+)(@)")
_AUTH_FAILURE_RE = re.compile(r"(?i)\b(authentication\s+(?:failed|failure)|unauthori[sz]ed|forbidden|credential(?:s)?\s+rejected)\b")
_HTTP_AUTH_STATUS_RE = re.compile(
    r"(?ix)(?:\bHTTP\s+|\bstatus\s*[:=]\s*)(?P<status>401|403)\b"
    r"|\b(?P<response_status>401|403)\s+(?:unauthori[sz]ed|forbidden)\b"
)


class AuthFailureAttribution(TypedDict, total=False):
    category: str
    consumer_kind: str
    consumer_id: str
    http_status: int
    remediation: str
    summary: str


def _redact_curl_user(match: "re.Match[str]", word: str) -> str:
    """Mask all of the shell word after its first colon, joined parts included."""
    user, _, _ = word.partition(":")
    return match.group(1) + user + ":" + _REDACTED + _open_quote(user)


def _redact_env(match: "re.Match[str]", value: str) -> str:
    return (match.group(1) or match.group(3) or match.group(5)) + _REDACTED


def _redact_flag(match: "re.Match[str]", value: str) -> str:
    return match.group(1) + _REDACTED


def _redact_string(text: str) -> str:
    if not text:
        return text
    out = _URL_CREDENTIAL_RE.sub(lambda m: m.group(1).split("=", 1)[0] + "=" + _REDACTED, text)
    out = _URL_USERINFO_RE.sub(rf"\1{_REDACTED}\3", out)
    out = _sub_words(_SECRET_ENV_ASSIGN_RE, out, _redact_env)
    out = _QUOTED_HEADER_RE.sub(lambda m: (m.group(1) or m.group(2) or m.group(3)) + _REDACTED, out)
    out = _sub_words(_SECRET_KV_RE, out, _redact_kv)
    out = _sub_words(_SECRET_FLAG_RE, out, _redact_flag)
    out = _COOKIE_RE.sub(lambda m: (m.group(1) or m.group(2) or m.group(3)) + " " + _REDACTED, out)
    out = _sub_words(_CURL_USER_RE, out, _redact_curl_user)
    out = redact_key_shapes(out)
    return scrub_account_ids(_TOKENISH_RE.sub(_REDACTED, out))


def redact_secret_text(text: str) -> str:
    """Redact obvious secrets from a single string (receipts, error lines)."""
    return _redact_string(text or "")


# "sk-" also starts CSS class names, so such a key must be long and have a digit.
_KEY_SHAPE_RE = re.compile(
    # A key can follow or precede an underscore (backup_ghp_...).
    r"(?<![A-Za-z0-9])(?:sk-(?=[\w-]*\d)[\w-]{20,}|" + _KEY_TOKEN + r")(?![A-Za-z0-9])"
    r"|(-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----)[\s\S]+?(?=-----END|\Z)"
)


def redact_key_shapes(text: str) -> str:
    """Mask only submitted secrets and strings that have the shape of a provider key.

    For command output that the pilot reads. `redact_secret_text` also masks
    the value of each ``password = get_password()``, which damages source code.
    """
    out = _KEY_SHAPE_RE.sub(lambda m: f"{m[1]}\n{_REDACTED}\n" if m[1] else _REDACTED, mask_secret_values(text or ""))
    return _VENDOR_KEY_RE.sub(_REDACTED, out)


def redact_stored_output(text: str) -> str:
    """For command output that goes to a file and that the pilot reads again.

    Also masks credentials of a shell or an env file (``PASSWORD=x``,
    ``user:x@host``). A ``name = value`` line of source code stays.
    """
    out = _URL_USERINFO_RE.sub(rf"\1{_REDACTED}\3", redact_key_shapes(text))
    out = _sub_words(_SECRET_ENV_ASSIGN_RE, out, _redact_env)
    out = _sub_words(_SECRET_FLAG_RE, out, _redact_flag)
    return _sub_words(_CURL_USER_RE, out, _redact_curl_user)


def redact_api_secrets(value: Any) -> Any:
    """Deep-copy redaction with case-insensitive handling of sensitive keys."""
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            key_name = key.casefold().replace("-", "_") if isinstance(key, str) else ""
            if key_name == "headers":
                out[key] = redact_api_secrets(item)
            elif key_name in {k.replace("-", "_") for k in _SECRET_KEYS}:
                out[key] = _REDACTED
            elif isinstance(item, str):
                out[key] = _redact_string(item)
            else:
                out[key] = redact_api_secrets(item)
        return out
    if isinstance(value, list):
        return [redact_api_secrets(item) for item in value]
    if isinstance(value, str):
        return _redact_string(value)
    return value


def _safe_label(value: Any) -> str:
    text = str(value or "")
    if re.search(r"(?i)https?://|[/\\?&#=]", text):
        return "label-" + sha256(text.encode("utf-8", "replace")).hexdigest()[:12]
    text = re.sub(r"[\x00-\x20\x7f]+", "-", text)
    text = re.sub(r"[^A-Za-z0-9_.:-]", "-", text).strip("-._:")
    return text[:_MAX_LABEL]


def build_auth_failure_attribution(consumer_kind: Any, consumer_id: Any, http_status: Any = None, error_text: Any = "") -> dict | None:
    """Build a bounded, privacy-safe attribution only for clear auth failures."""
    status = http_status if http_status in (401, 403) else None
    text = str(error_text or "")
    status_match = _HTTP_AUTH_STATUS_RE.search(text) if status is None else None
    if status_match:
        status = int(status_match.group("status") or status_match.group("response_status"))
    match = _AUTH_FAILURE_RE.search(text)
    if status is None and match:
        status = 403 if re.search(r"(?i)forbidden", match.group(0)) else 401
    if not match and status is None:
        return None
    forbidden = status == 403 or bool(re.search(r"(?i)forbidden", text))
    authentication = status == 401 or bool(re.search(r"(?i)authentication|credential(?:s)?\s+rejected", text))
    category = "forbidden" if forbidden else "authentication"
    summary = _redact_string(text).replace("\r", " ").replace("\n", " ")
    summary = re.sub(r"https?://[^\s]+", "[URL]", summary)[:_MAX_SUMMARY]
    result: AuthFailureAttribution = {"category": category, "consumer_kind": _safe_label(consumer_kind), "consumer_id": _safe_label(consumer_id), "remediation": "check_permissions" if forbidden else "reauthenticate", "summary": summary}
    if status is not None:
        result["http_status"] = status
    return dict(result)
