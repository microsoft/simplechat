#!/usr/bin/env python3
# test_workflow_alert_record_value.py
"""
Functional test for the record value workflow alert condition.
Version: 1.0.412
Implemented in: 1.0.412

This test ensures that a `record_value` alert rule compares one named field of the records a task
calculated with a number or a boolean, exactly and with no model, and that a rule that cannot be
checked says why instead of passing as "not matched".

The real case is run 26 WF-08, a shelter check whose threshold only a model could judge. Its saved
figures are calculated here by the real spreadsheet calculation, retained by the real result
service, and read back through the authorized reader the workflow runner uses.
"""

from contextlib import contextmanager
from copy import deepcopy
import json
from pathlib import Path
import sys
import types
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / 'application' / 'single_app'
sys.path.insert(0, str(APP))

from functions_orchestration_result_contracts import (  # noqa: E402
    Completeness, Coverage, ProducerIdentity, RecordColumn, ResultRef,
)
import functions_workflow_alerts as alerts  # noqa: E402
from functions_workflow_alert_records import retained_record_sets  # noqa: E402
from functions_workflow_alert_safety import (  # noqa: E402
    WORKFLOW_ALERT_UNEVALUATED_MESSAGES, sanitize_workflow_alert_decision,
)
from functions_workflow_definitions import WorkflowAlertValidationError  # noqa: E402

WF08 = json.loads((Path(__file__).parent / 'fixtures' / 'workflow_alert_record_value_wf08.json').read_text('utf-8'))
FIELD = 'occupancy_percentage'
WF08_VALUES = list(WF08['occupancy_percentage'].values())


def rule(value=90, operator='gt', field=FIELD, **fields):
    return {
        'id': 'r1', 'name': 'Over capacity', 'severity': 'high',
        'scope': {'type': 'task', 'task_id': 'calculate'},
        'condition': {'type': 'record_value', 'field': field, 'operator': operator, 'value': value}, **fields,
    }


def workflow_with(*rules, on_error='skip'):
    return {
        'id': 'workflow-1', 'user_id': 'owner', 'name': 'Shelter check', 'alert_mode': 'rules',
        'alert_rules': alerts.normalize_alert_rules(list(rules)), 'alert_evaluation': {'on_error': on_error},
    }


def record_set(columns=((FIELD, 'number'),), count=4, status='complete', step_id='calculate'):
    """A retained record set's saved reference; the values themselves are never in it."""
    covered = count if status == 'complete' else count - 1
    completeness = Completeness(
        status, count, count, Coverage(count, covered, 'records'), 'valid', ('fixture',),
        () if status == 'complete' else ('Some rows were not read.',),
    )
    reference = ResultRef(
        ProducerIdentity('owner', 'conversation', 'run', 1, step_id, 'tabular_analyze', 'v1'),
        'records', 'records-v1', 'a' * 64, 'b' * 64, 10, count, completeness,
        tuple(RecordColumn(name, kind, True) for name, kind in columns),
    )
    return {'step_id': step_id, 'reference': reference.to_dict()}


def decide(workflow, record_sets, values=(), *, reads=None, evaluator=None, task_id='calculate'):
    reads = reads if reads is not None else []

    def read(reference, field):
        reads.append((reference.producer.step_id, field))
        if isinstance(values, Exception):
            raise values
        return list(values)

    facts = alerts.build_workflow_alert_facts(
        workflow, {'id': 'run-1', 'status': 'completed', 'success': True},
        {'reply': 'Every shelter is at 99 percent.', 'alert_task_outputs': [{
            'task_id': task_id, 'task_name': 'Calculate', 'status': 'succeeded',
            'output': 'Every shelter is at 99 percent.', 'record_sets': record_sets,
        }]}, read,
    )
    return alerts.evaluate_workflow_alert_rules(workflow, facts, model_evaluator=evaluator)


def not_checked_code(decision):
    assert decision['matched_rules'] == [] and decision['should_alert'] is False
    [entry] = decision['unevaluated_rules']
    assert entry['condition_type'] == 'record_value' and entry['rule_name'] == 'Over capacity'
    return entry['reason_code']


