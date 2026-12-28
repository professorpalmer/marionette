"""Regression coverage for command recovery truth and batch ownership."""
import json
from unittest.mock import patch

from command_shell_helpers import python_shell_command

import pytest

from harness.command_batches import start_command_batch



@pytest.mark.parametrize('reload_session', [True, False])
def test_product_session_fake_driver_replays_unknown_receipt(tmp_path, reload_session):
    import subprocess
    from harness.config import HarnessConfig
    from harness.conversation import ConversationalSession
    from pmharness.drivers.base import DriverResponse

    command = python_shell_command("from pathlib import Path; Path('effect').open('a').write('x')")
    config = HarnessConfig(driver='stub-oracle-v2', state_dir=str(tmp_path), repo=str(tmp_path))
    session = ConversationalSession(config)
    with patch('harness.command_batches._start_batch_supervisor'):
        first = start_command_batch(session, [command], 'same-action')
    session._checkpoint_command_job_launch(first['child_job_ids'][0])
    subprocess.run(command, shell=True, cwd=tmp_path, check=True)
    session._load_local_jobs()

    class Pilot:
        model = 'stub-oracle-v2'
        supports_streaming = False
        calls = 0
        receipts = []
        outbound = []

        def chat(self, messages, **kwargs):
            self.calls += 1
            if self.calls % 2:
                return DriverResponse(text='', meta={'tool_calls': [{'id': 'same-action', 'type': 'function', 'function': {'name': 'run_command_batch', 'arguments': json.dumps({'commands': [command]})}}]}, tokens_in=1, tokens_out=1, latency_ms=1)
            import copy
            self.outbound.append(copy.deepcopy(messages))
            results = [m for m in messages if m.get('role') == 'tool']
            self.receipts.append(json.JSONDecoder().raw_decode(results[-1]['content'])[0])
            return DriverResponse(text='Observed unknown command outcome.', tokens_in=1, tokens_out=1, latency_ms=1)

        def complete(self, prompt, **kwargs):
            raise AssertionError('Expected native chat')

    pilot = Pilot()
    for _ in range(2):
        if reload_session:
            restored_history = json.loads(json.dumps(session._history))
            session = ConversationalSession(config)
            session._history = restored_history
        session.pilot = pilot
        session._build_visible_tools_schema = lambda: [{'type': 'function', 'function': {'name': 'run_command_batch', 'parameters': {'type': 'object'}}}]
        session._maybe_compact_history = lambda *a, **k: iter(())
        session._submit_housekeeping = lambda *a, **k: None
        events = list(session.send('Observe the same command action.'))
        results = [e.data for e in events if e.kind == 'action_result' and e.data.get('kind') == 'run_command_batch']
        assert results, [(e.kind, e.data) for e in events]
        assert results[-1]['status'] == 'unknown'
        assert results[-1]['recovery_state'] == 'unknown'
        assert results[-1]['terminal_receipt'] is None
        assert results[-1]['child_job_ids'] == first['child_job_ids']
    assert len(pilot.receipts) == 2, (pilot.calls, [(e.kind, e.data) for e in events], session._history)
    assert all(r['status'] == 'unknown' and r['terminal_receipt'] is None for r in pilot.receipts)
    assert (tmp_path / 'effect').read_text() == 'x'
    for messages in pilot.outbound:
        ids = []
        for index, message in enumerate(messages):
            if message.get('role') != 'assistant' or not message.get('tool_calls'):
                continue
            call, = message['tool_calls']
            ids.append(call['id'])
            result = messages[index + 1]
            assert result['role'] == 'tool'
            assert result['tool_call_id'] == call['id']
            receipt = json.JSONDecoder().raw_decode(result['content'])[0]
            assert receipt['action_id'] == 'same-action'
            assert receipt['child_job_ids'] == first['child_job_ids']
            assert receipt['status'] == 'unknown'
        assert len(ids) == len(set(ids))
        from pmharness.drivers.anthropic import AnthropicDriver
        driver = AnthropicDriver(name='test', model='test', base_url='https://unused', api_key_env='UNUSED')
        body = driver._build_body(messages, None, None)
        uses = []
        replies = []
        for row in body['messages']:
            for block in row['content']:
                if block['type'] == 'tool_use':
                    uses.append(block['id'])
                elif block['type'] == 'tool_result':
                    replies.append(block['tool_use_id'])
                    assert json.JSONDecoder().raw_decode(block['content'])[0]['status'] == 'unknown'
                    assert 'is_error' not in block
        assert uses == replies == ids
    assert len(ids) == 2
    assert pilot.outbound[0][1]['tool_calls'][0]['id'] == ids[0]
    # Round-trip the actual canonical history, as session archives do.
    session._history = json.loads(json.dumps(session._history))
    assert session._messages_for_provider() == pilot.outbound[-1]
