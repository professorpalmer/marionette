"""Hermetic download, extract, and process-ownership tests for local models."""
from __future__ import annotations

from tests._isolation import isolate_module_attr
import hashlib
import io
import json
import os
import stat
import subprocess
import tarfile
import threading
import time
import urllib.error
import urllib.request
import zipfile
from types import SimpleNamespace

import pytest

from harness.local_model_manager import (
    AssetRedirectHandler,
    EventLog,
    LocalModelError,
    LocalModelManager,
    ProbeRedirectHandler,
    _CREATE_NEW_PROCESS_GROUP,
    _CREATE_NO_WINDOW,
    _DETACHED_PROCESS,
    extract_archive,
    process_matches_identity,
    sha256_file,
    spawn_popen_kwargs,
    stop_process_tree,
    validate_download_url,
    zip_is_symlink,
)


_CATALOG_PLATFORMS = (
    "macos-arm64", "macos-x64", "linux-x64", "linux-arm64", "windows-x64", "windows-arm64",
)


def _tiny_catalog(tmp_path, payload=b"runtime-bytes"):
    digest = hashlib.sha256(payload).hexdigest()
    model = b"gguf-bytes"
    model_digest = hashlib.sha256(model).hexdigest()
    return {
        "version": 1,
        "runtime": {
            "id": "llama.cpp",
            "release": "test",
            "binary": "llama-server",
            "assets": {
                platform: {
                    "filename": "runtime.tar.gz",
                    "url": "http://fixture.test/runtime.tar.gz",
                    "sha256": digest,
                    "size": len(payload),
                    "archive": "tar.gz",
                }
                for platform in _CATALOG_PLATFORMS
            },
        },
        "models": [{
            "id": "qwen-test",
            "name": "Qwen test",
            "filename": "model.gguf",
            "url": "http://fixture.test/model.gguf",
            "revision": "abc",
            "sha256": model_digest,
            "size": len(model),
            "context_length": 2048,
            "min_ram_gb": 0,
            "recommended_ram_gb": 1,
            "min_disk_bytes": 1,
        }],
    }, payload, model


def _install_runtime(mgr, root, model_bytes, *, exe_name="llama-server", **runtime_fields):
    """Put a runtime exe and the model file in place and mark both ready."""
    runtime = root / "runtime" / "test"
    runtime.mkdir(parents=True)
    exe = runtime / exe_name
    exe.write_text("x", encoding="utf-8")
    (root / "models").mkdir()
    model_path = root / "models" / "model.gguf"
    model_path.write_bytes(model_bytes)
    mgr._set_component("runtime", status="ready", path=str(exe), **runtime_fields)
    mgr._set_component("model", status="ready", path=str(model_path), id="qwen-test")
    return exe, model_path


class _RangeBody:
    def __init__(self, data, start=0, status=200, headers=None, total=None):
        self._buf = io.BytesIO(data[start:] if status == 206 else data)
        self.status = status
        hdrs = dict(headers or {})
        if status == 206:
            end = (total or len(data)) - 1
            hdrs.setdefault(
                "Content-Range",
                "bytes %s-%s/%s" % (start, end, total if total is not None else len(data)),
            )
        self.headers = hdrs

    def read(self, n=-1):
        return self._buf.read(n)

    def close(self):
        return None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False



def test_extract_archive_rejects_zip_slip(tmp_path):
    archive = tmp_path / "bad.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("../escape.txt", "nope")
    with pytest.raises(LocalModelError) as exc:
        extract_archive(str(archive), str(tmp_path / "out"))
    assert exc.value.code == "unsafe_archive"


def test_extract_archive_promotes_safe_tar(tmp_path):
    archive = tmp_path / "ok.tar.gz"
    payload = tmp_path / "payload"
    payload.mkdir()
    (payload / "llama-server").write_text("bin", encoding="utf-8")
    with tarfile.open(archive, "w:gz") as tf:
        tf.add(payload / "llama-server", arcname="bin/llama-server")
    dest = tmp_path / "runtime"
    extract_archive(str(archive), str(dest))
    assert (dest / "bin" / "llama-server").is_file()


def test_download_resume_cancel_and_hash(tmp_path, monkeypatch):
    catalog, runtime_bytes, _model = _tiny_catalog(tmp_path)
    root = tmp_path / "lm"
    calls = {"n": 0}

    def urlopen(req, timeout=None):
        calls["n"] += 1
        start = 0
        rng = req.headers.get("Range") or req.get_header("Range")
        if rng and rng.startswith("bytes="):
            start = int(rng.split("=")[1].split("-")[0] or 0)
            return _RangeBody(runtime_bytes, start, status=206, total=len(runtime_bytes))
        return _RangeBody(runtime_bytes, 0, status=200)

    mgr = LocalModelManager(root=str(root), catalog=catalog, urlopen=urlopen)
    asset = catalog["runtime"]["assets"]["linux-x64"]
    # First pass: write part then cancel mid-way by pre-seeding part.
    part = mgr._part_path(asset["filename"])
    os.makedirs(os.path.dirname(part), exist_ok=True)
    with open(part, "wb") as handle:
        handle.write(runtime_bytes[:4])
    path = mgr.download_asset(asset, target="runtime")
    assert os.path.isfile(path)
    assert sha256_file(path) == asset["sha256"]
    assert calls["n"] == 1

    bad = dict(asset, sha256="0" * 64)
    with pytest.raises(LocalModelError) as exc:
        mgr.download_asset(bad, target="runtime")
    assert exc.value.code == "hash_mismatch"



def test_process_matches_identity_requires_alias():
    identity = {
        "alias": "marionette-abc",
        "nonce": "abc",
        "exe": "llama-server",
        "model_path": "/tmp/qwen.gguf",
    }
    assert process_matches_identity(os.getpid(), identity) is False