# What a rule accepts ---------------------------------------------------------------------------------

@pytest.mark.parametrize('operator', ['gt', 'gte', 'lt', 'lte', 'eq', 'ne'])
def test_every_operator_takes_a_number_and_only_equality_takes_a_boolean(operator):
    saved = alerts.normalize_alert_rule(rule(90, operator))
    assert saved['condition'] == {'type': 'record_value', 'field': FIELD, 'operator': operator, 'value': 90}
    assert saved['scope'] == {'type': 'task', 'task_id': 'calculate'}
    if operator in ('eq', 'ne'):
        assert alerts.normalize_alert_rule(rule(False, operator))['condition']['value'] is False
    else:
        with pytest.raises(WorkflowAlertValidationError, match='only compare true or false with equal to'):
            alerts.normalize_alert_rule(rule(True, operator))


@pytest.mark.parametrize('scope', [None, {'type': 'final'}, {'type': 'any_task'}])
def test_the_rule_must_look_at_the_task_that_calculates_the_records(scope):
    with pytest.raises(WorkflowAlertValidationError, match='must look at the task that calculates the records'):
        alerts.normalize_alert_rule(rule(scope=scope))


@pytest.mark.parametrize('changes', [
    {'field': ''}, {'field': '  '}, {'field': 'x' * 257}, {'operator': 'over'}, {'operator': None},
    {'value': '90'}, {'value': None}, {'value': float('nan')}, {'value': float('inf')}, {'value': 10 ** 400},
    {'value': [90]},
])
def test_a_malformed_condition_is_refused(changes):
    broken = rule()
    broken['condition'].update(changes)
    with pytest.raises(WorkflowAlertValidationError):
        alerts.normalize_alert_rule(broken)


@pytest.mark.parametrize(('value', 'operator', 'text'), [
    (90, 'gt', 'is greater than 90'), (90.0, 'gte', 'is greater than or equal to 90'),
    (0.5, 'lt', 'is less than 0.5'), (1e-07, 'lte', 'is less than or equal to 0.0000001'),
    (100, 'eq', 'is equal to 100'), (True, 'ne', 'is not equal to true'), (-0.0, 'eq', 'is equal to 0'),
])
def test_the_condition_is_described_in_plain_words(value, operator, text):
    condition = alerts.normalize_alert_rule(rule(value, operator))['condition']
    assert alerts.describe_alert_condition(condition) == f'Record value: {FIELD} {text}'


# What a rule decides ---------------------------------------------------------------------------------

@pytest.mark.parametrize(('operator', 'threshold', 'matched'), [
    ('gt', 90, 0), ('gt', 80, 1), ('gt', 83.33, 0), ('gte', 83.33, 1), ('lt', 50, 1), ('lte', 40, 1),
    ('eq', 40, 1), ('eq', 40.0, 1), ('ne', 40, 2),
])
def test_the_saved_figures_decide_the_rule_exactly(operator, threshold, matched):
    decision = decide(workflow_with(rule(threshold, operator)), [record_set()], WF08_VALUES)
    assert decision['should_alert'] is bool(matched)
    assert decision['unevaluated_rules'] == []
    if matched:
        verb = 'has' if matched == 1 else 'have'
        [match] = decision['matched_rules']
        assert match['reason'].startswith(f'{matched} of 4 records {verb} {FIELD} ')
        assert (match['category'], match['source'], match['severity']) == ('alert', 'rule', 'high')


def test_no_model_is_used_and_the_reply_text_is_never_judged():
    """The reply claims 99 percent; the records decide, and no evaluator is asked."""
    def evaluator(_prompt):
        raise AssertionError('A record value rule must not use a model.')

    decision = decide(workflow_with(rule(90)), [record_set()], WF08_VALUES, evaluator=evaluator)
    assert decision['should_alert'] is False
    assert decision['model_evaluation']['used'] is False
    assert decision['model_evaluation']['state'] == 'not_needed'


