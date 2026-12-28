"""OpenCode Go and Zen serve Gemini only on Google generateContent.

Marionette sent ``gemini-4-argon-contributor`` (Go) and every Zen ``gemini-*``
to chat/completions, and the relay answered 400 ``ModelProtocolUnsupported``.
Go ``claude-haiku-5-5`` also went to chat/completions. Go serves it on
Anthropic messages.
"""
from __future__ import annotations

import json
from unittest.mock import patch


from harness import opencode_go



def test_relay_request_carries_session_and_key_header(monkeypatch):
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "go-key")
    monkeypatch.setattr("harness.credential_pool.resolve_entry_for_env", lambda env: None)
    d = opencode_go.build_driver(spec="opencode-go:gemini-4-argon-contributor",
                                 model="gemini-4-argon-contributor",
                                 api_key_env=opencode_go.API_KEY_ENV, max_tokens=None)
    captured = []

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return json.dumps({"candidates": [{"content": {"parts": [{"text": "ok"}]},
                                               "finishReason": "STOP"}]}).encode()

    def fake_urlopen(req, timeout=None):
        captured.append(req)
        return _Resp()

    with patch("urllib.request.urlopen", side_effect=fake_urlopen):
        resp = d.chat([{"role": "user", "content": "hi"}], session_id="sess-1")
    assert resp.text == "ok"
    req = captured[0]
    assert req.full_url == ("https://opencode.ai/inference/go/google/v1beta/models/"
                            "gemini-4-argon-contributor:generateContent")
    assert req.get_header("X-goog-api-key") == "go-key"
    assert req.get_header("X-opencode-session")
    assert req.get_header("User-agent") == "Marionette"