def test_start_uses_injected_popen_and_ready(tmp_path, monkeypatch):
    monkeypatch.setattr("harness.local_model_manager.find_free_port", lambda *a: 12345)
    catalog, _, model_bytes = _tiny_catalog(tmp_path)
    root = tmp_path / "lm"
    mgr = LocalModelManager(
        root=str(root),
        catalog=catalog,
        urlopen=lambda *a, **k: (_ for _ in ()).throw(AssertionError("no download")),
        sleeper=lambda _s: None,
        clock=lambda: 1.0,
        ready_timeout=1.0,
    )
    exe, model_path = _install_runtime(
        mgr, root, model_bytes,
        exe_name="llama-server.exe" if os.name == "nt" else "llama-server",
    )

    spawned = {}

    class _Proc:
        pid = 321

        def wait(self, timeout=None):
            return 0

        def kill(self):
            return None

    def popen(argv, **kwargs):
        spawned["argv"] = argv
        spawned["kwargs"] = kwargs
        return _Proc()

    mgr.popen = popen
    mgr._probe_health = lambda url, required_alias="": True
    snap = mgr.start()
    assert "--jinja" in spawned["argv"]
    assert "--host" in spawned["argv"]
    assert spawned["argv"][spawned["argv"].index("--host") + 1] == "127.0.0.1"
    assert "--alias" in spawned["argv"]
    assert snap["managed"]["process"]["healthy"] is True
    assert snap["managed"]["process"]["alias"]
    assert snap["managed"]["process"]["nonce"]
    if os.name == "nt":
        flags = spawned["kwargs"].get("creationflags") or 0
        assert flags & _CREATE_NEW_PROCESS_GROUP
        assert flags & _CREATE_NO_WINDOW
        assert not (flags & _DETACHED_PROCESS)
        assert "start_new_session" not in spawned["kwargs"]
    else:
        assert spawned["kwargs"].get("start_new_session") is True



def test_validate_download_url_https_allowlist(monkeypatch):
    monkeypatch.setattr(
        "harness.local_model_manager.is_safe_url_pinned",
        lambda url, **k: (True, "", "1.2.3.4"),
    )
    validate_download_url("https://github.com/ggml-org/llama.cpp/releases/download/b10442/x.tgz")
    with pytest.raises(LocalModelError) as exc:
        validate_download_url("http://github.com/ggml-org/llama.cpp/x")
    assert exc.value.code == "unsafe_url"
    with pytest.raises(LocalModelError):
        validate_download_url("https://evil.example/x")



def test_asset_redirect_max_and_https():
    assert AssetRedirectHandler.max_redirections == 5
    handler = AssetRedirectHandler()
    req = urllib.request.Request("https://github.com/ggml-org/llama.cpp/x")
    with pytest.raises(urllib.error.HTTPError):
        handler.redirect_request(req, None, 302, "Found", {}, "http://github.com/x")



def test_download_oversized_does_not_promote(tmp_path):
    catalog, runtime_bytes, _model = _tiny_catalog(tmp_path)
    mgr = LocalModelManager(root=str(tmp_path / "lm"), catalog=catalog)
    asset = dict(catalog["runtime"]["assets"]["linux-x64"], size=4)

    def urlopen(req, timeout=None):
        return _RangeBody(runtime_bytes, status=200)

    mgr.urlopen = urlopen
    with pytest.raises(LocalModelError) as exc:
        mgr.download_asset(asset, target="runtime")
    assert exc.value.code == "download"
    assert not os.path.exists(mgr._final_path(asset["filename"]))



def test_extract_rejects_tar_symlink(tmp_path):
    archive = tmp_path / "link.tar"
    with tarfile.open(archive, "w") as tf:
        info = tarfile.TarInfo("evil")
        info.type = tarfile.SYMTYPE
        info.linkname = "/etc/passwd"
        tf.addfile(info)
    with pytest.raises(LocalModelError) as exc:
        extract_archive(str(archive), str(tmp_path / "out"))
    assert exc.value.code == "unsafe_archive"
    assert not (tmp_path / "out").exists()



def test_extract_rejects_zip_symlink(tmp_path):
    archive = tmp_path / "link.zip"
    info = zipfile.ZipInfo("link")
    info.create_system = 3
    info.external_attr = (stat.S_IFLNK | 0o777) << 16
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr(info, "/etc/passwd")
    assert zip_is_symlink(info)
    with pytest.raises(LocalModelError) as exc:
        extract_archive(str(archive), str(tmp_path / "out"))
    assert exc.value.code == "unsafe_archive"



def test_windows_tree_stop_taskkill(monkeypatch):
    calls = []

    def fake_run(argv, **kwargs):
        calls.append(list(argv))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr("harness.local_model_manager._platform_name", lambda: "nt")
    isolate_module_attr(monkeypatch, "harness.local_model_manager", "subprocess", run=fake_run)
    stop_process_tree(4242, proc=None, grace=0, sleeper=lambda _s: None)
    assert calls[0][:4] == ["taskkill", "/PID", "4242", "/T"]
    assert "/F" not in calls[0]
    assert calls[1] == ["taskkill", "/PID", "4242", "/T", "/F"]



def test_readiness_requires_alias(tmp_path, monkeypatch):
    monkeypatch.setattr("harness.local_model_manager.find_free_port", lambda *a: 12345)
    catalog, _, model_bytes = _tiny_catalog(tmp_path)
    root = tmp_path / "lm"
    ticks = {"n": 0}
    stopped = []
    monkeypatch.setattr(
        "harness.local_model_manager.stop_process_tree",
        lambda pid, *args, **kwargs: stopped.append(pid),
    )

    def clock():
        ticks["n"] += 1
        return float(ticks["n"])

    mgr = LocalModelManager(
        root=str(root), catalog=catalog, sleeper=lambda _s: None,
        clock=clock, ready_timeout=2.0,
    )
    _install_runtime(mgr, root, model_bytes)

    class _Proc:
        pid = 77

        def poll(self):
            return None

        def wait(self, timeout=None):
            return 0

        def kill(self):
            return None

    mgr.popen = lambda *a, **k: _Proc()
    mgr._http_json = lambda *a, **k: {"payload": {"data": [{"id": "someone-else"}]}}
    with pytest.raises(LocalModelError) as exc:
        mgr.start()
    assert exc.value.code == "not_ready"
    assert stopped == [77]
    assert mgr._state()["managed"]["process"] is None
    assert mgr._procs == {}



def test_event_log_gap_emits_snapshot():
    log = EventLog(cursor=12)
    events = log.since(3)
    assert events[0]["kind"] == "snapshot"
    assert events[0]["cursor"] == 12