def test_decimal_text_is_compared_as_numbers_and_other_text_is_not_checked():
    """The calculation writes sums as decimal text."""
    text = record_set(((FIELD, 'string'),))
    decision = decide(workflow_with(rule(90)), [text], ['100', '90.0', None, ''])
    assert decision['matched_rules'][0]['reason'] == f'1 of 4 records has {FIELD} greater than 90'
    for other in ('95%', '1,000', '95 percent', 'high', ' 95', '95\n', '0095', 'NaN', 'Infinity', '1_000', '٩٥'):
        checked = decide(workflow_with(rule(90)), [text], ['95', other])
        assert not_checked_code(checked) == 'workflow_alert_record_value_not_comparable', other


def test_boolean_columns_compare_with_a_boolean():
    column = record_set((('over_capacity', 'boolean'),), 3)
    decision = decide(workflow_with(rule(True, 'eq', 'over_capacity')), [column], [True, False, None])
    assert decision['matched_rules'][0]['reason'] == '1 of 3 records has over_capacity equal to true'
    assert decide(workflow_with(rule(True, 'ne', 'over_capacity')), [column], [True, None])['should_alert'] is False


def test_no_records_and_no_values_are_checked_and_not_matched():
    for values, count in (([], 0), ([None, ''], 2)):
        decision = decide(workflow_with(rule(0, 'gte')), [record_set(count=count)], values)
        assert decision['should_alert'] is False and decision['unevaluated_rules'] == []


@pytest.mark.parametrize(('record_sets', 'values', 'value', 'code'), [
    ([], [], 90, 'workflow_alert_records_none'),
    ([record_set(status='partial')], [95], 90, 'workflow_alert_records_incomplete'),
    ([record_set((('occupancy', 'number'),))], [95], 90, 'workflow_alert_record_field_missing'),
    ([record_set(), record_set(step_id='again')], [95], 90, 'workflow_alert_record_field_ambiguous'),
    ([record_set()], [95], True, 'workflow_alert_record_value_not_comparable'),
    ([record_set(((FIELD, 'boolean'),))], [True], 1, 'workflow_alert_record_value_not_comparable'),
    ([record_set(((FIELD, 'json'),))], [95], 90, 'workflow_alert_record_value_not_comparable'),
    ([record_set()], PermissionError('no access'), 90, 'workflow_alert_records_unavailable'),
    ([{'step_id': 'calculate', 'reference': {'not': 'a reference'}}], [95], 90, 'workflow_alert_records_unavailable'),
])
def test_a_rule_that_cannot_be_checked_says_why(record_sets, values, value, code):
    workflow_rule = rule(value, 'eq' if type(value) is bool else 'gt')
    decision = decide(workflow_with(workflow_rule), record_sets, values)
    assert not_checked_code(decision) == code
    [shown] = sanitize_workflow_alert_decision(decision)['unevaluated_rules']
    assert shown['reason'] == WORKFLOW_ALERT_UNEVALUATED_MESSAGES[code]
    assert shown['reason'].endswith('so this condition was not checked.')

    alerted = decide(workflow_with(workflow_rule, on_error='alert'), record_sets, values)
    [match] = sanitize_workflow_alert_decision(alerted)['matched_rules']
    assert alerted['should_alert'] is True and match['category'] == 'failure'
    assert (match['source'], match['reason_code']) == ('record_value_not_checked', code)
    assert match['reason'] == WORKFLOW_ALERT_UNEVALUATED_MESSAGES[code]


def test_a_field_in_one_of_two_record_sets_is_not_ambiguous():
    other = record_set((('shelter_id', 'string'),), step_id='list')
    reads = []
    assert decide(workflow_with(rule(80)), [other, record_set()], WF08_VALUES, reads=reads)['should_alert'] is True
    assert reads == [('calculate', FIELD)]


def test_records_of_another_task_are_never_used():
    decision = decide(workflow_with(rule(80)), [record_set()], WF08_VALUES, task_id='another')
    assert not_checked_code(decision) == 'workflow_alert_records_none'


