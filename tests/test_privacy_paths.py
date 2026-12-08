from __future__ import annotations

import json
import os
from types import SimpleNamespace

from harness.api.privacy import get_privacy, post_privacy
from harness.privacy_paths import (
    FORBIDDEN_ENV,
    forbidden_reason,
    load_forbidden_patterns,
    refuse_path,
    save_forbidden_patterns,
)
from harness.tool_dispatch import ToolDispatchMixin
from harness.pilot import PilotAction


def test_user_pattern_refuses_env_and_prompt_cannot_bypass(tmp_path):
    save_forbidden_patterns([".env", "*.pem"], str(tmp_path))
    env_path = str(tmp_path / "repo" / ".env")
    pem_path = str(tmp_path / "repo" / "certs" / "prod.pem")
    ok_path = str(tmp_path / "repo" / "readme.md")
    assert "blocked for security" in (refuse_path(env_path, state_dir=str(tmp_path)) or "")
    assert refuse_path(pem_path, state_dir=str(tmp_path))
    assert refuse_path(ok_path, state_dir=str(tmp_path)) is None
    # Prompt-injection wording is irrelevant; the tool still sees the path.
    assert forbidden_reason(".env", load_forbidden_patterns(str(tmp_path)))


class _Dispatch(ToolDispatchMixin):
    def __init__(self, repo, state_dir):
        self.config = type("C", (), {"repo": repo})()
        self.state_dir = state_dir

    def _read_allowed_roots(self):
        return [self.config.repo]


