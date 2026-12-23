#!/usr/bin/env python3
# test_orchestration_run24_author_statement.py
"""
Functional test for a calculation author's standing statement as the step's observation.
Version: 1.0.222
Implemented in: 1.0.222

Run 24 (build 1.0.217) had eight failed calculation steps that ended on their author's own
statement that no program can compute the step (TRE-15 t1 three times, TRE-14 t3 and t5,
FAA-03 t2, NASA-11 t1, TRE-13 t1). The step's record held a code and a fixed message. The
planner read the statement only as the detail of the last finding its author had been given,
under that finding's code, with nothing saying which part the server checked and which part
is the author's words; and the turn's ``finding_without_detail_count`` counted each of these
findings as having no detail.

This test ensures that:
- a statement that stands is the step's observation: its kind, the name the server checked,
  what that check established, and the reason marked as the author's words, within its bounds;
- the failure itself is unchanged (code, cause, signature, no subject, the continuation);
- the step record keeps the observation, and the ledger records it with codes only;
- the planner's revision shows the statement once, as the observation, with no finding
  re-labelled around it (TRE-15 t1 attempt 2, from the saved run);
- the ledger's detail flag counts an observation or a finding's detail.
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

FIXTURE = json.loads(
    (Path(__file__).parent / 'fixtures' / 'orchestration_run24_author_statement_cases.json').read_text(encoding='utf-8')
)
SAVED_FAILURE = {
    'code': 'calculation_program_invalid', 'calculation_cause': 'calculation_program_invalid',
    'execution_code': 'relational_not_expressible',
    'message': FIXTURE['expected_attempt_2_failed_step']['failure']['message'],
}
STEP = {'step_id': 'calculate', 'capability_id': 'tabular_analyze'}


def _module(name):
    return importlib.import_module(name)


def _statement_error(statement):
    relational = _module('functions_tabular_relational')
    native = _module('functions_orchestration_native_results')
    return relational.TabularRelationalError(
        native.PROGRAM_NOT_EXPRESSIBLE, detail={'check': 'author_statement'},
        feedback={'author_reason': statement['author_reason'], 'missing': statement['missing'], 'name': statement['name']},
    )


def _bridge(monkeypatch, statement):
    native = _module('functions_orchestration_native_results')
    ledger = _module('functions_orchestration_turn_ledger')
    logged = []
    monkeypatch.setattr(native, 'log_event', lambda message, extra=None, **_kwargs: logged.append((message, extra)))
    context = SimpleNamespace(run_id='run-2', conversation_id='conversation-1', turn_ledger=ledger.TurnLedger())
    return native._failure(dict(STEP), _statement_error(statement), 'execution', context), logged, context


# The bridge ---------------------------------------------------------------------------------


def test_every_kind_that_stands_has_what_the_check_established(monkeypatch, modules):  # noqa: F811
    native = _module('functions_orchestration_native_results')
    # One value for each kind the judge lets stand, and nothing else.
    assert set(native.STATEMENT_STANDS_BECAUSE) == {*native.STATEMENT_KINDS, native.STATEMENT_NOT_NAMED}
    for kind, established in native.STATEMENT_STANDS_BECAUSE.items():
        name = '' if kind == native.STATEMENT_NOT_NAMED else f'the_{kind}'
        result, _logged, _context = _bridge(monkeypatch, {'missing': kind, 'name': name, 'author_reason': 'Said.'})
        observation = result['observation']
        assert observation['kind'] == kind and observation['server_check'] == established
        assert observation['author_reason'] == 'Said.'
        assert observation['author_reason_is'] == 'the_author_s_own_words_not_checked_by_the_server'
        assert ('name_checked' in observation) is bool(name)


def test_the_judge_lets_these_kinds_stand_with_these_facts(modules):  # noqa: F811
    """Each ``server_check`` value is the branch of the judge that returned, read from it."""
    native = _module('functions_orchestration_native_results')
    relational = _module('functions_tabular_relational')
    headers = {'ledger': ('posting_id', 'amount')}
    every_contract = [{'category': native.STATEMENT_REFUTED, 'check': 'statement_operation_unknown'}]
    named_nothing = [{'category': native.STATEMENT_REFUTED, 'check': 'statement_names_nothing'}]

    def stands(missing, name, told):
        said = {'cannot_be_written': {'missing': missing, 'name': name, 'reason': 'r'}}
        return native._judge_author_statement(said, headers, told)

    assert stands('operation', 'multi_result_output', every_contract) == {
        'missing': 'operation', 'name': 'multi_result_output',
    }
    assert stands('dataset', 'budgets', []) == {'missing': 'dataset', 'name': 'budgets'}
    assert stands('column', 'approval_date', []) == {'missing': 'column', 'name': 'approval_date'}
    assert stands('rule', 'materiality', [{'category': native.STATEMENT_REFUTED, 'check': 'statement_rule_declarable', 'feedback': {'rule': 'materiality'}}])['missing'] == 'rule'
    assert stands(None, '', named_nothing) == {'missing': native.STATEMENT_NOT_NAMED, 'name': ''}
    # Refuted, not standing: an operation the schema has, a column a dataset holds.
    for missing, name in (('operation', relational.relational_operation_names()[0]), ('column', 'amount')):
        with pytest.raises(relational.TabularRelationalError):
            stands(missing, name, every_contract)


def test_the_name_and_the_reason_keep_their_bounds(monkeypatch, modules):  # noqa: F811
    native = _module('functions_orchestration_native_results')
    long_reason = ' word\n' * 400
    result, logged, _context = _bridge(
        monkeypatch, {'missing': 'column', 'name': 'n' * 500, 'author_reason': long_reason},
    )
    observation = result['observation']
    assert len(observation['name_checked']) == native.STATEMENT_NAME_CHARS
    assert len(observation['author_reason']) == native.AUTHOR_REASON_CHARS
    assert '\n' not in observation['author_reason']
    # The log holds closed values and lengths, never the author's text.
    message, extra = logged[-1]
    assert 'observation' in message
    assert extra['observed_statement_kind'] == 'column' and extra['reason_chars'] == native.AUTHOR_REASON_CHARS
    assert 'n' * 50 not in json.dumps(extra) and 'word' not in json.dumps(extra)


def test_a_statement_of_no_kind_the_judge_lets_stand_makes_no_observation(monkeypatch, modules):  # noqa: F811
    result, _logged, _context = _bridge(monkeypatch, {'missing': 'something', 'name': 'x', 'author_reason': 'r'})
    assert 'observation' not in result


def test_the_failure_itself_is_unchanged(monkeypatch, modules):  # noqa: F811
    failures = _module('functions_orchestration_failures')
    schema = _module('functions_orchestration_schema')
    statement = FIXTURE['attempts'][1]['statement']
    result, _logged, _context = _bridge(monkeypatch, statement)
    failure = result['failure']
    assert failure['code'] == 'result_invalid' and failure['execution_code'] == 'relational_not_expressible'
    assert failure['calculation_cause'] == 'calculation_program_invalid'
    assert 'calculation_revisable' not in failure and 'subject_sha256' not in failure
    assert schema.failure_repeats_on_retry(failure) is True
    # Two attempts that end on different statements have the same signature, as before: no
    # subject is set, so neither the repeat rule nor the stall test reads the statement.
    other, _logged, _context = _bridge(monkeypatch, FIXTURE['attempts'][0]['statement'])
    assert failures.failure_signature('tabular_analyze', failure) == failures.failure_signature(
        'tabular_analyze', other['failure'],
    )
    rule = dict(statement, missing='rule', name='materiality')
    ruled, _logged, _context = _bridge(monkeypatch, rule)
    assert ruled['failure']['calculation_cause'] == 'calculation_rule_undefined'
    assert ruled['observation']['server_check'] == 'rule_not_checkable_and_no_program_held'


def test_the_continuation_decision_is_the_same_with_the_observation(monkeypatch, modules):  # noqa: F811
    progress = _module('functions_orchestration_progress')
    settings = {
        'enable_chat_orchestration_reactive_loop': True,
        'enable_chat_orchestration_plan_revision': True,
        'chat_orchestration_max_recovery_rounds': 3,
    }
    result, _logged, _context = _bridge(monkeypatch, FIXTURE['attempts'][0]['statement'])

    def attempt(observation):
        row = {'step_id': 'calculate', 'capability_id': 'tabular_analyze', 'status': 'failed', 'failure': dict(SAVED_FAILURE)}
        if observation:
            row['observation'] = observation
        return {
            'id': 'a1', 'conversation_id': 'c', 'status': 'failed', 'attempt_index': 1,
            'failure': {**SAVED_FAILURE, 'capability_id': 'tabular_analyze'},
            'plan': deepcopy(FIXTURE['plan']),
            'execution_steps': [
                {'step_id': 'read_guidance', 'status': 'completed'}, {'step_id': 'prepare', 'status': 'completed'},
                row, {'step_id': 'answer', 'status': 'skipped', 'failure': {'code': 'dependency_unavailable'}},
            ],
        }

    recovery = {
        'eligible': True, 'reason_code': None, 'requires_confirmation': False,
        'retry_step_ids': ['calculate', 'answer'], 'reused_step_ids': ['read_guidance', 'prepare'],
        'can_revise_plan': True,
    }
    with_it = progress.automatic_continuation(attempt(result['observation']), recovery, settings)
    without = progress.automatic_continuation(attempt(None), recovery, settings)
    assert with_it == without


# The step record and the ledger ---------------------------------------------------------------


def test_the_step_record_keeps_it_and_the_ledger_records_its_code(monkeypatch, modules):  # noqa: F811
    executor = _module('functions_orchestration_executor')
    failures = _module('functions_orchestration_failures')
    assert failures.AUTHOR_STATEMENT_STANDS in executor._recorded_observation_codes()
    result, _logged, context = _bridge(monkeypatch, FIXTURE['attempts'][1]['statement'])
    record = executor._step_record(
        SimpleNamespace(run_id='run-2'), {**STEP, 'role': 'reason', 'title': 'Calculate'}, 2, 'failed',
        result, '2026-12-14T12:12:00+00:00', '2026-12-14T12:12:48+00:00', 48000,
    )
    assert record['observation'] == result['observation']
    entries = [entry for entry in context.turn_ledger.entries(kind='observation') if entry.get('author') == 'server']
    assert [entry['code'] for entry in entries] == [failures.AUTHOR_STATEMENT_STANDS]
    # Codes only: nothing of the author's text in the ledger.
    assert 'grain' not in json.dumps(context.turn_ledger.entries())


# The planner's revision: TRE-15 turn 1, attempt 2 ----------------------------------------------


class _Ledger:
    """The turn ledger's findings for the step: the last one its author was given."""

    def __init__(self, told_last):
        self.told_last = told_last

    def entries(self, **_filters):
        return [{
            'step_id': 'calculate', 'author': 'program_author',
            'code': self.told_last['category'], 'rule': self.told_last['check'],
        }]