def test_runpod_https_save_with_manual_model(tmp_path, monkeypatch):
    catalog, _, _ = _tiny_catalog(tmp_path)
    monkeypatch.setattr(
        "harness.local_model_manager.is_safe_url_pinned",
        lambda url, **k: (True, "", "1.2.3.4"),
    )

    def transport(url, **kwargs):
        raise LocalModelError("Endpoint returned HTTP 404", code="probe", http_status=404)

    monkeypatch.setattr("harness.keys.set_api_key", lambda *a, **k: None)
    mgr = LocalModelManager(
        root=str(tmp_path / "lm"),
        catalog=catalog,
        probe_transport=transport,
    )
    snap = mgr.save_external(
        "https://abc.proxy.runpod.net/v1",
        accept_remote=True,
        model="qwen3-4b",
        name="runpod-box",
        api_key="sk-secret-value",
    )
    blob = json.dumps(snap)
    assert "sk-secret-value" not in blob
    row = snap["externals"][0]
    assert row["selected_model"] == "qwen3-4b"
    assert row["name"] == "runpod-box"
    assert row["vendor"] == "openai-compatible"
    assert row["healthy"] is True
    assert row["remote_accepted"] is True
    assert row.get("api_key") in (None, "", "••••")
    resolved = mgr.resolve_spec("local:%s/qwen3-4b" % row["id"])
    assert resolved["base_url"].startswith("https://")
    assert resolved["secret_reach"].startswith("local-")


def test_set_external_context_updates_without_probe(tmp_path):
    catalog, _, _ = _tiny_catalog(tmp_path)
    mgr = LocalModelManager(root=str(tmp_path / "lm"), catalog=catalog)
    state = mgr._state()
    state["externals"] = [{
        "id": "openai-compatible-bonsai",
        "name": "bonsai",
        "vendor": "openai-compatible",
        "base_url": "http://127.0.0.1:8080/v1",
        "models": ["bonsai-2-27b"],
        "selected_model": "bonsai-2-27b",
        "context_length": 98304,
        "healthy": True,
        "kind": "loopback",
        "requires_key": False,
    }]
    mgr._save(state)
    probed = {"n": 0}

    def boom(*a, **k):
        probed["n"] += 1
        raise AssertionError("set_external_context must not probe")

    mgr.probe = boom  # type: ignore[method-assign]
    snap = mgr.set_external_context("openai-compatible-bonsai", 262144)
    assert probed["n"] == 0
    assert snap["externals"][0]["context_length"] == 262144
    with pytest.raises(LocalModelError) as exc:
        mgr.set_external_context("openai-compatible-bonsai", 0)
    assert exc.value.code == "invalid_context"
    with pytest.raises(LocalModelError) as exc:
        mgr.set_external_context("missing", 8192)
    assert exc.value.code == "unknown_endpoint"



def test_external_survives_manager_restart(tmp_path, monkeypatch):
    catalog, _, _ = _tiny_catalog(tmp_path)
    monkeypatch.setattr(
        "harness.local_model_manager.is_safe_url_pinned",
        lambda url, **k: (True, "", "1.2.3.4"),
    )
    root = str(tmp_path / "lm")
    first = LocalModelManager(
        root=root,
        catalog=catalog,
        probe_transport=lambda *a, **k: {
            "payload": {"data": []},
            "headers": {},
            "status": 200,
        },
    )
    first.save_external(
        "https://abc.proxy.runpod.net/v1",
        accept_remote=True,
        model="manual-qwen",
        name="kept",
    )
    second = LocalModelManager(root=root, catalog=catalog)
    specs = second.usable_specs()
    assert any(spec.endswith("/manual-qwen") for spec in specs)
    row = second._state()["externals"][0]
    resolved = second.resolve_spec("local:%s/manual-qwen" % row["id"])
    assert resolved["base_url"]
    assert resolved["secret_reach"] == lm_reach(row["id"])


def lm_reach(endpoint_id):
    from harness.local_models import local_secret_reach
    return local_secret_reach(endpoint_id)



def test_runpod_wrong_key_is_auth_error(tmp_path, monkeypatch):
    catalog, _, _ = _tiny_catalog(tmp_path)
    monkeypatch.setattr(
        "harness.local_model_manager.is_safe_url_pinned",
        lambda url, **k: (True, "", "1.2.3.4"),
    )

    def transport(url, **kwargs):
        raise LocalModelError("Endpoint returned HTTP 401: unauthorized", code="probe", http_status=401)

    mgr = LocalModelManager(
        root=str(tmp_path / "lm"), catalog=catalog, probe_transport=transport,
    )
    with pytest.raises(LocalModelError) as exc:
        mgr.probe(
            "https://api.runpod.ai/v2/xxx/openai/v1",
            api_key="wrong-key",
            accept_remote=True,
        )
    assert exc.value.code == "auth"
    assert exc.value.http_status == 401



def test_runpod_distinct_paths_coexist(tmp_path, monkeypatch):
    catalog, _, _ = _tiny_catalog(tmp_path)
    monkeypatch.setattr(
        "harness.local_model_manager.is_safe_url_pinned",
        lambda url, **k: (True, "", "1.2.3.4"),
    )

    def transport(url, **kwargs):
        return {"payload": {"data": []}, "headers": {}, "status": 200}

    mgr = LocalModelManager(
        root=str(tmp_path / "lm"), catalog=catalog, probe_transport=transport,
    )
    first = mgr.save_external(
        "https://api.runpod.ai/v2/aaa/openai/v1",
        accept_remote=True,
        model="qwen-a",
    )
    second = mgr.save_external(
        "https://api.runpod.ai/v2/bbb/openai/v1",
        accept_remote=True,
        model="qwen-b",
    )
    ids = [item["id"] for item in second["externals"]]
    assert len(ids) == 2
    assert ids[0] != ids[1]
    assert first["externals"][0]["id"] in ids



def test_download_reuses_verified_final(tmp_path):
    catalog, runtime_bytes, _model = _tiny_catalog(tmp_path)
    mgr = LocalModelManager(root=str(tmp_path / "lm"), catalog=catalog)
    asset = catalog["runtime"]["assets"]["linux-x64"]
    final = mgr._final_path(asset["filename"])
    os.makedirs(os.path.dirname(final), exist_ok=True)
    with open(final, "wb") as handle:
        handle.write(runtime_bytes)
    calls = {"n": 0}

    def urlopen(req, timeout=None):
        calls["n"] += 1
        return _RangeBody(runtime_bytes, status=200)

    mgr.urlopen = urlopen
    path = mgr.download_asset(asset, target="runtime")
    assert path == final
    assert calls["n"] == 0



