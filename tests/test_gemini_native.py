import io
import json
import urllib.request
import pytest

from pmharness.drivers.gemini import GeminiDriver
import pmharness.drivers.retry
from pmharness import registry



@pytest.fixture(autouse=True)
def mock_retry_sleep(monkeypatch):
    orig_with_retry = pmharness.drivers.retry.with_retry
    def mock_with_retry(fn, **kwargs):
        kwargs["sleep"] = lambda x: None
        return orig_with_retry(fn, **kwargs)
    monkeypatch.setattr(pmharness.drivers.retry, "with_retry", mock_with_retry)



def test_gemini_chat_tools_and_system(monkeypatch):
    driver = GeminiDriver(
        name="gemini-3.5-flash",
        model="gemini-3.5-flash",
        api_key_env="GEMINI_API_KEY"
    )
    driver._key = lambda: "fake-gemini-key"

    captured_reqs = []

    def mock_urlopen(req, timeout=None):
        captured_reqs.append(req)
        resp_data = {
            "candidates": [
                {
                    "content": {
                        "parts": [{"text": "Hello, here to assist."}],
                        "role": "model"
                    },
                    "finishReason": "STOP"
                }
            ],
            "usageMetadata": {
                "promptTokenCount": 150,
                "candidatesTokenCount": 50
            }
        }
        res_fp = io.BytesIO(json.dumps(resp_data).encode("utf-8"))
        class FakeResponse:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                pass
            def read(self):
                return res_fp.read()
        return FakeResponse()

    monkeypatch.setattr(urllib.request, "urlopen", mock_urlopen)

    tools_schema = [
        {
            "type": "function",
            "function": {
                "name": "read_file",
                "description": "Read file contents",
                "parameters": {
                    "$schema": "some-schema",
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "path": {"type": "string"}
                    },
                    "required": ["path"]
                }
            }
        }
    ]

    messages = [{"role": "user", "content": "hello"}]
    resp = driver.chat(messages, tools=tools_schema, system="my gemini system prompt")

    assert len(captured_reqs) == 1
    req = captured_reqs[0]

    # The key travels in a header, never the URL.
    assert ":generateContent" in req.full_url
    assert "key=" not in req.full_url
    assert req.get_header("X-goog-api-key") == "fake-gemini-key"

    # Verify body
    body_data = json.loads(req.data.decode("utf-8"))
    
    # Assert systemInstruction shape
    assert body_data["systemInstruction"] == {
        "parts": [{"text": "my gemini system prompt"}]
    }

    # Assert tools conversion schema shape {name, description, parameters}
    assert len(body_data["tools"]) == 1
    t = body_data["tools"][0]
    assert len(t["function_declarations"]) == 1
    fd = t["function_declarations"][0]
    assert fd["name"] == "read_file"
    assert fd["description"] == "Read file contents"
    assert "$schema" not in fd["parameters"]
    assert "additionalProperties" not in fd["parameters"]
    assert fd["parameters"]["type"] == "object"

    # Assert tool_config mode AUTO
    assert body_data["tool_config"] == {
        "function_calling_config": {"mode": "AUTO"}
    }

    # Assert usage metadata
    assert resp.tokens_in == 150
    assert resp.tokens_out == 50



def test_registry_build_gemini():
    # Build using reach='native' from catalog entry
    driver = registry.build("gemini-3.5-flash", reach="native")
    assert isinstance(driver, GeminiDriver)
    assert driver.name == "gemini-3.5-flash"
    assert driver.model == "gemini-3.5-flash"
    assert driver.base_url == "https://generativelanguage.googleapis.com/v1beta"
    assert driver.api_key_env == "GEMINI_API_KEY"
