from dataclasses import replace
from threading import RLock
from types import SimpleNamespace

from harness.goal_mode import (
    GoalVerdict, maybe_enqueue_session_goal_continuation,
    maybe_inject_goal_continue,
    stash_turn_swarm_facts,
)
from harness.swarm_run_facts import CriterionFact, evaluate_acceptance_criteria, NOT_VERIFIED
from harness.conversation import ConversationalSession
from harness.prompt_queue import PromptQueueMixin
from harness.session_goal import SessionGoal
from harness.send_loop_phases import drain_idle_turn
from test_goal_mode import _facts
from test_post_swarm_synthesis import (
    _SequencePilot, _pilot_envelope, _run_post_swarm_turn,
    _fake_execute_turn_actions,
)


def evaluated(status=None, evidence='tests/test_goal_mode.py:40', job='job_test'):
    rows = [] if status is None else [{
        'type': 'verification', 'execution_ref': {'job_id': job},
        'acceptance_criteria': [{'criterion': 'tests pass', 'status': status, 'evidence': evidence}],
    }]
    return _facts(*evaluate_acceptance_criteria(['tests pass'], rows, 'job_test'))



def test_real_failure_control_reaches_provider_system(monkeypatch):
    def execute(session, **kwargs):
        result = yield from _fake_execute_turn_actions(session, **kwargs)
        stash_turn_swarm_facts(session, evaluated('failed'))
        return result
    pilot = _SequencePilot([
        _pilot_envelope(actions=[{'kind': 'run_swarm', 'goal': 'check tests'}]),
        _pilot_envelope(say='A test failed.'),
        _pilot_envelope(say='The failed test still needs correction.'),
        _pilot_envelope(say='Unnecessary retry.'),
    ])
    session, events = _run_post_swarm_turn(monkeypatch, pilot, execute_actions=execute)
    assert len(pilot.calls) == 3
    assert '[goal-mode]' in pilot.calls[2]['kwargs']['system']
    assert all(m['role'] != 'user' for m in session._history if '[goal-mode]' in str(m.get('content', '')))
    assert events[-1].kind == 'assistant_done'



def test_sticky_goal_cannot_repeat_inner_correction():
    enqueued = []
    session = SimpleNamespace(
        _history=[], _turn_swarm_facts=[evaluated('failed')],
        config=SimpleNamespace(goal_auto_continue=True),
        _session_goal=SessionGoal().set('Fix tests'),
        enqueue_goal_continuation=lambda: enqueued.append(1),
    )
    assert maybe_inject_goal_continue(session, iters=0, cap=2)
    assessment = maybe_enqueue_session_goal_continuation(session, gate_blocks_idle=False)
    assert assessment.verdict == GoalVerdict.BLOCKED
    assert not enqueued


def test_queued_goal_control_keeps_system_authorship(tmp_path):
    class Session(PromptQueueMixin):
        pass
    session = Session()
    session._prompt_queue = []
    session._prompt_queue_lock = RLock()
    session.state_dir = str(tmp_path)
    session.bind_prompt_queue(str(tmp_path), 'goal-test')
    session._session_goal = SessionGoal().set('Fix tests')
    session._persist_session_goal = lambda: None
    session._history = [{'role': 'assistant', 'content': 'Checking.'}]
    session.drain_steer = lambda: []
    session.config = SimpleNamespace(driver='stub')
    session._goal_mode_corrected = {'tests pass'}
    ConversationalSession.enqueue_goal_continuation(session)
    assert session.list_prompts()[0].get('source') == 'goal_mode'
    session._load_prompt_queue()
    events = list(drain_idle_turn(session, user_message='Fix tests', step=0, swarms=0,
                                  turn_prose=[], turn_findings=[]))
    assert not any(event.kind == 'queued_prompt' for event in events)
    assert session._history[-1]['role'] == 'system'
    assert session._goal_mode_corrected == {'tests pass'}


def test_mixed_gap_and_failure_nudge_targets_only_failure():
    session = SimpleNamespace(_history=[], _turn_swarm_facts=[replace(
        evaluated('failed'), criteria=evaluated('failed').criteria + (
            CriterionFact('qualitative audit summary', NOT_VERIFIED, 'no matching citation'),
        ),
    )])
    assert maybe_inject_goal_continue(session, iters=0, cap=2)
    assert 'tests pass' in session._history[-1]['content']
    assert 'qualitative audit summary' not in session._history[-1]['content']