def test_cancel_all_then_resume_download(tmp_path):
    catalog, runtime_bytes, _model = _tiny_catalog(tmp_path)
    mgr = LocalModelManager(root=str(tmp_path / "lm"), catalog=catalog)
    asset = catalog["runtime"]["assets"]["linux-x64"]

    class _Chunked:
        def __init__(self):
            self.sent = False

        def read(self, n=-1):
            if not self.sent:
                self.sent = True
                mgr.cancel("all")
                return runtime_bytes[:2]
            return runtime_bytes[2:]

        def close(self):
            return None

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    mgr.urlopen = lambda req, timeout=None: _Chunked()
    with pytest.raises(LocalModelError) as exc:
        mgr.download_asset(asset, target="runtime")
    assert exc.value.code == "cancelled"
    part = mgr._part_path(asset["filename"])
    assert os.path.exists(part)
    mgr._clear_cancel("all")
    mgr.urlopen = lambda req, timeout=None: _RangeBody(
        runtime_bytes, start=os.path.getsize(part), status=206, total=len(runtime_bytes),
    )
    path = mgr.download_asset(asset, target="runtime")
    assert sha256_file(path) == asset["sha256"]


def test_cancelled_component_is_paused_not_error(tmp_path):
    catalog, _, _ = _tiny_catalog(tmp_path)
    mgr = LocalModelManager(root=str(tmp_path / "lm"), catalog=catalog)
    mgr._install_runtime = lambda: mgr._set_component(
        "runtime", status="ready", path="/bin/x", error=None,
    )

    def cancel_model(_model_id=""):
        raise LocalModelError("Download cancelled", code="cancelled")

    mgr._install_model = cancel_model
    mgr._install_worker("all", "qwen-test")
    state = mgr._state()
    assert state["managed"]["runtime"]["status"] == "ready"
    assert state["managed"]["model"]["status"] == "paused"
    assert state["managed"]["runtime"]["status"] != "error"



def test_overlapping_install_is_rejected_while_running(tmp_path, monkeypatch):
    catalog, runtime_bytes, _ = _tiny_catalog(tmp_path)
    monkeypatch.setattr('harness.local_model_manager.detect_hardware', lambda *_a, **_k: {'supported': True})
    started = threading.Event()
    release = threading.Event()
    mgr = LocalModelManager(root=str(tmp_path / "lm"), catalog=catalog)

    class _Blocked:
        def read(self, n=-1):
            started.set()
            release.wait()
            if getattr(self, 'sent', False):
                return b''
            self.sent = True
            return runtime_bytes

        def close(self):
            return None

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        @property
        def status(self):
            return 200

        headers = {}

    def urlopen(req, timeout=None):
        body = _Blocked()
        return body

    mgr.urlopen = urlopen
    first = mgr.install("runtime", background=True)
    worker = mgr._workers['runtime']
    try:
        assert started.wait(10), 'background install did not start'
        with pytest.raises(LocalModelError) as exc:
            mgr.install("runtime", background=True)
        assert exc.value.code == "busy"
        assert [w for w in mgr._workers.values() if w is not None and w.is_alive()] == [worker]
    finally:
        release.set()
        worker.join(10)
        assert not worker.is_alive(), 'background install did not finish'
    assert first["managed"]



def test_event_log_wait_wakes_on_append():
    log = EventLog()
    seen = []

    def waiter():
        seen.extend(log.wait_since(0, timeout=2.0))

    thread = threading.Thread(target=waiter)
    thread.start()
    time.sleep(0.05)
    log.append("progress", {"n": 1})
    thread.join(2)
    assert seen
    assert seen[0]["kind"] == "progress"



def test_windows_identity_matches_start_key_and_image(monkeypatch):
    monkeypatch.setattr("harness.local_model_manager._platform_name", lambda: "nt")
    monkeypatch.setattr(
        "harness.local_model_manager._windows_pid_query",
        lambda pid: {
            "alive": True,
            "image": r"C:\\tools\\llama-server.exe",
            "start_key": "deadbeefcafebabe",
        },
    )
    identity = {
        "exe": r"C:\\tools\\llama-server.exe",
        "start_key": "deadbeefcafebabe",
        "alias": "marionette-x",
        "nonce": "x",
        "model_path": r"C:\\models\\qwen.gguf",
    }
    assert process_matches_identity(11, identity) is True
    identity["start_key"] = "other"
    assert process_matches_identity(11, identity) is False



def test_probe_refuses_all_redirects_including_public_origin():
    handler = ProbeRedirectHandler()
    req = urllib.request.Request("https://proxy.runpod.net/v1/models")
    with pytest.raises(urllib.error.HTTPError) as exc:
        handler.redirect_request(
            req, None, 302, "Found", {"Authorization": "Bearer secret"},
            "https://evil.example/steal",
        )
    assert "must not redirect" in str(exc.value).lower()
    assert "secret" not in str(exc.value).lower()