def test_an_unchecked_threshold_never_stands_in_for_a_condition_a_model_can_judge():
    judged = {
        'id': 'm1', 'name': 'Judged', 'severity': 'low', 'scope': {'type': 'final'},
        'condition': {'type': 'model_evaluation', 'prompt': 'a shelter is full'},
    }
    prompts = []

    def evaluator(prompt):
        prompts.append(prompt)
        return json.dumps({'evaluations': []})

    decision = decide(workflow_with(rule(90), judged, on_error='alert'), [], evaluator=evaluator)
    assert len(prompts) == 1
    assert 'record_value_not_checked' in {match['source'] for match in decision['matched_rules']}


# What the task is told -------------------------------------------------------------------------------

def test_only_the_watched_task_is_told_which_fields_its_records_need():
    workflow = workflow_with(
        rule(90), rule(True, 'eq', 'data "missing"', id='r2'), rule(1, field='ignored', id='r3', enabled=False),
    )
    text = alerts.describe_required_record_fields(workflow, 'calculate')
    assert text.startswith('[Required record fields]\n')
    assert text.endswith(f'\n- "{FIELD}" (number)\n- "data \\"missing\\"" (true or false)')
    assert alerts.describe_required_record_fields(workflow, 'report') == ''
    assert alerts.describe_required_record_fields({**workflow, 'alert_mode': 'off'}, 'calculate') == ''
    assert alerts.describe_required_record_fields({'alert_rules': ['broken', {'condition': None}]}, 'calculate') == ''


# The runner ------------------------------------------------------------------------------------------

@pytest.mark.parametrize('rules', [True, False])
def test_the_runner_opens_a_records_reader_only_for_a_rule_that_compares_records(monkeypatch, rules):
    import functions_workflow_chat_execution as execution
    from test_workflow_alert_acknowledgment import TEAM_DECISION, load_alert_creator

    built, facts = [], []
    monkeypatch.setattr(
        execution, 'build_workflow_alert_records_reader',
        lambda workflow, settings: built.append(workflow['id']) or 'reader',
    )
    create_alert = load_alert_creator([], TEAM_DECISION, lambda *args, **kwargs: None)
    create_alert.__globals__.update(
        enabled_record_value_rules=alerts.enabled_record_value_rules,
        build_workflow_alert_facts=lambda *args: facts.append(args) or {},
    )
    other = {**rule(), 'condition': {'type': 'no_output'}}
    create_alert(workflow_with(rule() if rules else other), {'id': 'run-1'}, {'id': 'conversation-1'})
    assert built == (['workflow-1'] if rules else [])
    assert facts[0][3] == ('reader' if rules else None)


# The real case, through the real calculation, retention and authorized reader --------------------------

def wf08_spec():
    from test_tabular_relational_calculations import field, transform

    def join(identifier, left, right):
        return {
            'id': identifier, 'op': 'join', 'left': left, 'right': right, 'how': 'left', 'cardinality': 'one_to_one',
            'on': [{'left': 'capacity.shelter_id', 'right': f'{right}.shelter_id'}],
        }

    percentage = {'op': 'round', 'scale': 2, 'mode': 'half_up', 'value': {
        'op': 'divide',
        'left': {'op': 'multiply', 'values': [{'source': 'occupancy.occupied'}, 100]},
        'right': {'op': 'subtract', 'left': {'source': 'capacity.capacity'}, 'right': {'source': 'unavailable.rooms'}},
    }}
    return {
        'version': 'tabular-relate-v1',
        'datasets': [{'alias': name, 'document_id': name} for name in WF08['sources']],
        'steps': [join('occupied', 'capacity', 'occupancy'), join('available', 'occupied', 'unavailable')],
        'result': 'available',
        'output': transform(
            field('shelter_id', 'capacity.shelter_id'),
            field(FIELD, expression=percentage, value_type='number', nullable=True),
        ),
    }


