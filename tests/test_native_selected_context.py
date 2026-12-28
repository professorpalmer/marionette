"""Explicit owned request projection through native registration and API."""
import json
from types import SimpleNamespace

import pytest

pytest.importorskip('harness.job_readmodel', reason='requires companion PR2 metadata reader')

from harness.api.job_readmodel import get_local_metadata_detail
from harness.command_jobs import _register_standalone_command
from harness.job_readmodel import ActiveContext, KnownSources, MetadataReader
from test_local_job_metadata import Runner, ctx
from test_native_operator_metadata import NoTraversal


def selected(runner, jid, **kwargs):
    index = runner.local_metadata_handle()
    return index.read_selected(ctx(), index.ref(jid), lane='children', **kwargs)



def test_owned_provider_request_api_and_background_privacy(tmp_path):
    runner = Runner(tmp_path)
    runner._register_local_job('local-request', 'Explain the code.\nSelected text', model='actual-model', engine='native', skip_routing_preview=True)
    index = runner.local_metadata_handle()
    reader = MetadataReader(lambda: ActiveContext('A', '/repo', 'generation'), KnownSources(()), index)
    query = {k: [v] for k, v in dict(ctx(), job_id='local-request', incarnation=index.incarnation, lane='children', include_context='true').items()}
    status, result = get_local_metadata_detail(query, reader)
    assert status == 200
    assert result['selected_context']['request']['text'] == 'Explain the code.\nSelected text'
    assert result['summary']['display']['model'] == 'native/actual-model'
    for lane in ('active', 'history'):
        page = json.dumps(index.read_page(ctx(), lane=lane))
        assert 'Selected text' not in page  # Only the title, never the body.
    assert 'selected_context' not in selected(runner, 'local-request')
    for value in ('false', '1', '', 'TRUE'):
        assert get_local_metadata_detail(dict(query, include_context=[value]), reader)[0] == 400



def test_selected_command_retains_writer_redaction_and_never_reads_payloads(tmp_path):
    runner = Runner(tmp_path)
    command = 'printf ok # token=' + 'synthetic-fixture-value'
    row = _register_standalone_command(runner, SimpleNamespace(command=command), 'selected-redacted')
    result = selected(runner, row['id'], include_context=True)
    assert 'synthetic-fixture-value' not in result['selected_context']['request']['text']
    assert 'REDACTED' in result['selected_context']['request']['text']
    runner._local_jobs[row['id']]['provider_payload'] = NoTraversal(secret='hidden')
    assert selected(runner, row['id'], include_context=True)['selected_context'] == result['selected_context']
