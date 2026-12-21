#!/usr/bin/env python3
# test_orchestration_run23_failure_kinds.py
"""
Functional test for failure kinds set at the source, and the same failure never run twice.
Version: 1.0.189
Implemented in: 1.0.189

Run 23 (build 1.0.187) replayed failed attempts that could not pass:

- NASA-09 t2: a preparation asked its traverses table for ``quality_status``; the column is
  ``quality``. The engine's ``column_not_found`` reached the plan as a bare ``result_invalid``.
  The server ran the same plan again, then asked the planner, which was given only that code
  and wrote the same request under new step names; the stall test compared step names, so the
  same plan ran again. Four attempts, no answer.
- NASA-09 t3: every step completed; the answer step was told its chart held no values and
  answered without it, because the calculation matched no rows. The attempt was failed
  ``visual_not_delivered`` and the same plan ran four times (930 seconds).
- TRE-14 t1 and t5: a calculation author's statement named no kind the server checks. It was
  answered, made again, and the step ended revisable, so the same plan ran again first.

This test ensures that:
- every native, merge, inspect and document-merge code has a kind, and a request the same
  inputs refuse again is marked ``repeats_on_retry`` where the failure is made;
- the preparation's refusal names the dataset, the columns asked for that are missing and the
  columns that exist, and the planner's revision is shown them;
- a revision that asks again for the same missing columns is refused before it runs, and a
  plan is refused at planning time when the selection's inspection already shows it;
- attempts are compared by what failed, not by step names;
- a visual a finished answer step did not show is reported, not replayed;
- an unnamed statement is answered once with what each kind names, then stands and goes to
  the planner;
- the saved decisions of NASA-09 and TRE-14 change as the fix document states.
"""

import importlib
import os
import sys
from types import SimpleNamespace

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.app_stubs import APP_ROOT  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

from functions_orchestration_result_contracts import InputBinding  # noqa: E402
from functions_tabular_merge import TabularMergeError, TabularMergeSource, prepare_tabular_source_context  # noqa: E402
from test_orchestration_dependency_runtime import runtime  # noqa: E402,F401 (fixture)

SETTINGS = {
    'enable_chat_orchestration_reactive_loop': True,
    'enable_chat_orchestration_plan_revision': True,
    'chat_orchestration_max_recovery_rounds': 3,
}
# The traverses table's header as run 23 read it (the exercise's synthetic data, names kept).
TRAVERSE_COLUMNS = [
    'traverse_id', 'asset', 'distance_m', 'duration_s', 'mean_current_A', 'quality', 'exercise_label', 'source_rule',
]
# Turn 2's preparation request for that table, as saved.
TURN2_DATASET = {
    'alias': 'traverses', 'document_id': 'doc-traverses',
    'context_columns': ['traverse_id', 'mean_current_A', 'distance_m', 'duration_s', 'quality_status'],
    'key_profiles': [{'name': 'traverse_key', 'columns': ['traverse_id']}],
}


def _module(name):
    return importlib.import_module(name)


def _traverses_csv():
    lines = [','.join(TRAVERSE_COLUMNS)] + [
        f'LT0{index},Luna-1,{100 * index},{60 * index},{1.5 + index / 10},ok,exercise,rule'
        for index in range(1, 5)
    ]
    return ('\n'.join(lines) + '\n').encode('utf-8')


def _prepare_plan(prefix, dataset):
    return {
        'steps': [
            {
                'step_id': f'prepare{prefix}', 'capability_id': 'tabular_analyze', 'role': 'reason',
                'arguments': {
                    'native_operation': 'prepare', 'document_ids': [dataset['document_id']],
                    'question': 'Prepare the traverses.', 'preparation_request': {'datasets': [dataset]},
                },
                'outputs': [],
            },
            {'step_id': f'calculate{prefix}', 'capability_id': 'tabular_analyze', 'role': 'reason', 'outputs': []},
            {'step_id': f'draft{prefix}', 'capability_id': 'compose', 'role': 'reason', 'outputs': []},
        ],
        'deliverables': [],
    }


