"""A read path that names nothing tries the spellings macOS uses.

macOS writes U+202F before AM/PM in screenshot names and U+2019 for a typed
apostrophe. A model retypes the name with plain characters, and the read
failed with "does not exist".
"""
from __future__ import annotations

from types import SimpleNamespace

from harness.paths import existing_respelling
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


def test_curly_apostrophe_and_typed_no_break_space(tmp_path):
    notes = tmp_path / "Owner’s notes.txt"
    notes.write_text("x")
    assert existing_respelling("Owner's notes.txt", str(tmp_path)) == str(notes)
    plain = tmp_path / "plain name.txt"
    plain.write_text("x")
    assert existing_respelling("plain name.txt", str(tmp_path)) == str(plain)


def test_existing_path_and_no_match_keep_the_typed_target(tmp_path):
    (tmp_path / "a PM.txt").write_text("x")
    read_target = _session(tmp_path, [tmp_path])
    assert read_target("a PM.txt") == (str(tmp_path / "a PM.txt"), None)
    target, refused = read_target(str(tmp_path / "missing.txt"))
    assert target == str(tmp_path / "missing.txt")
    assert existing_respelling("missing.txt", str(tmp_path)) is None


def test_a_respelling_gets_the_same_refusal_as_its_real_name(tmp_path, monkeypatch):
    home = tmp_path / "home"
    ssh = home / ".ssh"
    ssh.mkdir(parents=True)
    (ssh / "id’key").write_text("secret")
    monkeypatch.setenv("HOME", str(home))
    read_target = _session(tmp_path / "ws", [tmp_path / "ws"])
    _target, refused = read_target(str(ssh / "id'key"))
    assert refused is not None and refused[1] == "forbidden"


def test_apostrophe_and_narrow_space_together(tmp_path):
    shot = tmp_path / "Owner\u2019s shot 2026-12-15 at 9.15.03\u202fPM.png"
    shot.write_bytes(b"png")
    assert existing_respelling("Owner's shot 2026-12-15 at 9.15.03 PM.png", str(tmp_path)) == str(shot)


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


def test_a_lowercase_am_screenshot_name_is_found(tmp_path):
    shot = tmp_path / "Screenshot 2026-12-17 at 10.00.00\u202fam.png"
    shot.write_bytes(b"png")
    assert existing_respelling("Screenshot 2026-12-17 at 10.00.00 am.png", str(tmp_path)) == str(shot)


def test_the_name_as_written_beats_a_narrow_space_sibling(tmp_path):
    typed = tmp_path / "shot 10.00.00 pm.png"
    typed.write_bytes(b"a")
    (tmp_path / "shot 10.00.00\u202fpm.png").write_bytes(b"b")
    read_target = _session(tmp_path, [tmp_path])
    assert read_target("shot 10.00.00 pm.png") == (str(typed), None)


def test_a_screenshot_copy_with_a_counter_is_found(tmp_path):
    for suffix in (" 2.png", " (2).png"):
        shot = tmp_path / ("Screenshot 2026-12-17 at 9.15.03\u202fPM" + suffix)
        shot.write_bytes(b"png")
        typed = "Screenshot 2026-12-17 at 9.15.03 PM" + suffix
        assert existing_respelling(typed, str(tmp_path)) == str(shot)