def test_empty_key_on_resave_preserves_vault_key(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_STATE_DIR", str(tmp_path))
    catalog, _, _ = _tiny_catalog(tmp_path)
    stored = {}

    def set_key(reach, value):
        stored[reach] = value

    def status(reach):
        value = stored.get(reach) or ""
        return {"has_key": bool(value), "masked": "••••" if value else ""}

    monkeypatch.setattr("harness.keys.set_api_key", set_key)
    monkeypatch.setattr("harness.keys.get_api_key_status", status)
    mgr = LocalModelManager(
        root=str(tmp_path / "lm"),
        catalog=catalog,
        probe_transport=lambda *a, **k: {
            "payload": {"data": [{"id": "llama3"}]}, "headers": {}, "status": 200,
        },
    )
    first = mgr.save_external(
        "http://192.168.1.20:8080/v1",
        api_key="sk-secret-value",
        accept_lan=True,
        model="llama3",
    )
    blob = json.dumps(first) + json.dumps(mgr.events.since(0))
    assert "sk-secret-value" not in blob
    assert first["externals"][0]["has_key"] is True
    second = mgr.save_external(
        "http://192.168.1.20:8080/v1",
        api_key="",
        accept_lan=True,
        model="llama3",
    )
    row = second["externals"][0]
    assert row["has_key"] is True
    assert "sk-secret-value" not in json.dumps(second)
    assert stored[lm_reach(row["id"])] == "sk-secret-value"


def test_concurrent_install_and_start_rejected(tmp_path, monkeypatch):
    catalog, _, _ = _tiny_catalog(tmp_path)
    monkeypatch.setattr(
        "harness.local_model_manager.detect_hardware",
        lambda *_a, **_k: {"supported": True},
    )
    mgr = LocalModelManager(root=str(tmp_path / "lm"), catalog=catalog)
    hold = threading.Event()

    def blocker():
        hold.wait(2)

    worker = threading.Thread(target=blocker, daemon=True)
    worker.start()
    mgr._workers["all"] = worker
    with pytest.raises(LocalModelError) as exc:
        mgr.install("all", model_id="qwen-test")
    assert exc.value.code == "busy"
    mgr._start_in_progress = True
    with pytest.raises(LocalModelError) as exc:
        mgr.start()
    assert exc.value.code == "busy"
    hold.set()
    worker.join(1)



def test_probe_uses_one_dns_pin(tmp_path, monkeypatch):
    catalog, _, _ = _tiny_catalog(tmp_path)
    pins = []

    def pinned(url, **k):
        pins.append(url)
        return True, "", "1.2.3.4"

    monkeypatch.setattr("harness.local_model_manager.is_safe_url_pinned", pinned)

    class _Resp:
        status = 200
        headers = {}

        def __init__(self):
            self._buf = io.BytesIO(b'{"data":[{"id":"qwen"}]}')

        def read(self, n=-1):
            return self._buf.read(n)

        def close(self):
            return None

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    seen_pin = []

    def fake_urlopen(req, timeout=None, **kwargs):
        seen_pin.append(kwargs.get("pinned_ip"))
        return _Resp()

    monkeypatch.setattr("harness.local_model_manager.probe_urlopen", fake_urlopen)
    mgr = LocalModelManager(root=str(tmp_path / "lm"), catalog=catalog)
    result = mgr.probe("https://models.example/v1", accept_remote=True)
    assert result["ok"] is True
    assert len(pins) == 1
    assert seen_pin
    assert all(ip == "1.2.3.4" for ip in seen_pin)



def _seed_external(mgr, **fields):
    state = mgr._state()
    row = {
        "id": "ollama-127-0-0-1-11434",
        "name": "ollama",
        "vendor": "ollama",
        "base_url": "http://127.0.0.1:11434/v1",
        "models": ["llama3"],
        "selected_model": "llama3",
        "healthy": True,
        "has_key": False,
        "kind": "loopback",
        "requires_key": False,
        "lan_accepted": False,
        "remote_accepted": False,
    }
    row.update(fields)
    state["externals"] = [row]
    mgr._save(state)
    return row


def _tool_call_payload(name="marionette_capability_probe", arguments="{\"ok\":true}"):
    return {
        "choices": [{
            "message": {
                "tool_calls": [{
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": name, "arguments": arguments},
                }],
            },
        }],
    }



def test_verify_tool_calling_auth_is_error(tmp_path):
    catalog, _, _ = _tiny_catalog(tmp_path)

    def transport(url, **kwargs):
        return {"payload": {}, "headers": {}, "status": 401}

    mgr = LocalModelManager(
        root=str(tmp_path / "lm"), catalog=catalog, probe_transport=transport,
    )
    _seed_external(mgr)
    snap = mgr.verify_tool_calling("local:ollama-127-0-0-1-11434/llama3")
    row = snap["externals"][0]
    assert row["tool_calling"]["status"] == "error"
    assert "API key" in row["tool_calling"]["reason"]
    assert row["healthy"] is True



def _serve_once(status, body, content_type="application/json"):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            raw = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@pytest.mark.parametrize("status,body,content_type,expected", [
    (
        503,
        '{"error":{"type":"model_maintenance","message":"CyberKimi is currently in '
        'maintenance mode. Please use CyberGLM instead."}}',
        "application/json",
        "The endpoint returned HTTP 503: CyberKimi is currently in maintenance mode. "
        "Please use CyberGLM instead.",
    ),
    (
        401,
        '{"error":{"type":"authentication_error","message":"A valid API key is required."}}',
        "application/json",
        "The endpoint rejected the API key: A valid API key is required.",
    ),
    (
        500,
        '{"error":{"message":"bad key sk-or-v1-0123456789abcdef0123456789abcdef"}}',
        "application/json",
        "The endpoint returned HTTP 500: bad key REDACTED",
    ),
])
def test_verify_tool_calling_surfaces_provider_error_body(
    tmp_path, status, body, content_type, expected,
):
    catalog, _, _ = _tiny_catalog(tmp_path)
    server = _serve_once(status, body, content_type)
    try:
        port = server.server_address[1]
        mgr = LocalModelManager(root=str(tmp_path / "lm"), catalog=catalog)
        _seed_external(mgr, base_url="http://127.0.0.1:%d/v1" % port)
        snap = mgr.verify_tool_calling("local:ollama-127-0-0-1-11434/llama3")
    finally:
        server.shutdown()
        server.server_close()
    row = snap["externals"][0]
    assert row["tool_calling"]["status"] == "error"
    assert row["tool_calling"]["reason"] == expected


def test_verify_public_without_key_fails_closed(tmp_path):
    catalog, _, _ = _tiny_catalog(tmp_path)
    called = []

    def transport(url, **kwargs):
        called.append(url)
        raise AssertionError("public verify must not send a request without a key")

    mgr = LocalModelManager(
        root=str(tmp_path / "lm"), catalog=catalog, probe_transport=transport,
    )
    _seed_external(
        mgr,
        id="runpod-box",
        base_url="https://proxy.runpod.net/v1",
        kind="public",
        requires_key=True,
        remote_accepted=True,
        has_key=False,
    )
    snap = mgr.verify_tool_calling("local:runpod-box/llama3")
    row = snap["externals"][0]
    assert row["tool_calling"]["status"] == "error"
    assert row["tool_calling"]["reason"] == "This public endpoint requires an API key."
    assert row["healthy"] is True
    assert called == []


def test_verify_does_not_persist_or_echo_secret(tmp_path, monkeypatch):
    catalog, _, _ = _tiny_catalog(tmp_path)
    monkeypatch.setattr(
        "harness.local_model_manager.is_safe_url_pinned",
        lambda url, **k: (True, "", "1.2.3.4"),
    )
    monkeypatch.setenv("LOCAL_RUNPOD_BOX_API_KEY", "sk-secret-value")
    monkeypatch.setattr("harness.keys.hydrate_reach_key", lambda _reach: True)
    monkeypatch.setattr(
        "harness.keys.get_env_var_for_reach",
        lambda _reach: "LOCAL_RUNPOD_BOX_API_KEY",
    )

    def transport(url, **kwargs):
        assert "sk-secret-value" in (kwargs.get("headers") or {}).get("Authorization", "")
        return {"payload": _tool_call_payload(), "headers": {}, "status": 200}

    mgr = LocalModelManager(
        root=str(tmp_path / "lm"), catalog=catalog, probe_transport=transport,
    )
    _seed_external(
        mgr,
        id="runpod-box",
        base_url="https://proxy.runpod.net/v1",
        kind="public",
        requires_key=True,
        remote_accepted=True,
        has_key=True,
    )
    snap = mgr.verify_tool_calling("local:runpod-box/llama3")
    blob = json.dumps(snap) + json.dumps(mgr.events.since(0))
    assert "sk-secret-value" not in blob
    assert snap["externals"][0]["tool_calling"]["status"] == "verified"
    assert snap["externals"][0].get("api_key") in (None, "", "••••")



class _LeaseProcess:
    pid = 424242

    def __init__(self):
        self.exited = False

    def poll(self):
        return 0 if self.exited else None

    def wait(self, timeout=None):
        if not self.exited:
            raise subprocess.TimeoutExpired('llama-server', timeout)
        return 0


def _lease_manager(tmp_path, monkeypatch):
    catalog, _, _ = _tiny_catalog(tmp_path)
    mgr = LocalModelManager(root=str(tmp_path / 'leases'), catalog=catalog)
    proc = _LeaseProcess()
    log = io.BytesIO()
    mgr._procs[proc.pid] = (proc, log)
    mgr._set_component('runtime', status='ready')
    mgr._set_component('model', id='qwen-test', status='ready')
    state = mgr._state()
    state['managed']['process'] = dict(pid=proc.pid, port=12345, host='127.0.0.1',
                                       healthy=True, alias='marionette-test')
    mgr._save(state)
    monkeypatch.setattr(mgr, '_probe_health', lambda *a, **k: True)
    monkeypatch.setattr('harness.local_model_manager.stop_process_tree',
                        lambda *a, **k: setattr(proc, 'exited', True))
    return mgr, proc, log


def test_request_scope_drains_before_stop_and_rejects_new_work(tmp_path, monkeypatch):
    mgr, proc, log = _lease_manager(tmp_path, monkeypatch)
    errors = []
    def stop():
        try:
            mgr.stop()
        except Exception as exc:
            errors.append(exc)
    with mgr.request_scope('local:managed/qwen-test') as endpoint:
        assert endpoint.base_url == 'http://127.0.0.1:12345/v1'
        with pytest.raises(AttributeError):
            endpoint.generation = 999
        assert mgr.active_requests == 1
        worker = threading.Thread(target=stop)
        worker.start()
        with mgr._condition:
            assert mgr._condition.wait_for(lambda: mgr._stopping, timeout=2)
        assert not proc.exited
        with pytest.raises(LocalModelError):
            with mgr.request_scope('local:managed/qwen-test'):
                pass
        with pytest.raises(LocalModelError):
            mgr.start()
    worker.join(2)
    assert not worker.is_alive() and not errors
    assert proc.exited and log.closed
    assert mgr.active_requests == 0
    assert mgr._state()['managed']['process'] is None


def test_idle_policy_expires_owned_child_after_final_request(tmp_path, monkeypatch):
    mgr, proc, _log = _lease_manager(tmp_path, monkeypatch)
    now = [100.0]
    scheduled = []
    mgr._idle_clock = lambda: now[0]
    mgr._idle_scheduler = lambda delay, callback: scheduled.append((delay, callback))
    mgr.set_idle_policy(1)
    with mgr.request_scope('local:managed/qwen-test'):
        assert mgr.active_requests == 1
    assert scheduled and scheduled[0][0] == 60
    now[0] = 160.0
    scheduled[0][1]()
    assert proc.exited
    assert mgr._state()['managed']['process'] is None



def test_shutdown_blocks_new_start_and_model_removal_stops_child(tmp_path, monkeypatch):
    mgr, proc, _ = _lease_manager(tmp_path, monkeypatch)
    mgr.remove('model')
    assert proc.exited
    mgr.shutdown()
    with pytest.raises(LocalModelError, match='shut'):
        mgr.start()



def test_shutdown_waits_for_start_then_reaps_child(tmp_path, monkeypatch):
    mgr, old, _ = _lease_manager(tmp_path, monkeypatch)
    mgr.stop()
    exe = tmp_path / 'server'
    model = tmp_path / 'model.gguf'
    exe.write_text('fixture')
    model.write_text('fixture')
    mgr._set_component('runtime', status='ready', path=str(exe))
    mgr._set_component('model', status='ready', id='qwen-test', path=str(model))
    entered, release = threading.Event(), threading.Event()
    child = _LeaseProcess()
    def popen(*a, **k):
        entered.set()
        assert release.wait(2)
        return child
    mgr.popen = popen
    monkeypatch.setattr('harness.local_model_manager.find_free_port', lambda *a: 12346)
    monkeypatch.setattr('harness.local_model_manager.read_process_start_key', lambda *a: '')
    monkeypatch.setattr('harness.local_model_manager.stop_process_tree',
                        lambda *a, **k: setattr(child, 'exited', True))
    start = threading.Thread(target=mgr.start)
    start.start()
    assert entered.wait(2)
    shutdown = threading.Thread(target=mgr.shutdown)
    shutdown.start()
    with mgr._condition:
        assert mgr._condition.wait_for(lambda: mgr._shutdown, timeout=2)
    with pytest.raises(LocalModelError):
        mgr.remove('all')
    release.set()
    start.join(2)
    shutdown.join(2)
    assert not start.is_alive() and not shutdown.is_alive()
    assert child.exited and not mgr._procs
    assert mgr._state()['managed']['process'] is None



def test_stop_observes_real_owned_child_exit(tmp_path):
    import sys
    mgr = LocalModelManager(root=str(tmp_path / 'real-child'), catalog={'models': []})
    log = io.BytesIO()
    proc = subprocess.Popen(
        [sys.executable, '-c', 'import time; time.sleep(60)'],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        **spawn_popen_kwargs(),
    )
    try:
        mgr._procs[proc.pid] = (proc, log)
        state = mgr._state()
        state['managed']['process'] = dict(pid=proc.pid, port=12345, healthy=True)
        mgr._save(state)
        mgr.stop()
        assert proc.poll() is not None
        assert log.closed and not mgr._procs
        assert mgr._state()['managed']['process'] is None
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=5)