# The engine and the bridge -------------------------------------------------------------------


def test_the_engine_names_the_missing_columns_and_the_header():
    content = _traverses_csv()
    source = TabularMergeSource('traverses', 'traverses.csv', lambda: content)
    with pytest.raises(TabularMergeError) as error:
        prepare_tabular_source_context(source, TURN2_DATASET)
    assert error.value.code == 'column_not_found'
    assert error.value.details == {'names_not_found': ['quality_status'], 'names_that_exist': TRAVERSE_COLUMNS}


def _bridge_failure(monkeypatch):
    native = _module('functions_orchestration_native_results')
    ledger = _module('functions_orchestration_turn_ledger')
    logged = []
    monkeypatch.setattr(native, 'log_event', lambda message, extra=None, **_kwargs: logged.append((message, extra)))
    error = TabularMergeError('column_not_found', 'unavailable', details={
        'names_not_found': ['quality_status'], 'names_that_exist': list(TRAVERSE_COLUMNS),
        'document_id': 'doc-traverses', 'dataset': 'traverses',
    })
    step = {'step_id': 'prepare', 'capability_id': 'tabular_analyze'}
    context = SimpleNamespace(run_id='run-1', conversation_id='conversation-1', turn_ledger=ledger.TurnLedger())
    return native._failure(step, error, 'execution', context), logged, context


def test_the_bridge_marks_the_refusal_and_keeps_what_the_table_holds(monkeypatch):
    schema = _module('functions_orchestration_schema')
    result, logged, context = _bridge_failure(monkeypatch)
    failure = result['failure']
    assert failure['code'] == 'source_request_mismatch'
    assert failure['native_code'] == 'native_source_request_mismatch'
    assert failure['repeats_on_retry'] is True and failure['execution_code'] == 'column_not_found'
    assert len(failure['subject_sha256']) == 64
    assert schema.failure_repeats_on_retry(failure) is False  # a person may still ask again
    assert result['observation'] == {
        'code': 'request_names_not_found', 'kind': 'column', 'names_not_found': ['quality_status'],
        'names_that_exist': TRAVERSE_COLUMNS, 'document_id': 'doc-traverses', 'dataset': 'traverses',
        'engine_code': 'column_not_found',
    }
    # The saved failure keeps the fields the comparison and the planner read.
    kept = schema.safe_failure(failure)
    assert kept['execution_code'] == 'column_not_found' and kept['subject_sha256'] == failure['subject_sha256']
    assert kept['repeats_on_retry'] is True
    # Counts and closed codes only in the log; the ledger counts the names.
    for _message, extra in logged:
        assert 'quality' not in repr(extra) and 'traverses' not in repr(extra)
    [entry] = [item for item in context.turn_ledger.entries(kind='observation') if item.get('code') == 'request_names_not_found']
    assert entry['count'] == 1


def test_every_native_code_has_a_kind():
    native = _module('functions_orchestration_native_results')
    groups = (
        native.NATIVE_CODES_SAME_REQUEST_FAILS_AGAIN, native.NATIVE_CODES_MAY_PASS,
        native.NATIVE_CODES_DECIDED_ELSEWHERE, {'native_relational_limit'},
    )
    classified = set().union(*groups)
    assert sum(len(group) for group in groups) == len(classified)  # no code in two groups
    assert classified == set(native._MESSAGES)
    # A limit on the sources fails again; the engine's time and memory limits may pass.
    assert native._same_request_fails_again('native_relational_limit', 'row_limit_exceeded') is True
    assert native._same_request_fails_again('native_relational_limit', None) is True
    assert native._same_request_fails_again('native_relational_limit', 'relational_time_limit') is False


