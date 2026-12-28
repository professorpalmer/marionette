"""Release audit fixes for v0.9.718 (hpf audit of v0.9.717..08aa0d4b)."""
from __future__ import annotations

import unittest

from harness.api.redaction import redact_secret_text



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



if __name__ == "__main__":
    unittest.main()
