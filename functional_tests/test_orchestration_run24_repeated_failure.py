#!/usr/bin/env python3
# test_orchestration_run24_repeated_failure.py
"""
Functional test for a failure that repeats in a turn, and the revision that asks for it again.
Version: 1.0.221
Implemented in: 1.0.221

Run 24 (build 1.0.217), ARMY-10 turn 2: one table read stopped on the same engine error on all
four attempts. The bridge reported it as ``result_invalid`` with no facts; the loop retried the
plan unchanged, then asked the planner twice, and both revisions asked for the same read again.
The server renamed the step each time (``_v3``, then ``_v3_v4``), and the only check that
compares a revision with what failed covered a missing column, so both were run. TRE-14 turn 2
failed three times on the same defect; its third attempt read the same table with another row
expression.

This test ensures that:
- the planner's revision is shown, on a failed step, that the same request failed the same way
  before in the turn (``failed_the_same_way``), with the attempts, step IDs and the signature's
  parts, beside the engine's observation (operation, table, stage, code, column);
- a revision whose step asks for what failed twice the same way is refused
  (``failed_request_repeated``), whatever the step or the steps it reads are called;
- a revision that changes the request is admitted, and the first failure of a signature is not
  a repeat;
- the signature holds no value that differs between two identical requests, and tells two
  tables apart;
- failures that are decided by their own rule are not counted: a step that only waited on a
  failed one, a provider's passing condition, an answer's check and a calculation's program;
- the route reads the turn's earlier attempts by following each attempt to the one it followed,
  and stops at one it cannot read;
- replayed on ARMY-10 turn 2's and TRE-14 turn 2's saved attempts (scrubbed fixture), attempt 3
  of ARMY-10 is refused as a repeat and the planner is shown the table and the operation.
"""

import importlib
import json
import os
import sys
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.app_stubs import APP_ROOT  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

from test_orchestration_harness_routes import modules  # noqa: E402,F401 (fixture)

FIXTURE = Path(__file__).resolve().parent / 'fixtures' / 'orchestration_run24_repeated_failure_saved_attempts.json'
SAVED = json.loads(FIXTURE.read_text(encoding='utf-8'))


def _module(name):
    return importlib.import_module(name)


def _attempts(case):
    return deepcopy(SAVED[case])


def _kept(attempt):
    return {row['step_id'] for row in attempt['steps'] if row['status'] == 'completed'}


def _plan_step(attempt, step_id):
    return next(step for step in attempt['plan']['steps'] if step['step_id'] == step_id)


def _engine_fault(monkeypatch, step, column='t46'):
    """The failure the bridge now records for the run 24 defect, made by the real bridge."""
    native = _module('functions_orchestration_native_results')
    monkeypatch.setattr(native, 'log_event', lambda *_args, **_kwargs: None)
    error = native.EngineFaultError({
        'status': 'failed', 'failure_code': 'output_value_not_json', 'failure_stage': 'commit',
        'failure_column': column,
    })
    context = SimpleNamespace(run_id='run-x', conversation_id='conversation-x', turn_ledger=None)
    result = native._failure(step, error, 'retention', context)
    return result['failure'], result['observation']


def _as_this_build_records_them(monkeypatch, attempts):
    """The saved attempts, with each failed table step's row as this build records it."""
    for attempt in attempts:
        for row in attempt['steps']:
            if row['status'] == 'failed' and row['capability_id'] == 'tabular_analyze':
                failure, observation = _engine_fault(monkeypatch, _plan_step(attempt, row['step_id']))
                row['failure'], row['observation'] = failure, observation
    return attempts


def _revision(attempts, number):
    """The planner's revision of attempt ``number`` (1-based), with the turn's earlier attempts."""
    successor = _module('functions_orchestration_plan_successor')
    current = attempts[number - 1]
    earlier = [(attempt['plan'], attempt['steps']) for attempt in attempts[:number - 1]]
    return successor.PlanRevision(
        {'plan': current['plan'], 'attempt_index': current['attempt_index']},
        current['steps'], _kept(current), earlier=earlier,
    )


def _failed_entry(revision, step_id):
    return next(item for item in revision.context()['failed_steps'] if item['step_id'] == step_id)


def _check_refuses_as_repeat(revision, plan):
    schema = _module('functions_orchestration_schema')
    successor = _module('functions_orchestration_plan_successor')
    with pytest.raises(schema.PlanValidationError) as refused:
        revision.check(deepcopy(plan))
    assert refused.value.rule == successor.FAILED_REQUEST_REPEATED, refused.value.feedback
    return refused.value.feedback['steps_that_repeat_a_failed_request']


def _repeats(revision, plan):
    return revision.repeated_requests(revision.finish(deepcopy(plan)))