def test_stop_during_start_cannot_publish_late_ready(tmp_path, monkeypatch):
    mgr, _, _ = _lease_manager(tmp_path, monkeypatch)
    mgr.stop()
    exe, model = tmp_path / 'server', tmp_path / 'model.gguf'
    exe.write_text('fixture')
    model.write_text('fixture')
    mgr._set_component('runtime', status='ready', path=str(exe))
    mgr._set_component('model', status='ready', id='qwen-test', path=str(model))
    child = _LeaseProcess()
    mgr.popen = lambda *a, **k: child
    entered, release = threading.Event(), threading.Event()
    def ready(*a):
        entered.set()
        assert release.wait(2)
        return True
    monkeypatch.setattr(mgr, '_wait_ready', ready)
    monkeypatch.setattr('harness.local_model_manager.find_free_port', lambda *a: 12346)
    monkeypatch.setattr('harness.local_model_manager.read_process_start_key', lambda *a: '')
    monkeypatch.setattr('harness.local_model_manager.stop_process_tree',
                        lambda *a, **k: setattr(child, 'exited', True))
    errors = []
    def start():
        try:
            mgr.start()
        except Exception as exc:
            errors.append(exc)
    worker = threading.Thread(target=start)
    worker.start()
    assert entered.wait(2)
    try:
        snapshot = mgr.stop()
        assert snapshot['managed']['residency'] == 'stopping'
    finally:
        release.set()
        worker.join(2)
    assert not worker.is_alive() and not errors
    assert child.exited and not mgr._procs
    assert mgr._state()['managed']['process'] is None
    assert not any(event['kind'] == 'started' for event in mgr.events_since(0))



