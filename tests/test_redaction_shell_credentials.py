from __future__ import annotations

import pytest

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