# Replay on the saved attempts -----------------------------------------------------------


def test_army10_turn2_attempt3_is_refused_as_a_repeat_on_the_saved_rows():
    attempts = _attempts('ARMY-10 t2')
    # Before attempt 2 nothing has failed twice: the unchanged retry was not a revision.
    first = _revision(attempts, 1)
    assert 'failed_the_same_way' not in _failed_entry(first, 'step1')
    assert _repeats(first, attempts[2]['plan']) == []
    # The revision of attempt 2: the table read failed twice the same way.
    revision = _revision(attempts, 2)
    same = _failed_entry(revision, 'step1')['failed_the_same_way']
    assert same['times'] == 2 and same['attempts'] == [1, 2] and same['step_ids'] == ['step1', 'step1']
    assert same['capability_id'] == 'tabular_analyze'
    # Attempt 3's saved plan asks for the same read under the server's new name.
    [again] = _check_refuses_as_repeat(revision, attempts[2]['plan'])
    assert again['step_id'] == 'step1_v3' and again['same_request_as'] == ['step1'] and again['times'] == 2
    # Attempt 4's saved plan is refused the same way after three failures.
    [again] = _check_refuses_as_repeat(_revision(attempts, 3), attempts[3]['plan'])
    assert again['step_id'] == 'step1_v3_v4' and again['times'] == 3


def test_army10_turn2_planner_is_shown_the_table_and_operation(monkeypatch):
    attempts = _as_this_build_records_them(monkeypatch, _attempts('ARMY-10 t2'))
    revision = _revision(attempts, 2)
    failed = _failed_entry(revision, 'step1')
    assert failed['failure']['code'] == 'engine_fault'
    assert failed['failure']['execution_code'] == 'output_value_not_json'
    assert failed['observation'] == {
        'code': 'engine_fault', 'engine_code': 'output_value_not_json', 'stage': 'commit',
        'operation': 'query', 'document_ids': ['doc-10'], 'column': 't46',
    }
    assert failed['failed_the_same_way']['times'] == 2
    assert failed['failed_the_same_way']['execution_code'] == 'output_value_not_json'
    [again] = _check_refuses_as_repeat(revision, attempts[2]['plan'])
    assert again['step_id'] == 'step1_v3' and again['code'] == 'engine_fault'
    # The four tables read the same way and completed are kept, not compared.
    assert {'step4', 'step5', 'step6', 'step7', 'step3'} <= revision.kept


def test_tre14_turn2_changed_read_is_admitted_and_shown_the_repeat(monkeypatch):
    attempts = _as_this_build_records_them(monkeypatch, _attempts('TRE-14 t2'))
    revision = _revision(attempts, 2)
    failed = _failed_entry(revision, 'step11')
    assert failed['failed_the_same_way']['times'] == 2
    assert failed['observation']['document_ids'] == ['doc-11'] and failed['observation']['operation'] == 'query'
    # Attempt 3 read the same table with another row expression: another request, admitted
    # by this rule. On the same table it stopped the same way: the third failure of the signature.
    assert _repeats(revision, attempts[2]['plan']) == []
    third = _revision(attempts, 3)
    assert _failed_entry(third, 'step11_v3')['failed_the_same_way']['times'] == 3
    # Attempt 4 left that read out and completed: admitted.
    assert _repeats(third, attempts[3]['plan']) == []
    # Asking again for attempt 3's read is refused.
    again_plan = deepcopy(attempts[3]['plan'])
    again_plan['steps'].append(deepcopy(_plan_step(attempts[2], 'step11_v3')))
    [again] = _repeats(third, again_plan)
    assert again['same_request_as'] == ['step11_v3']


# The rule itself ----------------------------------------------------------------------


def _row(step_id, failure, capability_id='tabular_analyze', observation=None):
    row = {'step_id': step_id, 'capability_id': capability_id, 'status': 'failed', 'failure': failure}
    if observation:
        row['observation'] = observation
    return row


def _read(step_id, document='doc-a', expression='index == index'):
    return {
        'step_id': step_id, 'capability_id': 'tabular_analyze', 'enabled': True, 'depends_on': [],
        'arguments': {'native_operation': 'query', 'document_ids': [document], 'query_expression': expression},
        'inputs': {}, 'outputs': [],
    }


def _answer(step_id, reads):
    return {
        'step_id': step_id, 'capability_id': 'compose', 'enabled': True, 'depends_on': [reads],
        'arguments': {}, 'inputs': {'rows': {'binding': {'step_id': reads, 'output_name': 'records'}}},
        'outputs': [],
    }