@pytest.mark.parametrize('engine_code, kind', [
    ('sheet_required', 'native_source_table_invalid'), ('unreadable_csv', 'native_source_table_invalid'),
    ('source_too_large', 'native_relational_limit'), ('sheet_not_found', 'native_source_request_mismatch'),
])
def test_engine_codes_of_the_table_fail_again(monkeypatch, engine_code, kind):
    native = _module('functions_orchestration_native_results')
    monkeypatch.setattr(native, 'log_event', lambda *_args, **_kwargs: None)
    context = SimpleNamespace(run_id='run-1', conversation_id='conversation-1', turn_ledger=None)
    result = native._failure({'step_id': 's', 'capability_id': 'tabular_analyze'}, TabularMergeError(engine_code, 'x'), 'execution', context)
    assert result['failure']['native_code'] == kind and result['failure']['repeats_on_retry'] is True


def test_an_unexplained_execution_is_not_marked(monkeypatch):
    native = _module('functions_orchestration_native_results')
    monkeypatch.setattr(native, 'log_event', lambda *_args, **_kwargs: None)
    context = SimpleNamespace(run_id='run-1', conversation_id='conversation-1', turn_ledger=None)
    result = native._failure({'step_id': 's', 'capability_id': 'tabular_analyze'}, RuntimeError('x'), 'execution', context)
    # From 1.0.221 an exception nothing names is an engine fault with its own code, never
    # result_invalid; it states no engine code, and is still not marked as failing again.
    assert result['failure']['code'] == 'engine_fault' and 'repeats_on_retry' not in result['failure']
    assert result['failure']['execution_code'] == 'engine_fault_unstated'
    assert result['observation']['stage'] == 'execution'


def test_every_merge_engine_code_has_a_kind():
    merge = _module('functions_orchestration_merge')
    document_merge = _module('functions_orchestration_document_merge')
    for code in merge.MERGE_FAILURE_CODES:
        error = SimpleNamespace(code=code)
        assert merge.merge_failure_repeats(error) is (code not in merge.MERGE_ENGINE_CODES_MAY_PASS)
    for code in merge.INSPECT_FAILURE_CODES:
        assert merge.inspect_failure_repeats(SimpleNamespace(code=code)) is True
    for code in document_merge.DOCUMENT_MERGE_FAILURE_CODES:
        expected = code not in document_merge.DOCUMENT_MERGE_ENGINE_CODES_MAY_PASS
        assert document_merge.document_merge_failure_repeats(SimpleNamespace(code=code)) is expected
    # A code no table maps stays unmarked.
    assert merge.merge_failure_repeats(SimpleNamespace(code='something_new')) is False


def test_a_merge_column_not_found_keeps_the_names(monkeypatch):
    adapters = _module('functions_orchestration_adapters')
    merge = _module('functions_orchestration_merge')
    monkeypatch.setattr(adapters, 'log_event', lambda *_args, **_kwargs: None)
    error = TabularMergeError('sort_column_not_found', 'x', details={
        'names_not_found': ['posted'], 'names_that_exist': ['id', 'posted_on'],
    })
    result = adapters._tabular_step_failure(
        error, {'step_id': 'merge'}, 'owner', failure_code=merge.merge_failure_code, label='Spreadsheet merge',
        repeats=merge.merge_failure_repeats,
    )
    assert result['failure']['code'] == 'merge_columns_not_found'
    assert result['failure']['repeats_on_retry'] is True and result['failure']['execution_code'] == 'sort_column_not_found'
    assert result['observation']['names_not_found'] == ['posted']
    assert result['observation']['names_that_exist'] == ['id', 'posted_on']


# The planner is given the facts, and may not ask again for the same columns -----------------


def _failed_rows(result, prefix=''):
    return [
        {'step_id': f'prepare{prefix}', 'capability_id': 'tabular_analyze', 'status': 'failed',
         'failure': result['failure'], 'observation': result['observation']},
        {'step_id': f'calculate{prefix}', 'status': 'skipped', 'failure': {'code': 'dependency_unavailable'}},
        {'step_id': f'draft{prefix}', 'status': 'skipped', 'failure': {'code': 'dependency_unavailable'}},
    ]


