"""Authenticated, bounded client for the currently attached Electron shell."""
from __future__ import annotations

import http.client
import json
import os
import re
import stat
import threading
import urllib.error
import urllib.request
from collections import OrderedDict
from typing import Optional, Tuple

from .text_clean import replace_lone_surrogates

_endpoint: Optional[Tuple[int, str]] = None
MAX_RESPONSE_BYTES = 262144
_screenshots = OrderedDict()
_screenshots_lock = threading.Lock()


def _image_identity(path):
    if not isinstance(path, str) or not os.path.isabs(path) or os.path.islink(path):
        return None
    try:
        info = os.stat(path)
    except OSError:
        return None
    if not stat.S_ISREG(info.st_mode):
        return None
    return (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size)


def _remember_screenshot(session_id, result):
    if not isinstance(result, dict):
        return
    image = result.get("state", result)
    path = image.get("screenshot_path") if isinstance(image, dict) else None
    identity = _image_identity(path)
    if identity is None:
        return
    with _screenshots_lock:
        files = _screenshots.setdefault(session_id, OrderedDict())
        files[os.path.realpath(path)] = identity
        while len(files) > 8:
            files.popitem(last=False)
        _screenshots.move_to_end(session_id)
        while len(_screenshots) > 128:
            _screenshots.popitem(last=False)


def can_view_screenshot(session_id, path):
    """An exact, unchanged file returned by this session's trusted desktop."""
    identity = _image_identity(path)
    if identity is None:
        return False
    with _screenshots_lock:
        return _screenshots.get(session_id, {}).get(os.path.realpath(path)) == identity


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def configure(port: int, token: str) -> None:
    """Registered by Electron main after spawn OR authenticated backend reuse."""
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("invalid desktop browser port")
    if not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{64}", token):
        raise ValueError("invalid desktop browser token")
    global _endpoint
    _endpoint = (port, token)
    with _screenshots_lock:
        _screenshots.clear()


def configured() -> bool:
    return _endpoint is not None


def available() -> bool:
    return configured()


def call(session_id: str, action: str, arguments: Optional[dict] = None) -> str:
    """No retries or standalone fallback: a failed action may have executed."""
    endpoint = _endpoint
    if endpoint is None:
        return "desktop browser bridge unavailable"
    if not session_id:
        return "desktop browser requires an active conversation"
    if action == "navigate":
        from .url_safety import is_safe_browser_url
        ok, reason = is_safe_browser_url((arguments or {}).get("url", ""))
        if not ok:
            return "browser navigation blocked: " + reason
    port, token = endpoint
    payload = json.dumps({"session_id": session_id, "action": action, "arguments": arguments or {}}).encode()
    request = urllib.request.Request(
        "http://127.0.0.1:%s/browser" % port, data=payload, method="POST",
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + token},
    )
    try:
        # Never send the local bridge credential through an HTTP proxy.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
        try:
            response = opener.open(request, timeout=17)
        except urllib.error.HTTPError as exc:
            response = exc
        with response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            return "desktop browser bridge failed: response too large"
        body = json.loads(raw.decode("utf-8"))
        if not isinstance(body, dict) or body.get("ok") is not True:
            error = body.get("error", "invalid response") if isinstance(body, dict) else "invalid response"
            return replace_lone_surrogates("desktop browser bridge failed: %s" % error)
        result = body.get("result")
        if action == "screenshot" or (action == "computer" and (arguments or {}).get("operation") in ("snapshot", "click", "type", "keypress", "scroll")):
            _remember_screenshot(session_id, result)
        return replace_lone_surrogates(result) if isinstance(result, str) else json.dumps(result, separators=(",", ":"))
    except (urllib.error.URLError, http.client.HTTPException, ValueError, OSError) as exc:
        return "desktop browser bridge failed: %s. Inspect the page before retrying an action." % exc