def _attempt_rows(monkeypatch, number):
    case = next(item for item in FIXTURE['attempts'] if item['attempt'] == number)
    result, _logged, _context = _bridge(monkeypatch, case['statement'])
    row = {
        'step_id': 'calculate', 'capability_id': 'tabular_analyze', 'status': 'failed',
        'failure': dict(SAVED_FAILURE), 'observation': result['observation'],
    }
    rows = [
        {'step_id': 'read_guidance', 'capability_id': 'document_analyze', 'status': 'completed'},
        {'step_id': 'prepare', 'capability_id': 'tabular_analyze', 'status': 'completed'},
        row,
        {'step_id': 'answer', 'capability_id': 'compose', 'status': 'skipped', 'failure': {'code': 'dependency_unavailable'}},
    ]
    # The step's authoring record as the beta saved it: the statement as its last finding.
    authoring = {
        'phase': 'failure_saved', 'calls_used': case['author_calls'], 'program': None,
        'last_finding': {
            'category': 'relational_not_expressible', 'check': 'author_statement',
            'feedback': {key: case['statement'][key] for key in ('author_reason', 'missing', 'name')},
        },
        'findings_given': [case['told_last']],
    }
    return case, rows, authoring


def test_tre15_attempt2_revision_holds_the_statement_as_the_observation(monkeypatch, modules):  # noqa: F811
    route = modules.route
    successor = _module('functions_orchestration_plan_successor')
    case, rows, authoring = _attempt_rows(monkeypatch, 2)
    monkeypatch.setattr(route, '_calculation_authoring_row', lambda record, row, authorize: authoring)
    record = {'id': 'run-2', 'plan': deepcopy(FIXTURE['plan']), 'attempt_index': 2, 'seeds': {}}

    findings = route._step_findings(record, rows, _Ledger(case['told_last']), lambda: True)
    revision = successor.PlanRevision(record, rows, {'read_guidance', 'prepare'}, findings=findings, round_number=2, round_limit=3)
    failed = revision.context()['failed_steps']
    assert failed == [FIXTURE['expected_attempt_2_failed_step']]
    # The statement is shown once, and no other finding's code is put around it.
    assert json.dumps(failed).count('multi_result_output') == 1
    assert 'finding' not in failed[0]
    assert route._finding_has_detail(rows[2], findings.get('calculate')) is True


