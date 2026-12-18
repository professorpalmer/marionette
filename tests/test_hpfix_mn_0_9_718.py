"""Release audit fixes for v0.9.718 (hpf audit of v0.9.717..08aa0d4b)."""
from __future__ import annotations

import email.message
import io
import unittest

from harness.api.redaction import redact_secret_text
from harness.mcp_http_client import HttpMcpClient, McpError
from pmharness.drivers.error_classifier import _body_reset_seconds, media_or_size_limit, parse_retry_after


class QuotedSecretTests(unittest.TestCase):
    def test_a_quoted_secret_value_is_redacted_inside_its_quotes(self):
        self.assertEqual(redact_secret_text('password="hunter2"'), 'password="REDACTED"')
        self.assertEqual(redact_secret_text("token='abc'"), "token='REDACTED'")
        self.assertEqual(redact_secret_text('{"password": "x y", "user": "a"}'),
                         '{"password": "REDACTED", "user": "a"}')

    def test_an_escaped_quote_does_not_end_the_secret(self):
        self.assertEqual(redact_secret_text('{"password": "ab\\"cdSECRET", "u": "a"}'),
                         '{"password": "REDACTED", "u": "a"}')

    def test_a_url_password_with_an_at_sign_is_redacted_whole(self):
        self.assertEqual(redact_secret_text("http://user:p@ss1234@host/x?e=a@b"),
                         "http://user:REDACTED@host/x?e=a@b")

    def test_a_redaction_stays_on_its_own_line(self):
        self.assertEqual(redact_secret_text("password=\nuser=bob"), "password=\nuser=bob")
        self.assertEqual(redact_secret_text("password: token\nHost: x"), "password: REDACTED\nHost: x")

    def test_query_parameters_after_a_redacted_token_stay(self):
        self.assertEqual(redact_secret_text("GET /x?token=abc&page=2 failed"), "GET /x?token=REDACTED&page=2 failed")
        self.assertEqual(redact_secret_text("https://x/?token=abc#frag"), "https://x/?token=REDACTED#frag")

    def test_a_quoted_token_after_a_scheme_is_redacted(self):
        self.assertNotIn("abc", redact_secret_text('Authorization: Bearer "abc def"'))

    def test_plain_values_and_counts_keep_their_old_result(self):
        self.assertEqual(redact_secret_text("api_key=abc123 next"), "api_key=REDACTED next")
        self.assertEqual(redact_secret_text("max_tokens=5"), "max_tokens=5")


class RedactionPropertyTests(unittest.TestCase):
    """Generated values: the secret text never survives, the neighbours do."""

    PIECES = ["SECRETab", "SECRET", "SECRET\\\\", 'SE"CRET', "SE'CRET", 'SE\\"CRET', "SE\\'CRET", "SE@CRET", "SE&CRET", "SE,CRET"]
    WRAPS = ["{}", '"{}"', "'{}'", '"{} more"', "'{} more'", '"{}', "'{}", '"{}"x', "x'{}'", 'a"{}"b']
    KEYS = ["password=", "password: ", 'token="', '"password": ', "api_key=", "Authorization: Bearer ",
            "aws_secret_access_key = ", '"secret_key": ', "db.password=", "GH_TOKEN=",
            "PASSWORD=", "MY_API_KEY=", "--password ", "--token ", "-u user:"]

    def test_no_secret_text_survives_and_the_next_line_stays(self):
        import itertools

        for key, wrap, piece in itertools.product(self.KEYS, self.WRAPS, self.PIECES):
            value = wrap.format(piece)
            line = key + value
            with self.subTest(line=line):
                out = redact_secret_text(line + "\nuser=bob tail")
                head, _, rest = out.partition("\n")
                self.assertNotIn("SECRET", head.replace("REDACTED", ""))
                self.assertNotIn("CRET", head.replace("REDACTED", ""))
                self.assertEqual(rest, "user=bob tail")

    def test_a_closed_quote_with_spaces_is_one_secret(self):
        import itertools

        keys = [k for k in self.KEYS if not k.endswith('"')]  # token=" opens its own quote
        for key, q in itertools.product(keys, "\"'"):
            for piece in ["SE CRET", "SE\\" + q + "C RET", "SE\\\\ C RET"]:
                line = key + q + piece + q + " next"
                with self.subTest(line=line):
                    out = redact_secret_text(line)
                    rest = out.replace("REDACTED", "")
                    self.assertFalse([t for t in ("SE", "C", "RET") if t in rest.replace(key, "")], out)
                    self.assertTrue(out.endswith(" next"), out)

    def test_a_crlf_line_end_stays(self):
        self.assertEqual(redact_secret_text('password="abc\r\nnext'), "password=REDACTED\r\nnext")

    def test_counts_and_ordinary_names_stay(self):
        for text in ["max_tokens=5", "prompt_tokens: 10", "token_count=3", "secretary=bob", "token budget: 3"]:
            with self.subTest(text=text):
                self.assertEqual(redact_secret_text(text), text)

    def test_only_a_cleanly_closed_quoted_value_keeps_its_quotes(self):
        self.assertEqual(redact_secret_text('password="ab""cd"'), "password=REDACTED")
        self.assertEqual(redact_secret_text('password="abc\\"'), "password=REDACTED")
        self.assertNotIn("REDACTED REDACTED", redact_secret_text("Authorization: Bearer REDACTED"))

    def test_a_json_neighbour_key_stays(self):
        out = redact_secret_text('{"password": "SECRET", "user": "bob"}')
        self.assertEqual(out, '{"password": "REDACTED", "user": "bob"}')


def _client_with_body(body: bytes, content_type: str) -> HttpMcpClient:
    class Resp:
        def __init__(self):
            self.headers = email.message.Message()
            self.headers["Content-Type"] = content_type
            self._b = io.BytesIO(body)

        def read(self, n=-1):
            return self._b.read(n)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    class Opener:
        def open(self, req, timeout=None):
            return Resp()

    c = HttpMcpClient.__new__(HttpMcpClient)
    c.name, c.url, c.headers = "x", "http://127.0.0.1/rpc", {}
    c._session_id, c._initialized, c._opener = None, True, Opener()
    return c


class NestedBodyTests(unittest.TestCase):
    def test_a_deeply_nested_json_body_is_a_non_json_response(self):
        c = _client_with_body(b"[" * 200000, "application/json")
        with self.assertRaisesRegex(McpError, "non-JSON response"):
            c._post({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, 5.0)


class SseBomTests(unittest.TestCase):
    def test_a_leading_byte_order_mark_does_not_drop_the_first_event(self):
        from harness.mcp_http_client import _sse_json_objects

        self.assertEqual(_sse_json_objects('\ufeffdata: {"id": 1}\n\n'), [{"id": 1}])


class ClassifierTests(unittest.TestCase):
    def test_a_function_response_is_part_of_the_request(self):
        self.assertTrue(media_or_size_limit("function response payload too large"))
        self.assertFalse(media_or_size_limit("response body too large"))

    def test_a_unitless_retry_after_before_the_next_header_is_seconds(self):
        self.assertEqual(parse_retry_after("HTTP 429\nretry-after: 7\ncontent-type: json"), 7.0)
        self.assertIsNone(parse_retry_after("retry-after: 3 requests"))

    def test_a_reset_in_exponent_form_keeps_its_exponent(self):
        self.assertEqual(_body_reset_seconds('{"resets_in_seconds": 1e3}', now=0.0), 1000.0)


if __name__ == "__main__":
    unittest.main()
