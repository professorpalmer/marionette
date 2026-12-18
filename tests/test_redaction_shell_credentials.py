from __future__ import annotations

import pytest

from harness.api.redaction import redact_secret_text
from harness.command_jobs import secret_free_command_preview


@pytest.mark.parametrize("command, secret", [
    ("AWS_SECRET_ACCESS_KEY=wJalrXUtnFEMI/K7MDENG aws s3 rm --recursive s3://b", "wJalrXUtnFEMI"),
    ("PGPASSWORD='hunter two' psql -h db", "hunter two"),
    ("mysql --password hunter2 -u root", "hunter2"),
    ("curl -u admin:s3cr3t https://x/api", "s3cr3t"),
    ("git clone https://bob:pa55w0rd@github.com/o/r.git", "pa55w0rd"),
    ("export KEY=AKIAIOSFODNN7EXAMPLE", "AKIAIOSFODNN7EXAMPLE"),
    ("echo AIzaSyA-1234567890abcdefghijklmnopqrstu", "AIzaSyA-1234567890"),
    ("gh auth login --with-token < ghs_abcdefghijklmnopqrstuvwxyz0123", "ghs_abcdefghij"),
    ("git push https://oauth2:glpat-abcdefghij1234567890@gitlab.com/x", "glpat-abcdefghij"),
    ("huggingface-cli login --token hf_abcdefghijklmnopqrstuvwxyz0123456", "hf_abcdefghij"),
])
def test_shell_credential_shapes_are_redacted(command, secret):
    # Idea from OpenClaw ec65643df6e (MIT); code ours.
    preview = secret_free_command_preview(command, max_chars=400)
    assert secret not in preview
    assert "REDACTED" in preview


@pytest.mark.parametrize("text", [
    "FOO=bar make -j4",
    "MAX_TOKENS=4096 MY_TOKEN_COUNT=3 ./run.sh",
    "pytest -k token_test tests/",
    "ls --token-file x",
    "python manage.py --secret-key-file k",
    "see https://github.com/o/r@v1.2",
])
def test_plain_commands_stay_as_they_are(text):
    assert redact_secret_text(text) == text
