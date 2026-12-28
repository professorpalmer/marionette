import json
from pathlib import Path
from types import SimpleNamespace


from pmharness import analysis_bench_runner as runner, bridge
from pmharness.analysis_bench import ANALYSIS_QUESTIONS, score_analysis

ROOT = Path(__file__).resolve().parents[1]



def answer(q, values):
    return json.dumps({'question_id': q.id, 'answer': values})


def correct(q):
    return {f.name: list(f.expected) if isinstance(f.expected, tuple) else f.expected
            for f in q.facts}



def test_strict_numbers_duplicate_keys_and_unrelated_evidence():
    q = next(q for q in ANALYSIS_QUESTIONS if q.id == 'repair_default')
    for value in (11, 10, 99, True, 1.0, '1', 'not 1', '1 or 99'):
        assert score_analysis(q, answer(q, {'max_repairs': value}))['score'] == 0
    duplicate = '{"question_id":"repair_default","answer":{"max_repairs":99,"max_repairs":1}}'
    assert score_analysis(q, duplicate)['score'] == 0
    assert score_analysis(q, json.dumps({'evidence': 'max_repairs=1'}))['score'] == 0
    assert score_analysis(q, json.dumps([answer(q, {'max_repairs': 1}), 'unknown']))['score'] == 0




def test_runner_scores_full_production_compacted_claim(monkeypatch):
    q = next(q for q in ANALYSIS_QUESTIONS if q.id == 'provider_count')
    claim = json.dumps(json.loads(answer(q, correct(q))), indent=4)
    assert len(claim) > 240
    artifact = bridge._compact_artifact(SimpleNamespace(type='finding', payload={
        'claim': claim, 'evidence': 'harness/providers.py:PROVIDERS'}, confidence=1))
    assert artifact['body'] == claim
    assert len(artifact['headline']) == 240
    monkeypatch.setattr(runner, 'ANALYSIS_QUESTIONS', (q,))
    for key in ('HARNESS_REPO', 'HARNESS_SWARM_ADAPTER', 'HARNESS_ANALYSIS_MODEL'):
        monkeypatch.setenv(key, 'test')
    def execute(intent, **kwargs):
        assert 'question_id' in intent.goal and 'answer fields' in intent.goal
        return SimpleNamespace(artifacts=[artifact, {'type': 'verification', 'body': 'wrong'}], adapter='offline')
    monkeypatch.setattr(bridge, 'execute_intent', execute)
    result = runner.run_analysis_bench('offline', str(ROOT))
    assert result['mean'] == 100 and result['version'] == 2
    artifact['body'] = answer(q, {'count': 99})
    assert runner.run_analysis_bench('offline', str(ROOT))['mean'] == 0
    artifact['body'] = ''
    artifact['headline'] = answer(q, {'count': 16})
    result = runner.run_analysis_bench('offline', str(ROOT))
    assert result['mean'] == 0 and result['hits'] == 0
