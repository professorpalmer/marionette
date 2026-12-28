"""Plugin source URL resolve + install (git / https / github)."""

from __future__ import annotations

pytest_plugins = ["tests.test_agent_plugins"]

import shutil
from pathlib import Path

import pytest

from harness.api.plugins import PluginServices, post_plugins_install
from harness.plugin_registry import (
    plugins_dir,
    resolve_plugin_source,
)
from tests.test_agent_plugins import _valid_package



def test_resolve_github_https_and_shorthand() -> None:
    https = resolve_plugin_source("https://github.com/acme/widget")
    assert https.kind == "github"
    assert https.owner == "acme"
    assert https.repo == "widget"
    assert https.clone_url == "https://github.com/acme/widget.git"

    tagged = resolve_plugin_source("https://github.com/acme/widget.git#v1")
    assert tagged.kind == "github"
    assert tagged.ref == "v1"

    short = resolve_plugin_source("acme/widget@main")
    assert short.kind == "github"
    assert short.ref == "main"
    assert short.clone_url == "https://github.com/acme/widget.git"

    prefixed = resolve_plugin_source("github:acme/widget")
    assert prefixed.kind == "github"
    assert prefixed.clone_url == "https://github.com/acme/widget.git"



def _stub_clone(package: Path):
    def _clone(resolved, dest: Path) -> None:
        shutil.copytree(str(package), str(dest))

    return _clone



def test_post_install_accepts_resolved_git_https_github(
    plugins_home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del plugins_home
    package = _valid_package(tmp_path / "src-plugin")
    monkeypatch.setattr(
        "harness.plugin_registry._clone_resolved_source", _stub_clone(package)
    )
    svc = PluginServices()
    for body in (
        {"source": "git@github.com:acme/widget.git"},
        {"source": "https://example.test/plugins/widget"},
        {
            "source": {
                "kind": "github",
                "raw": "https://github.com/acme/widget",
                "cloneUrl": "https://github.com/acme/widget.git",
            }
        },
    ):
        shutil.rmtree(plugins_dir(), ignore_errors=True)
        status, payload = post_plugins_install(body, svc)
        assert status == 200, payload
        assert payload["ok"] is True
        assert payload["plugin"]["name"] == "portable.test"


def test_resolve_git_and_https() -> None:
    git = resolve_plugin_source("git@github.com:acme/widget.git")
    assert git.kind == "git"
    assert git.clone_url == "git@github.com:acme/widget.git"
    assert git.owner == "acme"
    assert git.repo == "widget"

    git_https = resolve_plugin_source("https://gitlab.example/acme/widget.git")
    assert git_https.kind == "git"
    assert git_https.clone_url == "https://gitlab.example/acme/widget.git"

    https = resolve_plugin_source("https://example.test/plugins/widget")
    assert https.kind == "https"
    assert https.clone_url == "https://example.test/plugins/widget"
