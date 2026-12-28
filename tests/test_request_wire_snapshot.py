"""Capture the actual urllib request produced by real drivers, without network."""
import json

import pytest

from harness.request_snapshot import FrozenRequest
from pmharness.drivers.anthropic import AnthropicDriver
from pmharness.drivers.openai_compat import OpenAICompatDriver
from pmharness.drivers.codex_responses import CodexResponsesDriver


class Captured(BaseException):
    pass


@pytest.mark.parametrize('kind', ['openai', 'anthropic', 'codex'])
@pytest.mark.parametrize('stream', [False, True])
def test_frozen_body_reaches_http_with_fresh_auth(monkeypatch, kind, stream):
    constructors = {
        'openai': lambda: OpenAICompatDriver('test', 'original', 'https://example.invalid/v1', 'TEST_REQUEST_KEY'),
        'anthropic': lambda: AnthropicDriver('test', 'original'),
        'codex': lambda: CodexResponsesDriver('test', 'original', chatgpt_backend=False),
    }
    monkeypatch.setenv('HARNESS_CODEX_REASONING_EFFORT', 'low')
    driver = constructors[kind]()
    token = ['old-token']
    monkeypatch.setattr(type(driver), '_key', lambda self: token[0])
    messages = [{'role': 'user', 'content': 'original-message'}]
    tools = [{'type': 'function', 'function': {'name': 'original_tool', 'parameters': {'type': 'object', 'properties': {}}}}]
    kwargs = {'tools': tools, 'system': 'original-system'}
    method = driver.chat_stream if stream else driver.chat
    request = FrozenRequest.capture(method, messages, kwargs, driver.model)
    assert request.wire_receipt()['wire_status'] == 'absent'
    driver.model = 'changed'
    driver.max_tokens = 7
    if kind == 'openai':
        driver.extra_body['model'] = 'changed-extra'
    messages[0]['content'] = 'changed-message'
    tools[0]['function']['name'] = 'changed_tool'
    token[0] = 'fresh-token'
    monkeypatch.setenv('HARNESS_CODEX_REASONING_EFFORT', 'high')
    captured = []

    def transport(req, **kw):
        captured.append(json.loads(req.data))
        assert 'fresh-token' in str(req.headers)
        raise Captured()

    monkeypatch.setattr('urllib.request.urlopen', transport)
    value, arguments = request.materialize()
    if stream:
        arguments['on_delta'] = lambda text: None
    with pytest.raises(Captured):
        request.method(value, **arguments)
    body = captured[0]
    assert body['model'] == 'original'
    assert body.get('max_tokens', body.get('max_output_tokens')) != 7
    if kind == 'codex':
        assert body['reasoning']['effort'] == 'low'
    assert 'original-message' in json.dumps(body.get('messages', body.get('input')))
    assert 'original_tool' in json.dumps(body['tools'])
    assert 'changed' not in json.dumps(body)
    receipt = request.wire_receipt()
    assert receipt['wire_status'] == 'verified'
    assert receipt['model_status'] == 'frozen_body'
    assert 'original-message' not in json.dumps(receipt)
    assert 'fresh-token' not in json.dumps(receipt)



@pytest.mark.parametrize('stream', [False, True])
def test_managed_frozen_body_and_recovery_keep_request_lease(monkeypatch, stream):
    from contextlib import contextmanager
    from types import SimpleNamespace
    from harness.managed_local_driver import ManagedLocalDriver
    active = []
    endpoint = SimpleNamespace(model='original', base_url='http://localhost:4321/v1')
    class Manager:
        @contextmanager
        def request_scope(self, spec):
            active.append(spec)
            try:
                yield endpoint
            finally:
                active.pop()
    driver = ManagedLocalDriver(manager=Manager(), spec='local:managed/original',
        name='local', model='original', base_url='http://localhost:1234/v1',
        api_key_env='', allow_keyless=True, extra_body={'top_p': .8})
    request = FrozenRequest.capture(driver.chat_stream if stream else driver.chat,
                                   [{'role': 'user', 'content': 'hello'}], {})
    assert request.wire_receipt()['wire_status'] == 'absent'
    driver.extra_body['top_p'] = .1
    driver.model = 'mutated'
    bodies = []
    def transport(req, **kw):
        assert active
        assert req.full_url.startswith(endpoint.base_url)
        bodies.append(json.loads(req.data))
        raise Captured()
    monkeypatch.setattr('urllib.request.urlopen', transport)
    value, kwargs = request.materialize()
    with pytest.raises(Captured):
        request.method(value, **dict(kwargs, **({'on_delta': lambda x: None} if stream else {})))
    assert not active
    assert bodies[0]['model'] == 'original' and bodies[0]['top_p'] == .8
    assert request.wire_receipt()['wire_status'] == 'verified'
    endpoint.base_url = 'http://localhost:5678/v1'
    assert callable(request.recovery_method)
    with pytest.raises(Captured):
        request.recovery_method(value, **kwargs)
    assert not active
    assert request.wire_receipt()['wire_status'] == 'verified'


@pytest.mark.parametrize('kind', ['openai', 'anthropic', 'codex'])
@pytest.mark.parametrize('stream', [False, True])
def test_capture_accepts_the_send_loop_session_id(monkeypatch, kind, stream):
    # The send loop adds session_id when the driver method declares it. The
    # Anthropic body builder rejected it, so every native Anthropic pilot
    # turn failed with "unexpected keyword argument 'session_id'".
    from harness.send_loop_phases import maybe_attach_pilot_session_id

    constructors = {
        'openai': lambda: OpenAICompatDriver('test', 'original', 'https://example.invalid/v1', 'TEST_REQUEST_KEY'),
        'anthropic': lambda: AnthropicDriver('test', 'original'),
        'codex': lambda: CodexResponsesDriver('test', 'original', chatgpt_backend=False),
    }
    driver = constructors[kind]()
    method = driver.chat_stream if stream else driver.chat
    kwargs = {'tools': [], 'system': 'original-system'}
    maybe_attach_pilot_session_id(kwargs, method, 'session-abc')
    assert kwargs.get('session_id') == 'session-abc'
    request = FrozenRequest.capture(method, [{'role': 'user', 'content': 'hi'}], kwargs, driver.model)
    assert request.wire_receipt()['wire_status'] == 'absent'
    assert 'session-abc' not in request.boundary.payload.decode()
