"""Canonical result semantics survive history and provider projection."""
import json

import pytest

from harness.config import HarnessConfig
from harness.conversation import ConversationalSession
from harness.pilot import PilotAction
from pmharness.drivers.anthropic import AnthropicDriver
from pmharness.drivers.base import chat_completions_messages


@pytest.mark.parametrize('content,ok,status,is_error', [
    ('permission refused', False, 'error', True),
    ('unspecified outcome', None, None, None),
    ('{"is_error":true}', True, 'error', True),
    ('plain output', True, 'ok', False),
    ('{"status":"failed","output":"oops"}', True, 'failed', True),
    ('{"status":"completed"}', True, 'completed', False),
    ('{"status":"unknown"}', True, 'unknown', None),
    ('{"status":"running"}', True, 'running', None),
    ('{"status":"future-state"}', True, 'future-state', None),
])
def test_result_status_survives_projection(tmp_path, content, ok, status, is_error):
    session = ConversationalSession(HarnessConfig(driver='stub-oracle-v2', state_dir=str(tmp_path)))
    session._history = [{'role': 'system', 'content': 'sys'}, {
        'role': 'assistant', 'content': '', 'tool_calls': [{
            'id': 'call', 'type': 'function',
            'function': {'name': 'run_command', 'arguments': '{}'},
        }],
    }]
    action = PilotAction(kind='run_command', tool_call_id='call')
    session._append_action_result(action, 'call', content, True, ok=ok, force_inline=True)
    message = session._history[-1]
    expected_history_content = content
    if is_error is True:
        expected_history_content += (
            '\n\nHost guidance: This tool call failed. Describe this check as failed or '
            'unverified, preserve any later recovery separately, and infer no cause '
            'beyond the diagnostic above.'
        )
    assert message['content'] == expected_history_content
    assert message.get('status') == status
    assert message.get('is_error') is is_error
    if is_error is None:
        assert 'is_error' not in message
    outbound = session._messages_for_provider()
    driver = AnthropicDriver(name='test', model='test', base_url='https://unused', api_key_env='UNUSED')
    block = driver._build_body(outbound, None, None)['messages'][-1]['content'][0]
    expected_content = expected_history_content if is_error is not True else json.dumps({
        'output': expected_history_content, 'status': status, 'is_error': is_error,
    })
    assert block['content'] == expected_content
    assert block.get('is_error') is is_error
    if is_error is None:
        assert 'is_error' not in block
    projected = chat_completions_messages(outbound)[-1]
    assert projected == {'role': 'tool', 'tool_call_id': 'call', 'content': expected_content}
    assert message.get('status') == status  # projection never mutates canonical history
    assert json.loads(json.dumps(message)) == message