def test_the_signature_is_the_same_for_one_request_and_differs_by_table(monkeypatch):
    failures = _module('functions_orchestration_failures')
    one, _ = _engine_fault(monkeypatch, _read('first', 'doc-a'))
    renamed, _ = _engine_fault(monkeypatch, _read('first_v3', 'doc-a'))
    other, _ = _engine_fault(monkeypatch, _read('first', 'doc-b'))
    signature = failures.counted_failure_signature(_row('first', one))
    assert signature == failures.counted_failure_signature(_row('first_v3_v4', renamed))
    assert signature != failures.counted_failure_signature(_row('first', other))
    # No step ID, run, time or message is part of it.
    assert all(part not in ('first', 'run-x') for part in signature)


@pytest.mark.parametrize('failure', [
    {'code': 'dependency_unavailable'},
    {'code': 'provider_timeout'},
    {'code': 'answer_states_gap'},
    {'code': 'completeness_incomplete'},
    {'code': 'result_invalid', 'calculation_cause': 'calculation_program_invalid'},
])
def test_failures_decided_by_their_own_rule_are_not_counted(failure):
    failures = _module('functions_orchestration_failures')
    assert failures.counted_failure_signature(_row('s', failure)) is None


def test_a_renamed_upstream_step_does_not_hide_a_repeated_request():
    successor = _module('functions_orchestration_plan_successor')
    failure = {'code': 'step_failed'}
    attempt = {'steps': [_read('read'), _answer('answer', 'read')]}
    rows = [{'step_id': 'read', 'capability_id': 'tabular_analyze', 'status': 'completed'},
            _row('answer', failure, 'compose')]
    revision = successor.PlanRevision(
        {'plan': attempt, 'attempt_index': 2}, rows, set(), earlier=[(attempt, deepcopy(rows))],
    )
    renamed = {'steps': [_read('read_v3'), _answer('answer_v3', 'read_v3')]}
    [again] = revision.repeated_requests(renamed)
    assert again['step_id'] == 'answer_v3' and again['same_request_as'] == ['answer']
    # Reading another table is another request.
    changed = {'steps': [_read('read_v3', 'doc-b'), _answer('answer_v3', 'read_v3')]}
    assert revision.repeated_requests(changed) == []


def test_every_failure_kind_counts_once_it_repeats():
    """The rule is not a list of codes: any failure it counts repeats on its second time."""
    failures = _module('functions_orchestration_failures')
    schema = _module('functions_orchestration_schema')
    excluded = failures.SIGNATURE_COMPARED_ON_THE_STEP | {'dependency_unavailable'}
    for code in schema.FAILURE_MESSAGES:
        failure = {'code': code}
        if code in excluded or failures.failure_is_transient(failure):
            assert failures.counted_failure_signature(_row('s', failure)) is None, code
        else:
            assert failures.counted_failure_signature(_row('s', failure)) is not None, code


# The route reads the turn's earlier attempts --------------------------------------------


def test_the_route_follows_the_turn_back_and_stops_where_it_cannot_read(modules, monkeypatch):
    route = modules.route
    runs = {
        'a1': {'id': 'a1', 'turn_id': 't', 'plan': {'steps': ['p1']}, 'retry_of_run_id': None},
        'a2': {'id': 'a2', 'turn_id': 't', 'plan': {'steps': ['p2']}, 'retry_of_run_id': 'a1'},
        'other': {'id': 'other', 'turn_id': 'u', 'plan': {}, 'retry_of_run_id': None},
    }
    monkeypatch.setattr(route, 'get_orchestration_run', lambda run_id, *args, **kwargs: dict(runs[run_id]))
    monkeypatch.setattr(route, 'revision_basis', lambda record: ([{'step_id': record['id']}], set()))
    record = {'id': 'a3', 'turn_id': 't', 'conversation_id': 'c', 'retry_of_run_id': 'a2'}
    earlier = route._earlier_attempts(record, 'owner', 3)
    assert earlier == [({'steps': ['p1']}, [{'step_id': 'a1'}]), ({'steps': ['p2']}, [{'step_id': 'a2'}])]
    # No further back than the turn's rounds.
    assert len(route._earlier_attempts(record, 'owner', 0)) == 1
    # Another turn's attempt, or one that cannot be read, ends the history.
    assert route._earlier_attempts({**record, 'retry_of_run_id': 'other'}, 'owner', 3) == []

    def unreadable(run_id, *args, **kwargs):
        if run_id == 'a1':
            raise RuntimeError('The run could not be read.')
        return dict(runs[run_id])

    monkeypatch.setattr(route, 'get_orchestration_run', unreadable)
    assert route._earlier_attempts(record, 'owner', 3) == [({'steps': ['p2']}, [{'step_id': 'a2'}])]


if __name__ == '__main__':
    sys.exit(pytest.main([__file__, '-q']))