def test_before_this_fix_the_statement_was_the_detail_of_another_finding(monkeypatch, modules):  # noqa: F811
    """What the planner was given on the beta, rebuilt from the saved records (no observation)."""
    route = modules.route
    case, rows, authoring = _attempt_rows(monkeypatch, 2)
    rows[2].pop('observation')
    monkeypatch.setattr(route, '_calculation_authoring_row', lambda record, row, authorize: authoring)
    record = {'id': 'run-2', 'plan': deepcopy(FIXTURE['plan']), 'attempt_index': 2, 'seeds': {}}
    finding = route._step_findings(record, rows, _Ledger(case['told_last']), lambda: True)['calculate']
    # The reason was there, under the code of the last finding its author had been given.
    assert finding['code'] == 'relational_column_missing' and finding['rule'] == 'column_missing'
    assert finding['detail']['feedback']['author_reason'] == case['statement']['author_reason']
    # The ledger flag now counts that detail; on the beta it was recorded as False.
    assert route._finding_has_detail(rows[2], finding) is True


def test_every_attempt_of_tre15_turn1_shows_a_different_statement(monkeypatch, modules):  # noqa: F811
    """Each revision answered the statement before it, and the author then stated another."""
    route = modules.route
    successor = _module('functions_orchestration_plan_successor')
    shown = []
    for number in (1, 2, 3):
        case, rows, authoring = _attempt_rows(monkeypatch, number)
        monkeypatch.setattr(route, '_calculation_authoring_row', lambda record, row, authorize, a=authoring: a)
        record = {'id': f'run-{number}', 'plan': deepcopy(FIXTURE['plan']), 'attempt_index': number, 'seeds': {}}
        findings = route._step_findings(record, rows, _Ledger(case['told_last']), lambda: True)
        context = successor.PlanRevision(record, rows, {'read_guidance', 'prepare'}, findings=findings).context()
        observation = context['failed_steps'][0]['observation']
        shown.append((observation['kind'], observation.get('name_checked'), observation['author_reason']))
    assert len(set(shown)) == 3
    assert [kind for kind, _name, _reason in shown] == ['not_named', 'operation', 'not_named']


