"""Agent plugin integrity stamp + capability consent (hermetic)."""

from __future__ import annotations

pytest_plugins = ["tests.test_agent_plugins"]

import json
from pathlib import Path

import pytest

from harness.agent_plugins import AgentPluginError, load_agent_plugin
from harness.plugin_capabilities import (
    capability_set_hash,
)
from harness.plugin_registry import (
    consent_plugin_capabilities,
    enable_plugin,
    install_from_source,
)
from tests.test_agent_plugins import _valid_package, _write_json


def _package_requesting(root: Path, caps: list) -> Path:
    source = _valid_package(root)
    manifest = json.loads((source / "plugin.json").read_text(encoding="utf-8"))
    manifest["extensions"] = {"marionette": {"requested_capabilities": caps}}
    _write_json(source / "plugin.json", manifest)
    return source



def test_manifest_permissions_surface(tmp_path: Path) -> None:
    root = _valid_package(tmp_path / "plugin")
    manifest = json.loads((root / "plugin.json").read_text(encoding="utf-8"))
    manifest["permissions"] = ["network", "filesystem"]
    _write_json(root / "plugin.json", manifest)
    package = load_agent_plugin(root, tmp_path / "data")
    assert package.permissions == ("network", "filesystem")



def test_enable_without_consent_of_requested_caps_fails(
    plugins_home: Path, tmp_path: Path
) -> None:
    source = _package_requesting(tmp_path / "src", ["fs", "shell"])
    record = install_from_source(str(source))
    assert record.requested_capabilities == ["fs", "shell"]
    assert record.capability_set_hash == capability_set_hash(["fs", "shell"])
    assert record.consented_capabilities == []
    with pytest.raises(AgentPluginError, match="consent"):
        enable_plugin(record.id)
    consent_plugin_capabilities(record.id, ["fs"])
    with pytest.raises(AgentPluginError, match="consent"):
        enable_plugin(record.id)



def test_enabled_load_hashes_each_plugin_once_and_still_catches_tampering(
    plugins_home: Path, tmp_path: Path, monkeypatch,
) -> None:
    import harness.agent_plugins as agent_plugins
    import harness.plugin_registry as registry

    record = install_from_source(str(_valid_package(tmp_path / "src")))
    enable_plugin(record.id)
    calls = []
    real = agent_plugins.compute_plugin_content_sha256
    def counting(root):
        calls.append(root)
        return real(root)
    monkeypatch.setattr(agent_plugins, "compute_plugin_content_sha256", counting)
    monkeypatch.setattr(registry, "compute_package_sha256", counting)
    assert [pid for pid, _ns, _pkg in registry._load_enabled_packages()] == [record.id]
    assert len(calls) == 1

    installed = Path(record.path)
    (installed / "plugin.json").write_text(
        (installed / "plugin.json").read_text(encoding="utf-8") + "\n", encoding="utf-8",
    )
    assert registry._load_enabled_packages() == []