def test_start_after_reconcile_clears_dead_child(tmp_path, monkeypatch):
    mgr, old, _ = _lease_manager(tmp_path, monkeypatch)
    old.exited = True
    exe, model = tmp_path / 'server', tmp_path / 'model.gguf'
    exe.write_text('fixture')
    model.write_text('fixture')
    mgr._set_component('runtime', status='ready', path=str(exe))
    mgr._set_component('model', status='ready', id='qwen-test', path=str(model))
    child = _LeaseProcess()
    mgr.popen = lambda *a, **k: child
    monkeypatch.setattr('harness.local_model_manager.find_free_port', lambda *a: 12346)
    monkeypatch.setattr('harness.local_model_manager.read_process_start_key', lambda *a: '')
    assert mgr.start()['managed']['usable'] is True
    assert mgr._procs[child.pid][0] is child



def test_remove_retains_files_when_stop_is_still_in_progress(tmp_path, monkeypatch):
    mgr, proc, _ = _lease_manager(tmp_path, monkeypatch)
    from pathlib import Path
    marker = Path(mgr.models_dir()) / 'keep.gguf'
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text('model')
    entered, release = threading.Event(), threading.Event()
    def terminate(*a, **k):
        entered.set()
        assert release.wait(2)
        proc.exited = True
    monkeypatch.setattr('harness.local_model_manager.stop_process_tree', terminate)
    finish = mgr._finish_stop
    worker = threading.Thread(target=finish)
    def competing_finish():
        worker.start()
        assert entered.wait(2)
        finish()
    monkeypatch.setattr(mgr, '_finish_stop', competing_finish)
    try:
        with pytest.raises(LocalModelError) as error:
            mgr.remove()
        assert error.value.code == 'busy'
        assert marker.exists() and not proc.exited
    finally:
        release.set()
        worker.join(2)
    assert not worker.is_alive()



class _IdleScheduler:
    class Call:
        def __init__(self, delay, callback):
            self.delay = delay
            self.callback = callback
            self.cancelled = False

        def cancel(self):
            self.cancelled = True

    def __init__(self):
        self.calls = []

    def __call__(self, delay, callback):
        call = self.Call(delay, callback)
        self.calls.append(call)
        return call


def _idle_fixture(tmp_path, monkeypatch):
    mgr, proc, log = _lease_manager(tmp_path, monkeypatch)
    wall, mono = [1000.0], [10.0]
    scheduler = _IdleScheduler()
    mgr.clock = lambda: wall[0]
    mgr._idle_clock = lambda: mono[0]
    mgr._idle_scheduler = scheduler
    mgr.set_idle_policy(1)
    return mgr, proc, wall, mono, scheduler


def test_idle_deadline_uses_last_release_and_monotonic_time(tmp_path, monkeypatch):
    mgr, proc, wall, mono, scheduler = _idle_fixture(tmp_path, monkeypatch)
    assert not scheduler.calls
    with mgr.request_scope('local:managed/qwen-test'):
        with mgr.request_scope('local:managed/qwen-test'):
            mono[0] = 20
            wall[0] = 1010
        assert not scheduler.calls
        mono[0] = 30
        wall[0] = 1020
    before = mgr.snapshot()['managed']
    assert before['last_activity_at'] == 1020
    assert before['idle_deadline_at'] == 1080
    assert before['observed_at'] == 1020
    assert scheduler.calls[-1].delay == 60
    wall[0] = 999999
    mono[0] = 89
    for _ in range(3):
        assert mgr.snapshot()['managed']['idle_deadline_at'] == 1080
        mgr.events_since(0)
    scheduler.calls[-1].callback()
    assert not proc.exited
    assert scheduler.calls[-1].delay == 1
    mono[0] = 90
    scheduler.calls[-1].callback()
    assert proc.exited
    stopped = mgr.snapshot()['managed']
    assert stopped['residency'] == 'stopped'
    assert stopped['stop_reason'] == 'inactivity'
    assert stopped['idle_deadline_at'] is None
    assert len([e for e in mgr.events_since(0) if e['kind'] == 'stopped']) == 1
    scheduler.calls[-1].callback()
    assert len([e for e in mgr.events_since(0) if e['kind'] == 'stopped']) == 1
    with pytest.raises(LocalModelError):
        with mgr.request_scope('local:managed/qwen-test'):
            pass



def test_idle_disabled_release_and_external_request_never_arm(tmp_path, monkeypatch):
    mgr, proc, wall, mono, scheduler = _idle_fixture(tmp_path, monkeypatch)
    mgr.set_idle_policy(0)
    with mgr.request_scope('local:managed/qwen-test'):
        pass
    assert not scheduler.calls
    state = mgr._state()
    state['externals'] = [dict(id='box', base_url='http://127.0.0.1:9999/v1',
        models=['qwen'], selected_model='qwen', healthy=True, kind='loopback')]
    mgr._save(state)
    with mgr.request_scope('local:box/qwen'):
        assert mgr.active_requests == 0
    assert not scheduler.calls