def test_the_revision_shows_the_columns_and_refuses_the_same_request(monkeypatch):
    successor = _module('functions_orchestration_plan_successor')
    schema = _module('functions_orchestration_schema')
    result, _logged, _context = _bridge_failure(monkeypatch)
    approved = _prepare_plan('', dict(TURN2_DATASET))
    revision = successor.PlanRevision({'plan': approved}, _failed_rows(result), set())
    [failed] = revision.context()['failed_steps']
    assert failed['failure']['execution_code'] == 'column_not_found' and failed['failure']['repeats_on_retry'] is True
    assert failed['observation']['names_not_found'] == ['quality_status']
    assert failed['observation']['names_that_exist'] == TRAVERSE_COLUMNS

    # Run 23's revision: the same request under new step names.
    with pytest.raises(schema.PlanValidationError) as refused:
        revision.check(_prepare_plan('_retry', dict(TURN2_DATASET)))
    assert refused.value.rule == successor.FAILED_REQUEST_REPEATED
    [dataset] = refused.value.feedback['datasets']
    assert dataset['columns_not_found'] == ['quality_status'] and dataset['columns_that_exist'] == TRAVERSE_COLUMNS

    # The corrected request asks only for columns the table has.
    corrected = dict(TURN2_DATASET, context_columns=['traverse_id', 'mean_current_A', 'distance_m', 'duration_s', 'quality'])
    observed = revision._observed_headers()
    assert schema.preparation_columns_not_found(
        _prepare_plan('_v3', corrected),
        lambda item: observed.get((item.get('document_id'), successor._dataset_read(item))),
    ) == []
    # Another sheet of the same document is another header: not judged from this one.
    other_sheet = dict(TURN2_DATASET, sheet='Archive')
    assert schema.preparation_columns_not_found(
        _prepare_plan('_v4', other_sheet),
        lambda item: observed.get((item.get('document_id'), successor._dataset_read(item))),
    ) == []


def test_planning_refuses_columns_the_inspection_does_not_hold():
    schema = _module('functions_orchestration_schema')
    plan = _prepare_plan('', dict(TURN2_DATASET))
    inspected = [{'document_id': 'doc-traverses', 'inspection': {
        'status': 'inspected', 'tables': [{'sheet': None, 'header_row': 1, 'columns': list(TRAVERSE_COLUMNS)}],
    }}]
    with pytest.raises(schema.PlanValidationError) as refused:
        schema.validate_plan_native_source_schemas(plan, inspected)
    assert refused.value.rule == schema.PREPARATION_COLUMNS_NOT_FOUND
    assert refused.value.feedback['datasets'][0]['columns_not_found'] == ['quality_status']
    # No inspection (run 23's turn had no selection), or no exact header: left to the run.
    schema.validate_plan_native_source_schemas(plan, [])
    schema.validate_plan_native_source_schemas(plan, [{'document_id': 'doc-traverses', 'inspection': {
        'status': 'inspected', 'tables': [{'sheet': None, 'header_row': 1, 'columns': ['a  b', 'quality']}],
    }}])


# What failed, not which step failed --------------------------------------------------------


def _attempt(run_id, index, parent, prefix, failure, *, observation=None):
    plan = _prepare_plan(prefix, dict(TURN2_DATASET))
    rows = [
        {'step_id': f'prepare{prefix}', 'capability_id': 'tabular_analyze', 'status': 'failed', 'failure': failure},
        {'step_id': f'calculate{prefix}', 'status': 'skipped', 'failure': {'code': 'dependency_unavailable'}},
        {'step_id': f'draft{prefix}', 'status': 'skipped', 'failure': {'code': 'dependency_unavailable'}},
    ]
    if observation:
        rows[0]['observation'] = observation
    return {
        'id': run_id, 'conversation_id': 'c', 'status': 'failed', 'attempt_index': index,
        'retry_of_run_id': parent, 'failure': {**failure, 'capability_id': 'tabular_analyze'},
        'plan': plan, 'execution_steps': rows,
    }