@contextmanager
def wf08_calculation(monkeypatch):
    """Run WF-08's calculation and yield its harness and the finished child's retained references."""
    from test_orchestration_native_results import bridge_runtime, execute
    from test_orchestration_relational_results import prepare

    with bridge_runtime(monkeypatch) as runtime:
        runtime.step['capability_id'] = 'tabular_analyze'
        prepare(runtime, {
            name: (file_name, text.encode()) for name, (file_name, text) in WF08['sources'].items()
        }, wf08_spec())
        result = execute(runtime)
        assert result['status'] == 'completed', result
        yield runtime, retained_record_sets({'task_results': {'compute': result['task_result'].to_dict()}})


def authorized_reader(runtime, monkeypatch):
    from functions_workflow_chat_execution import build_workflow_alert_records_reader
    from test_orchestration_native_results import CONVERSATION, USER

    opened = []
    bootstrap = types.ModuleType('functions_orchestration_bootstrap')
    bootstrap.build_orchestration_services = lambda user_id, conversation_id, *, settings=None: (
        opened.append((user_id, conversation_id)) or SimpleNamespace(results=runtime.service)
    )
    monkeypatch.setitem(sys.modules, 'functions_orchestration_bootstrap', bootstrap)
    return build_workflow_alert_records_reader({'user_id': USER}, {}), opened, (USER, CONVERSATION)


def decide_from(record_sets, reader, *rules, **options):
    workflow = workflow_with(*rules, **options)
    facts = alerts.build_workflow_alert_facts(
        workflow, {'id': 'run-1', 'status': 'completed', 'success': True},
        {'alert_task_outputs': [{'task_id': 'calculate', 'status': 'succeeded', 'record_sets': record_sets}]}, reader,
    )
    return alerts.evaluate_workflow_alert_rules(workflow, facts)


def test_wf08_is_decided_from_its_calculated_records(monkeypatch):
    with wf08_calculation(monkeypatch) as (runtime, record_sets):
        [retained] = record_sets
        columns = {item['name']: item['value_type'] for item in retained['reference']['columns']}
        assert columns == {'shelter_id': 'string', FIELD: 'number'}
        assert not any(str(value) in json.dumps(record_sets) for value in (83.33, 71.43)), 'only references are carried'

        reader, opened, owner = authorized_reader(runtime, monkeypatch)
        assert reader(ResultRef.from_dict(retained['reference']), FIELD) == WF08_VALUES
        # The user's own rule: no shelter is over 90 percent, so no alert is right.
        decision = decide_from(record_sets, reader, rule(90))
        assert decision['should_alert'] is False and decision['unevaluated_rules'] == []
        # The same records with a threshold one of them passes.
        decision = decide_from(record_sets, reader, rule(80), rule(90, id='r2'))
        assert [match['reason'] for match in decision['matched_rules']] == [
            f'1 of 4 records has {FIELD} greater than 80',
        ]
        assert opened == [owner], 'the records are opened once for every rule that reads the same field'


@pytest.mark.parametrize('fault', ['access', 'content', 'owner'])
def test_wf08_records_that_cannot_be_opened_are_not_checked(monkeypatch, fault):
    with wf08_calculation(monkeypatch) as (runtime, record_sets):
        reader, _opened, _owner = authorized_reader(runtime, monkeypatch)
        record_sets = deepcopy(record_sets)
        if fault == 'access':
            conversation_id = record_sets[0]['reference']['producer']['conversation_id']
            runtime.native.conversations.read_item(conversation_id, conversation_id)
            runtime.service.access.read_conversation = lambda identifier: (_ for _ in ()).throw(PermissionError())
        elif fault == 'content':
            record_sets[0]['reference']['content_sha256'] = '0' * 64
        else:
            record_sets[0]['reference']['producer']['user_id'] = 'someone-else'
        decision = decide_from(record_sets, reader, rule(80))
        assert not_checked_code(decision) == 'workflow_alert_records_unavailable'


def test_only_a_spreadsheet_calculations_records_are_carried(monkeypatch):
    with wf08_calculation(monkeypatch) as (_runtime, record_sets):
        assert [(item['step_id'], item['reference']['output_name']) for item in record_sets] == [('compute', 'records')]
    assert retained_record_sets({}) == [] and retained_record_sets({'task_results': None}) == []


if __name__ == '__main__':
    sys.exit(pytest.main([__file__, '-q']))
