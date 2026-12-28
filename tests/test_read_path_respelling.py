"""A read path that names nothing tries the spellings macOS uses.

macOS writes U+202F before AM/PM in screenshot names and U+2019 for a typed
apostrophe. A model retypes the name with plain characters, and the read
failed with "does not exist".
"""
from __future__ import annotations

from types import SimpleNamespace

from harness.tool_dispatch import ToolDispatchMixin


def _session(repo, roots):
    session = SimpleNamespace(config=SimpleNamespace(repo=str(repo)), state_dir=None,
                              _read_allowed_roots=lambda: [str(r) for r in roots])
    return lambda path: ToolDispatchMixin._read_target(session, path)


def test_narrow_space_before_pm_is_found(tmp_path):
    shot = tmp_path / "Screen Shot 2026-12-15 at 9.15.03 PM.png"
    shot.write_bytes(b"png")
    read_target = _session(tmp_path, [tmp_path])
    target, refused = read_target("Screen Shot 2026-12-15 at 9.15.03 PM.png")
    assert refused is None
    assert target == str(shot)



def test_a_workspace_file_under_a_privacy_rule_is_refused(tmp_path):
    import json

    from harness.privacy_paths import privacy_config_path

    state = tmp_path / "state"
    state.mkdir()
    ws = tmp_path / "ws"
    (ws / "secrets").mkdir(parents=True)
    (ws / "secrets" / "key.png").write_bytes(b"png")
    with open(privacy_config_path(str(state)), "w", encoding="utf-8") as fh:
        json.dump({"forbidden_patterns": ["secrets/**"]}, fh)
    session = SimpleNamespace(config=SimpleNamespace(repo=str(ws), state_dir=str(state)),
                              state_dir=str(state), _read_allowed_roots=lambda: [str(ws)])
    _target, refused = ToolDispatchMixin._read_target(session, "secrets/key.png")
    assert refused is not None and refused[1] == "forbidden"
    assert ToolDispatchMixin._read_target(session, "other.txt")[1] is None