@pytest.mark.parametrize('platform, operation, outcome', [
    ('posix', 'stop', 'delayed'), ('posix', 'stop', 'force_reuse'),
    ('posix', 'stop', 'stays_alive'), ('posix', 'stop', 'birth_mismatch'),
    ('nt', 'stop', 'delayed'), ('nt', 'stop', 'command_mismatch'),
])
def test_adopted_stop_observes_identity_and_exit(tmp_path, monkeypatch, platform, operation, outcome):
    import harness.local_model_manager as module
    mgr = LocalModelManager(root=str(tmp_path / 'adopted'), catalog={'models': []})
    mgr.snapshot = mgr._state
    identity = dict(pid=424242, exe='llama-server', start_key='original', healthy=True)
    if outcome == 'missing_birth':
        identity.pop('start_key')
    state = mgr._state()
    state['managed']['process'] = identity
    mgr._save(state)
    live = dict(alive=True, image='llama-server', start_key='original')
    if outcome == 'missing':
        live['alive'] = False
    elif outcome == 'birth_mismatch':
        live['start_key'] = 'replacement'
    elif outcome == 'missing_live_birth':
        live['start_key'] = ''
    elif outcome == 'missing_command':
        live['image'] = ''
    elif outcome == 'command_mismatch':
        live['image'] = 'unrelated'
    now = [0.0]
    calls = []
    forced_at = []
    def query(pid):
        assert pid == 424242
        if outcome == 'exiting_unknown' and forced_at and live['alive']:
            return None
        if outcome == 'unknown' or (outcome == 'unknown_escalation' and calls) or (outcome == 'unknown_after_force' and forced_at):
            return None
        return dict(live)
    def kill(pid, sig):
        assert pid == 424242
        if sig == 0:
            if query(pid) is None:
                raise PermissionError()
            if not live['alive']:
                raise ProcessLookupError()
            return
        calls.append(sig)
        if sig == module._SIGKILL:
            forced_at.append(now[0])
        if outcome == 'denied' and platform == 'posix':
            raise PermissionError()
    def taskkill(argv, **kwargs):
        kill(int(argv[2]), module._SIGKILL if '/F' in argv else module._SIGTERM)
        return subprocess.CompletedProcess(argv, 1 if outcome == 'denied' else 0)
    def sleep(seconds):
        # A separate thread must be able to acquire the manager lock during waits.
        acquired = []
        thread = threading.Thread(target=lambda: (mgr._lock.acquire(), acquired.append(True), mgr._lock.release()))
        thread.start()
        thread.join(1)
        assert acquired
        now[0] += seconds
        if outcome == 'grace_exit':
            live['alive'] = False
        elif outcome == 'grace_reuse' or (outcome == 'force_reuse' and forced_at):
            live.update(start_key='replacement', image='unrelated')
        elif outcome in {'delayed', 'exiting_unknown'} and forced_at and now[0] - forced_at[0] >= .2:
            live['alive'] = False
    monkeypatch.setattr(module, '_platform_name', lambda: platform)
    monkeypatch.setattr(module, '_windows_pid_query', query)
    monkeypatch.setattr(module, 'read_process_start_key', lambda pid: (query(pid) or {}).get('start_key', ''))
    monkeypatch.setattr(module, 'read_process_command', lambda pid: (query(pid) or {}).get('image', ''))
    monkeypatch.setattr(module.os, 'kill', kill)
    monkeypatch.setattr(module.os, 'getpgid', lambda pid: pid, raising=False)
    monkeypatch.setattr(module.os, 'killpg', kill, raising=False)
    monkeypatch.setattr(module.subprocess, 'run', taskkill)
    monkeypatch.setattr(module.time, 'monotonic', lambda: now[0])
    mgr.sleep = sleep
    starts = []
    monkeypatch.setattr(mgr, '_run_start', lambda generation: starts.append(generation))
    if outcome in {
        'unknown', 'unknown_escalation', 'unknown_after_force', 'denied',
        'stays_alive', 'missing_birth', 'missing_live_birth', 'missing_command', 'command_mismatch',
    }:
        with pytest.raises(LocalModelError) as error:
            getattr(mgr, operation)()
        assert error.value.code == 'stop_failed'
        assert mgr._stopping and mgr._stop_error and not starts
        assert mgr._state()['managed']['process']['pid'] == 424242
        assert now[0] <= 10.1
        with pytest.raises(LocalModelError):
            with mgr.request_scope('local:managed/qwen-test'):
                pytest.fail('failed stop admitted a request')
        with pytest.raises(LocalModelError) as busy:
            mgr.start()
        assert busy.value.code == 'busy'
        if outcome in {'unknown', 'missing_birth', 'missing_live_birth', 'missing_command', 'command_mismatch'}:
            assert calls == []
        if outcome == 'unknown_escalation':
            assert calls == [module._SIGTERM]
        outcome = 'grace_exit'
        live['alive'] = False
        mgr.stop()
        assert mgr._state()['managed']['process'] is None
        assert not mgr._stopping
    else:
        getattr(mgr, operation)()
        assert len(starts) == (1 if operation == 'restart' else 0)
        assert mgr._state()['managed']['process'] is None
        assert not mgr._stopping
        if outcome in {'missing', 'birth_mismatch'}:
            assert calls == []
        else:
            assert calls == ([module._SIGTERM] if outcome.startswith('grace_') else [module._SIGTERM, module._SIGKILL])
        if outcome in {'delayed', 'exiting_unknown'}:
            assert forced_at[0] >= 5.0
            assert now[0] >= forced_at[0] + .2


@pytest.mark.parametrize('error, expected', [(87, 'gone'), (5, 'unavailable'), (0, 'unavailable')])
def test_adopted_windows_open_failure_distinguishes_absence(monkeypatch, error, expected):
    import ctypes
    import harness.local_model_manager as module
    kernel = SimpleNamespace(OpenProcess=lambda *args: 0)
    monkeypatch.setattr(module, '_platform_name', lambda: 'nt')
    monkeypatch.setattr(ctypes, 'WinDLL', lambda *a, **k: kernel, raising=False)
    monkeypatch.setattr(ctypes, 'get_last_error', lambda: error, raising=False)
    assert module._adopted_process_state(424242, {'start_key': 'original'}) == expected
