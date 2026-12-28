"""Filesystem failure boundaries for portable plugin replacement."""
import json
from pathlib import Path

import pytest

from harness import plugin_registry as registry
from harness.agent_plugins import AgentPluginError
from tests.test_agent_plugins import _valid_package, plugins_home  # noqa: F401


def snapshot(root):
    return {str(p.relative_to(root)): p.read_bytes()
            for p in root.rglob('*') if p.is_file()}


def prepared(tmp_path):
    source = _valid_package(tmp_path / 'source')
    manifest = json.loads((source / 'plugin.json').read_text())
    manifest['extensions'] = {'marionette': {'requested_capabilities': ['fs']}}
    (source / 'plugin.json').write_text(json.dumps(manifest))
    old = registry.install_from_source(str(source))
    registry.consent_plugin_capabilities(old.id, ['fs'])
    registry.enable_plugin(old.id)
    manifest['version'] = '2.0.0'
    manifest['extensions']['marionette']['requested_capabilities'] = ['fs', 'shell']
    (source / 'plugin.json').write_text(json.dumps(manifest))
    return source, old


@pytest.mark.parametrize('failure', ['copy', 'consent', 'load'])
def test_failed_replacement_restores_package_and_state(plugins_home, tmp_path, monkeypatch, failure):
    source, old = prepared(tmp_path)
    before = snapshot(registry.plugins_dir())
    original_copy = registry.shutil.copytree
    original_stamp = registry.write_integrity_stamp
    original_load = registry.load_agent_plugin

    def copy(src, dst, *args, **kwargs):
        if Path(src) == source and failure == 'copy':
            Path(dst).mkdir()
            (Path(dst) / 'plugin.json').write_bytes((source / 'plugin.json').read_bytes())
            raise OSError('interrupted copy')
        result = original_copy(src, dst, *args, **kwargs)
        if Path(src) == source:
            if failure == 'manifest':
                (Path(dst) / 'plugin.json').write_text('{}')
        return result

    def stamp(path):
        result = original_stamp(path)
        if failure == 'stamp':
            registry.integrity_stamp_path(path).write_text('{}')
        return result

    def fail_write(*args, **kwargs):
        raise OSError('state write failed')

    def load(path, data):
        if failure == 'load' and Path(path) == Path(old.path):
            raise AgentPluginError('final load failed')
        return original_load(path, data)

    with monkeypatch.context() as patch:
        patch.setattr(registry.shutil, 'copytree', copy)
        patch.setattr(registry, 'write_integrity_stamp', stamp)
        patch.setattr(registry, 'load_agent_plugin', load)
        if failure == 'enabled':
            patch.setattr(registry, '_write_enabled', fail_write)
        if failure == 'consent':
            patch.setattr(registry, '_write_capability_records', fail_write)
        with pytest.raises((OSError, AgentPluginError)):
            registry.install_from_source(str(source), force=True)
    assert snapshot(registry.plugins_dir()) == before
    assert [p.name for p in registry.plugins_dir().iterdir() if p.is_dir()] == [old.id]
    assert registry.verify_integrity_stamp(Path(old.path)) == old.sha256
    assert len(registry.list_enabled_plugin_skills()) == 1
    assert registry.discover_plugins()[0].version == '1.2.3'


def test_replacement_requires_explicit_enable_and_consent(plugins_home, tmp_path):
    source, old = prepared(tmp_path)
    new = registry.install_from_source(str(source), force=True)
    assert new.version == '2.0.0'
    assert new.path == old.path
    assert not new.enabled
    assert new.consented_capabilities == []
    assert registry.list_enabled_plugin_skills() == []
    assert len(registry.discover_plugins()) == 1
    with pytest.raises(AgentPluginError, match='consent'):
        registry.enable_plugin(new.id)
    registry.consent_plugin_capabilities(new.id, ['fs', 'shell'])
    registry.enable_plugin(new.id)
    registry.enable_plugin(new.id)
    assert len(registry.list_enabled_plugin_skills()) == 1
    servers = registry.list_enabled_mcp_servers()
    assert len(servers) == 1
    assert next(iter(servers.values()))['args'] == [str(Path(new.path) / 'server.py')]
    assert [p.name for p in registry.plugins_dir().iterdir() if p.is_dir()] == [old.id]



@pytest.fixture
def windows_readonly_delete(monkeypatch):
    """Emulate only Windows read-only unlink/rmdir denial, not Windows itself."""
    import os
    import stat
    for name in ('unlink', 'rmdir'):
        original = getattr(os, name)

        def checked(path, *args, _original=original, **kwargs):
            info = os.stat(path, dir_fd=kwargs.get('dir_fd'), follow_symlinks=False)
            if not info.st_mode & stat.S_IWUSR:
                raise PermissionError(13, 'emulated Windows read-only deletion', str(path))
            return _original(path, *args, **kwargs)

        monkeypatch.setattr(os, name, checked)



def interrupted_retirement(source, monkeypatch):
    from harness import plugin_recovery
    def fail(path):
        raise OSError('cleanup unavailable')
    with monkeypatch.context() as patch:
        patch.setattr(plugin_recovery, '_remove_retired', fail)
        with pytest.raises(OSError, match='cleanup unavailable'):
            registry.install_from_source(str(source), force=True)
    retired, = registry.plugins_dir().glob('.retired-*')
    return retired



@pytest.mark.parametrize('damaged', [False, True])
def test_legacy_retired_requires_intact_evidence(plugins_home, tmp_path, monkeypatch, damaged,
                                               windows_readonly_delete):
    source, old = prepared(tmp_path)
    retired = interrupted_retirement(source, monkeypatch)
    marker_path = retired / 'transaction.json'
    marker = json.loads(marker_path.read_text())
    del marker['retirement']
    marker_path.write_text(json.dumps(marker))
    payload = retired / 'old' / 'plugin.json'
    if damaged:
        payload.unlink()
    else:
        payload.chmod(0o444)
        marker_path.chmod(0o444)
        retired.chmod(0o555)
    before = snapshot(retired)
    if damaged:
        with pytest.raises(AgentPluginError, match='retirement blocked'):
            registry.discover_plugins()
        assert snapshot(retired) == before
    else:
        assert registry.discover_plugins()[0].version == '2.0.0'
        assert not retired.exists()
    assert registry.verify_integrity_stamp(Path(old.path))