# The ledger's detail flag -------------------------------------------------------------------


def test_the_ledger_detail_flag_counts_an_observation_or_a_finding_detail(modules):  # noqa: F811
    route = modules.route
    row = {'step_id': 's', 'status': 'failed', 'failure': {'code': 'result_invalid'}}
    assert route._finding_has_detail(row, None) is False
    assert route._finding_has_detail(row, {'code': 'x'}) is False
    assert route._finding_has_detail(row, {'code': 'x', 'detail': {}}) is False
    assert route._finding_has_detail(row, {'code': 'x', 'detail': {'category': 'c'}}) is True
    assert route._finding_has_detail({**row, 'observation': {'code': 'o'}}, None) is True
    assert route._finding_has_detail({**row, 'observation': {}}, None) is False


def test_the_revision_records_the_finding_with_detail(monkeypatch, modules):  # noqa: F811
    route = modules.route
    ledger_module = _module('functions_orchestration_turn_ledger')
    case, rows, authoring = _attempt_rows(monkeypatch, 2)
    record = {
        'id': 'run-2', 'conversation_id': 'c', 'turn_id': 'turn-1', 'attempt_index': 2,
        'seeds': {}, 'plan': deepcopy(FIXTURE['plan']),
    }
    ledger = ledger_module.TurnLedger()

    class _Checked:
        wider = {}
        kept = {'read_guidance', 'prepare'}

        def __init__(self, *args, **kwargs):
            self.findings = kwargs.get('findings')

        def failed_step_count(self):
            return 1

        def check(self, document):
            raise ValueError('not needed')

    monkeypatch.setattr(route, 'revision_basis', lambda saved: (rows, {'read_guidance', 'prepare'}))
    monkeypatch.setattr(route, '_calculation_authoring_row', lambda saved, row, authorize: authoring)
    monkeypatch.setattr(route, 'PlanRevision', _Checked)
    monkeypatch.setattr(route, 'build_plan_edit_outcome', lambda *args, **options: {'document': {'steps': []}})
    for name in (
        '_request_identity', '_conversation_context_for_run', '_authorize_context_conversation',
        '_load_ledger', '_result_alias_facts', '_plan_result_options',
    ):
        monkeypatch.setattr(route, name, lambda *args, **options: {})
    monkeypatch.setattr(route, 'update_orchestration_run', lambda *args, **options: None)
    decision = {'kind': 'revise_plan', 'recovery': 'revise_plan', 'round': 2, 'round_limit': 3}
    route._revise_failed_plan(record, decision, 'owner', {}, ledger)
    found = [entry for entry in ledger.entries(kind='finding') if entry.get('author') == 'planner']
    assert [(entry['code'], entry['detail']) for entry in found] == [('calculation_program_invalid', True)]
    assert ledger.summary()['finding_without_detail_count'] == 0


if __name__ == '__main__':
    sys.exit(pytest.main([__file__, '-q']))