def _recovery(**changes):
    return {
        'eligible': True, 'reason_code': None, 'requires_confirmation': False,
        'retry_step_ids': ['prepare', 'calculate', 'draft'], 'reused_step_ids': [], 'can_revise_plan': True,
        **changes,
    }


def test_a_renamed_step_that_fails_the_same_way_is_the_same_failure(runtime):
    progress = _module('functions_orchestration_progress')
    unmarked = {'code': 'result_invalid', 'execution_code': 'native_execution_failed'}
    first = _attempt('a1', 1, None, '', unmarked)
    second = _attempt('a2', 2, 'a1', '_v3', unmarked)
    assert progress._failed_signatures(first) == progress._failed_signatures(second)
    # The same failure after a revision: another plan follows, not the revised one again.
    decision, _reason = progress.automatic_continuation(second, _recovery(), SETTINGS, parent=first)
    assert decision['kind'] == 'revise_plan'
    # Another fault of the same capability and code is not the same failure.
    other = _attempt('a2', 2, 'a1', '_v3', {'code': 'result_invalid', 'execution_code': 'native_result_invalid'})
    assert progress._failed_signatures(first) != progress._failed_signatures(other)
    # An answer check is still compared on its step: its gather-again and recheck are unchanged.
    checked = {'code': 'completeness_incomplete'}
    assert progress._failed_signatures(_attempt('b1', 1, None, '', checked)) != progress._failed_signatures(
        _attempt('b2', 2, 'b1', '_v2', checked))


# A visual its finished answer step did not show ---------------------------------------------


def test_a_finished_answer_without_its_chart_is_reported_not_redrawn():
    deliverables = _module('functions_orchestration_deliverables')
    plan = {
        'steps': [
            {'step_id': 'calculate', 'capability_id': 'tabular_analyze', 'role': 'reason'},
            {'step_id': 'write_report', 'capability_id': 'compose', 'role': 'reason',
             'arguments': {'visuals': ['chart']}, 'delivers': ['answer', 'chart'],
             'inputs': {'records': {'binding': InputBinding('calculate', 'records').to_dict()}}},
        ],
        'deliverables': [
            {'id': 'answer', 'kind': 'answer', 'requested': 'explicit', 'status': 'planned'},
            {'id': 'chart', 'kind': 'chart', 'requested': 'explicit', 'status': 'planned'},
        ],
        'final_response': InputBinding('write_report', 'answer').to_dict(),
    }
    statuses = {'calculate': 'completed', 'write_report': 'completed'}
    answer = 'The calculation matched no rows, so no adjusted comparison or chart is available.'
    states, redraw = deliverables.visual_delivery(plan, statuses, answer, {}, without_values={'write_report'})
    [state] = states
    assert state['state'] == 'not_delivered' and state['reason'] == 'chart_without_values'
    assert state['reason'] in deliverables.VISUAL_REASONS_OF_A_FINISHED_ANSWER
    assert redraw == []
    # The step that did not finish is still its own failure.
    states, _redraw = deliverables.visual_delivery(plan, {**statuses, 'write_report': 'failed'}, '', {})
    assert states[0]['reason'] == 'step_not_completed'
    assert states[0]['reason'] not in deliverables.VISUAL_REASONS_OF_A_FINISHED_ANSWER


def test_finalization_fails_only_for_a_visual_of_a_step_that_did_not_answer():
    with open(os.path.join(APP_ROOT, 'functions_orchestration_execution.py'), encoding='utf-8') as handle:
        source = handle.read()
    assert 'state.get("reason") not in VISUAL_REASONS_OF_A_FINISHED_ANSWER' in source
    assert 'self._record_visuals_delivered_with_note(missing_visuals)' in source


# An author's statement the server has no name for -----------------------------------------


