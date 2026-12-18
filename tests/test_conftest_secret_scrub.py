from __future__ import annotations

import os

from conftest import scrub_secret_env


def test_secret_named_vars_are_removed_and_others_kept():
    env = {
        "PYPI_API_TOKEN": "p", "WIKI_OWNER_TOKEN": "w", "GH_TOKEN": "g",
        "OPENROUTER_API_KEY": "o", "OPENAI_API_KEY_2": "o2", "AWS_SECRET_ACCESS_KEY": "a",
        "CLAUDE_CODE_MESSAGING_TOKEN": "m", "WIKI_SEAL_PASSPHRASE": "s",
        "PATH": "/bin", "HOME": "/h", "SSH_AUTH_SOCK": "/s", "TOKENIZERS_PARALLELISM": "false",
        "HARNESS_MAX_TOKENS": "9",
    }
    removed = scrub_secret_env(env)
    assert sorted(env) == ["HARNESS_MAX_TOKENS", "HOME", "PATH", "SSH_AUTH_SOCK", "TOKENIZERS_PARALLELISM"]
    assert "PYPI_API_TOKEN" in removed and "WIKI_SEAL_PASSPHRASE" in removed


def test_the_suite_process_holds_no_host_secret():
    assert [name for name in os.environ if name in ("PYPI_API_TOKEN", "WIKI_OWNER_TOKEN")] == []