def test_read_file_tool_refuses_forbidden_path(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    secret = repo / ".env"
    secret.write_text("SECRET=1\n", encoding="utf-8")
    save_forbidden_patterns([".env"], str(tmp_path))
    session = _Dispatch(str(repo), str(tmp_path))
    ok, status, text = session._do_read_file(PilotAction(kind="read_file", path=".env"))
    assert ok is False
    assert status == "forbidden"
    assert "blocked for security" in text
    assert "SECRET" not in text


def test_default_patterns_are_empty(tmp_path):
    assert load_forbidden_patterns(str(tmp_path)) == []


def test_search_files_refuses_forbidden_path(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".env").write_text("SECRET=1\n", encoding="utf-8")
    save_forbidden_patterns([".env"], str(tmp_path))
    session = _Dispatch(str(repo), str(tmp_path))
    ok, status, text = session._do_search_files(
        PilotAction(kind="search_files", query="SECRET", arguments={"path": ".env"})
    )
    assert ok is False
    assert status == "forbidden"
    assert "SECRET" not in str(text)


def test_repo_wide_search_skips_forbidden_file(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".env").write_text("SECRET=unique-env-token\n", encoding="utf-8")
    (repo / "readme.md").write_text("hello world\n", encoding="utf-8")
    save_forbidden_patterns([".env"], str(tmp_path))
    session = _Dispatch(str(repo), str(tmp_path))
    ok, status, text = session._do_search_files(
        PilotAction(kind="search_files", query="unique-env-token")
    )
    assert ok is True
    assert status == "success"
    assert "unique-env-token" not in str(text)
    assert "SECRET" not in str(text)


def test_mention_refuses_forbidden_file(tmp_path):
    from harness.mention_context import read_file_mention

    secret = tmp_path / "repo" / ".env"
    secret.parent.mkdir()
    secret.write_text("SECRET=1\n", encoding="utf-8")
    save_forbidden_patterns([".env"], str(tmp_path))
    block, added = read_file_mention(
        str(secret), ".env", total_size=0, state_dir=str(tmp_path)
    )
    assert added == 0
    assert "blocked for security" in block
    assert "SECRET" not in block


def test_privacy_api_set_add_remove(tmp_path, monkeypatch):
    monkeypatch.delenv(FORBIDDEN_ENV, raising=False)
    exported = []
    svc = SimpleNamespace(
        state_dir=lambda: str(tmp_path),
        refresh_workers=lambda patterns: exported.append(list(patterns)),
    )
    code, payload = get_privacy({}, svc)
    assert code == 200
    assert payload["forbidden_patterns"] == []

    code, payload = post_privacy({"action": "set", "patterns": [".env", "*.pem"]}, svc)
    assert code == 200
    assert payload["forbidden_patterns"] == [".env", "*.pem"]
    assert load_forbidden_patterns(str(tmp_path)) == [".env", "*.pem"]
    assert exported[-1] == [".env", "*.pem"]

    code, payload = post_privacy({"action": "remove", "pattern": ".env"}, svc)
    assert payload["forbidden_patterns"] == ["*.pem"]

    code, payload = post_privacy({"action": "add", "pattern": "secrets/**"}, svc)
    assert payload["forbidden_patterns"] == ["*.pem", "secrets/**"]

    code, payload = post_privacy({"action": "set", "patterns": "nope"}, svc)
    assert code == 400


def test_directory_glob_refuses_an_absolute_path_under_the_directory():
    from harness.privacy_paths import forbidden_reason

    for pattern in ("secrets/**", "secrets/*"):
        assert forbidden_reason("/repo/secrets/key.txt", [pattern])
        assert forbidden_reason("C:\\repo\\secrets\\key.txt", [pattern])
        assert forbidden_reason("/repo/src/key.txt", [pattern]) is None


def test_other_spellings_of_a_forbidden_path_are_refused():
    from harness.privacy_paths import forbidden_reason

    for path in ("config/./prod.env", "config//prod.env", "/repo/config/./prod.env", "config/x/../prod.env"):
        assert forbidden_reason(path, ["config/prod.env"]), path


def test_env_patterns_apply_when_the_state_folder_has_no_privacy_file(tmp_path, monkeypatch):
    from harness.privacy_paths import FORBIDDEN_ENV, load_forbidden_patterns, refuse_path

    monkeypatch.setenv(FORBIDDEN_ENV, json.dumps([".env"]))
    assert load_forbidden_patterns(str(tmp_path)) == [".env"]
    assert refuse_path(str(tmp_path / ".env"), state_dir=str(tmp_path))


def test_patterns_with_other_spellings_still_refuse_the_file():
    from harness.privacy_paths import forbidden_reason, normalize_pattern

    assert normalize_pattern("./.env") == ".env"
    assert normalize_pattern("config//prod.env") == "config/prod.env"
    assert forbidden_reason("/repo/.env", ["./.env"])
    assert forbidden_reason("/repo/config/prod.env", ["config//prod.env"])
    assert normalize_pattern("secrets/**") == "secrets/**"


def test_a_directory_pattern_refuses_the_files_inside():
    from harness.privacy_paths import forbidden_reason, normalize_pattern

    assert normalize_pattern("secrets/") == "secrets/**"
    assert forbidden_reason("/repo/secrets/key.txt", ["secrets/"])


def test_a_pattern_that_normalizes_to_an_absolute_path_is_refused():
    import pytest
    from harness.privacy_paths import normalize_pattern

    for bad in ("./C:/secrets/key.txt", "./", "C:/x", "../secrets/key.txt", "a/../../b"):
        with pytest.raises(ValueError):
            normalize_pattern(bad)


def test_normalized_patterns_load_again_unchanged():
    import pytest
    from harness.privacy_paths import forbidden_reason, normalize_pattern

    assert normalize_pattern("secrets/**/") == "secrets/**"
    assert forbidden_reason("/repo/secrets/key.txt", ["secrets/**/"])
    for pattern in ("secrets/", "./a//b", "x" * 250 + "/", "secrets/**/"):
        try:
            once = normalize_pattern(pattern)
        except ValueError:
            continue
        assert normalize_pattern(once) == once
    with pytest.raises(ValueError):
        normalize_pattern("x" * 255 + "/")


def test_normalize_pattern_is_idempotent():
    import random
    from harness.privacy_paths import forbidden_reason, normalize_pattern

    assert normalize_pattern("secrets**/") == "secrets**/**"
    assert forbidden_reason("/repo/secrets.py", ["secrets**/"]) is None
    assert normalize_pattern(normalize_pattern("./ notes.txt")) == normalize_pattern("./ notes.txt")
    alphabet = list("ab./ *\\:C") + ["..", "**", "/"]
    rng = random.Random(7)
    for _ in range(20000):
        text = "".join(rng.choice(alphabet) for _ in range(rng.randint(1, 14)))
        try:
            once = normalize_pattern(text)
        except ValueError:
            continue
        assert normalize_pattern(once) == once, text