def test_an_unnamed_statement_is_answered_once_then_stands(monkeypatch):
    native = _module('functions_orchestration_native_results')
    relational = _module('functions_tabular_relational')
    # TRE-14 t5's statement: a sentence where a kind belongs.
    program = {'cannot_be_written': {
        'missing': 'A rule defining the prior invoice-date-based population.', 'name': 'prior population',
        'reason': 'The prior population is not defined.',
    }}
    headers = {'ledger': ('invoice_id', 'invoice_date', 'posting_date')}
    with pytest.raises(relational.TabularRelationalError) as answered:
        native._judge_author_statement(program, headers, [])
    feedback = answered.value.feedback
    assert answered.value.detail['check'] == 'statement_names_nothing'
    assert feedback['statement_stands_when_made_again'] is True
    assert feedback['what_each_kind_names']['dataset'] == {'one_of': ['ledger']}
    assert feedback['what_each_kind_names']['column'] == {'a_header_of': {'ledger': list(headers['ledger'])}}
    told = [{'category': native.STATEMENT_REFUTED, 'check': 'statement_names_nothing'}]
    assert native._judge_author_statement(program, headers, told) == {
        'missing': native.STATEMENT_NOT_NAMED, 'name': '',
    }

    # Standing, it ends the step not revisable: the planner is asked at once, with its reason.
    monkeypatch.setattr(native, 'log_event', lambda *_args, **_kwargs: None)
    error = relational.TabularRelationalError(
        native.PROGRAM_NOT_EXPRESSIBLE, detail={'check': 'author_statement'},
        feedback={'author_reason': 'The prior population is not defined.', 'missing': 'not_named', 'name': ''},
    )
    context = SimpleNamespace(run_id='run-1', conversation_id='conversation-1', turn_ledger=None)
    result = native._failure({'step_id': 'recalculate', 'capability_id': 'tabular_analyze'}, error, 'execution', context)
    failure = result['failure']
    assert failure['calculation_cause'] == 'calculation_program_invalid' and 'calculation_revisable' not in failure
    assert _module('functions_orchestration_schema').failure_repeats_on_retry(failure) is True


# The saved decisions of run 23 -------------------------------------------------------------


def test_nasa09_turn2_goes_to_the_planner_at_once(runtime, monkeypatch):
    progress = _module('functions_orchestration_progress')
    result, _logged, _context = _bridge_failure(monkeypatch)
    failure = dict(result['failure'])
    first = _attempt('a1', 1, None, '', failure, observation=result['observation'])
    decision, _reason = progress.automatic_continuation(first, _recovery(), SETTINGS)
    # Development (1.0.187): retry, revise, retry, round limit. Now: the planner, at round 1.
    assert decision == {'kind': 'revise_plan', 'recovery': 'revise_plan', 'round': 1, 'round_limit': 3}


def test_tre14_turn5_goes_to_the_planner_at_once(runtime):
    progress = _module('functions_orchestration_progress')
    failure = {'code': 'calculation_program_invalid', 'calculation_cause': 'calculation_program_invalid'}
    record = {
        'id': 'c1', 'conversation_id': 'c', 'status': 'failed', 'attempt_index': 1,
        'failure': {**failure, 'capability_id': 'tabular_analyze'},
        'plan': {'steps': [
            {'step_id': 'prepare', 'capability_id': 'tabular_analyze'},
            {'step_id': 'recalculate', 'capability_id': 'tabular_analyze'},
            {'step_id': 'draft', 'capability_id': 'compose'},
        ]},
        'execution_steps': [
            {'step_id': 'prepare', 'status': 'completed'},
            {'step_id': 'recalculate', 'status': 'failed', 'failure': failure},
            {'step_id': 'draft', 'status': 'skipped', 'failure': {'code': 'dependency_unavailable'}},
        ],
    }
    # The standing statement is not revisable, so the recovery reads it as retry_would_repeat.
    recovery = _recovery(eligible=False, reason_code='retry_would_repeat', retry_step_ids=['recalculate', 'draft'])
    decision, _reason = progress.automatic_continuation(record, recovery, SETTINGS)
    # Development (1.0.187): retry with the same two calls, then revise. Now: the planner, at round 1.
    assert decision['kind'] == 'revise_plan' and decision['round'] == 1
