import io
import json
import urllib.request
import urllib.error

from pmharness.drivers.openai_compat import OpenAICompatDriver
import pmharness.drivers.retry



def test_openai_driver_chat_stream_no_retry_after_delta(monkeypatch):
    driver = OpenAICompatDriver(
        name="test-driver",
        model="gpt-4o",
        base_url="https://api.openai.com/v1",
        api_key_env="OPENAI_API_KEY",
    )
    driver._key = lambda: "fake-key"

    orig_with_retry = pmharness.drivers.retry.with_retry
    def mock_with_retry(fn, **kwargs):
        kwargs["sleep"] = lambda x: None
        return orig_with_retry(fn, **kwargs)
    monkeypatch.setattr(pmharness.drivers.retry, "with_retry", mock_with_retry)

    calls_to_urlopen = 0

    class FailingStreamResponse:
        def __init__(self):
            self.lines = [
                b"data: " + json.dumps({
                    "choices": [{
                        "delta": {
                            "content": "Hello"
                        }
                    }]
                }).encode("utf-8") + b"\n"
            ]
            self.idx = 0

        def __iter__(self):
            return self

        def __next__(self):
            if self.idx < len(self.lines):
                val = self.lines[self.idx]
                self.idx += 1
                return val
            err_fp = io.BytesIO(b"Overloaded")
            raise urllib.error.HTTPError("url", 503, "Service Unavailable", {}, err_fp)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    def mock_urlopen(req, timeout=None):
        nonlocal calls_to_urlopen
        calls_to_urlopen += 1
        return FailingStreamResponse()

    monkeypatch.setattr(urllib.request, "urlopen", mock_urlopen)

    deltas = []
    def on_delta(d):
        deltas.append(d)

    resp = driver.chat_stream(
        messages=[{"role": "user", "content": "hi"}],
        on_delta=on_delta
    )

    assert calls_to_urlopen == 1
    assert deltas == ["Hello"]
    assert resp.text == "Hello"
    assert resp.error is not None
    assert "HTTP 503" in resp.error
    assert resp.meta.get("retry_attempts") == 1
    assert resp.meta.get("stream_started") is True


def test_pool_rotate_backoff_honors_retry_after_and_classifier():
    driver = OpenAICompatDriver(
        name="test-driver",
        model="gpt-4o",
        base_url="https://api.openai.com/v1",
        api_key_env="OPENAI_API_KEY",
    )
    sleeps = []
    driver._pool_rotate_backoff(
        429,
        "rate limited; retry-after: 3",
        sleep=sleeps.append,
    )
    assert sleeps == [3.0]

    sleeps.clear()
    driver._pool_rotate_backoff(401, "invalid api key", sleep=sleeps.append)
    assert sleeps == [0.25]
