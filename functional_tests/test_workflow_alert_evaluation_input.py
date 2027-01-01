#!/usr/bin/env python3
# test_workflow_alert_evaluation_input.py
"""
Functional test for whole-output workflow alert evaluation.
Version: 1.0.322
Implemented in: 1.0.322

This test ensures that workflow alert rules read each task's whole output and the run's whole
final reply: a model judged rule is judged on its own scope's output, sent whole, or it is not
judged at all, with a typed reason saved on the run and shown on the run's activity page. It also
covers the rules scoped to one task or to any task, which read no task text before this fix
because the runner's task results are flat and hold only a short preview.

The run shapes are those of saved beta runs, scrubbed: the flat task results a run record keeps,
and a three-task run whose outputs measured 8,489, 11,604 and 9,016 characters.
"""

import ast
import json
import logging
from pathlib import Path
import sys
import types
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / 'application' / 'single_app'
sys.path.insert(0, str(APP))

from functions_workflow_alert_safety import (  # noqa: E402
    WORKFLOW_ALERT_EVALUATION_ERROR_CODE,
    WORKFLOW_ALERT_EVALUATOR_UNAVAILABLE_CODE,
    WORKFLOW_ALERT_INPUT_EXCEEDS_MODEL_CODE,
    WORKFLOW_ALERT_INPUT_EXCEEDS_MODEL_MESSAGE,
    WORKFLOW_ALERT_REGEX_TEXT_LIMIT_CODE,
    WORKFLOW_ALERT_REGEX_TEXT_LIMIT_MESSAGE,
    sanitize_workflow_alert_decision,
    sanitize_workflow_alert_record,
)
from functions_workflow_alerts import (  # noqa: E402
    WORKFLOW_ALERT_REGEX_TEXT_LIMIT,
    WorkflowAlertInputExceedsModel,
    build_model_evaluation_prompt,
    build_model_evaluation_sections,
    build_workflow_alert_facts,
    evaluate_workflow_alert_rules,
    normalize_alert_rules,
    summarize_alert_decision,
)
from functions_workflow_answer_check import run_points_to_confirm  # noqa: E402
from functions_workflow_policy_errors import WorkflowContextBudgetError  # noqa: E402

DECIDING = 'One shelter is at 96 percent of its adjusted capacity.'
# The measured three-task run: the deciding sentence sits at the end of the last task.
TASK_LENGTHS = (8489, 11604, 9016)


def load_runner_functions(names, namespace):
    """Load named runner functions from source, with the collaborators the test supplies."""
    tree = ast.parse((APP / 'functions_workflow_runner.py').read_text(encoding='utf-8-sig'))
    functions = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
    assert {node.name for node in functions} == set(names)
    module = ast.Module(body=functions, type_ignores=[])
    exec(compile(module, 'functions_workflow_runner.py', 'exec'), namespace)
    return namespace


def runner_task_results():
    """Task results as the runner's task sequence holds them, before the merge."""
    texts = []
    for index, length in enumerate(TASK_LENGTHS):
        body = f'Task {index + 1} report. ' + ('x' * length)
        if index == len(TASK_LENGTHS) - 1:
            body = body[:length - len(DECIDING) - 1] + ' ' + DECIDING
        texts.append(body[:length])
    return [
        {
            'task': {'id': f'task_{index + 1}', 'name': f'Shelter step {index + 1}', 'order': index + 1},
            'status': 'succeeded', 'attempt_count': 1, 'error': '',
            'result': {'reply': text},
        }
        for index, text in enumerate(texts)
    ]


def merge(task_results):
    namespace = load_runner_functions({'_merge_workflow_task_execution_results'}, {
        'task_answer_note': lambda result: '',
        '_build_response_preview': lambda text, max_length=220: str(text or '')[:max_length],
        '_merge_token_usage_summaries': lambda items: {},
        'WORKFLOW_FAILURE_FIELDS': (),
        'workflow_run_outcome': lambda items: {},
        'run_points_to_confirm': run_points_to_confirm,
    })
    return namespace['_merge_workflow_task_execution_results'](task_results)


def workflow_with(rules, on_error='skip'):
    return {
        'id': 'workflow-1', 'name': 'Shelter capacity check', 'alert_mode': 'rules',
        'alert_rules': normalize_alert_rules(rules),
        'alert_evaluation': {'on_error': on_error},
    }


def model_rule(rule_id='m1', scope=None, severity='high'):
    return {
        'id': rule_id, 'name': f'Rule {rule_id}', 'severity': severity, 'scope': scope or {'type': 'final'},
        'condition': {'type': 'model_evaluation', 'prompt': 'a shelter is over 90 percent of capacity'},
    }


def test_merged_run_carries_each_whole_task_output_for_alerts():
    """The merge keeps a flat saved list and a whole-output list for this run's rules only."""
    merged = merge(runner_task_results())
    saved = merged['task_results']
    assert all('result' not in item and 'task' not in item for item in saved), 'saved task results are flat'
    assert all(len(item['response_preview']) <= 220 for item in saved)
    outputs = merged['alert_task_outputs']
    assert [len(item['output']) for item in outputs] == list(TASK_LENGTHS)
    assert outputs[-1]['output'].endswith(DECIDING)
    assert [item['task_id'] for item in outputs] == ['task_1', 'task_2', 'task_3']
    assert len(merged['reply']) > 29000 and merged['reply'].rstrip().endswith(DECIDING)


def test_task_scopes_read_the_whole_task_output():
    """A rule scoped to one task, or to any task, reads that task's whole output."""
    merged = merge(runner_task_results())
    workflow = workflow_with([
        {'id': 't3', 'name': 'Task 3 text', 'severity': 'high', 'scope': {'type': 'task', 'task_id': 'task_3'},
         'condition': {'type': 'text_match', 'mode': 'contains_any', 'values': ['96 percent']}},
    ])
    facts = build_workflow_alert_facts(workflow, {'status': 'completed', 'success': True}, merged)
    assert [item['task_id'] for item in facts['task_outputs']] == ['task_1', 'task_2', 'task_3']
    decision = evaluate_workflow_alert_rules(workflow, facts)
    assert decision['should_alert'] is True

    status_workflow = workflow_with([
        {'id': 's1', 'name': 'Task 2 failed', 'severity': 'high', 'scope': {'type': 'task', 'task_id': 'task_2'},
         'condition': {'type': 'task_status', 'statuses': ['failed']}},
        {'id': 'n1', 'name': 'Nothing from any task', 'severity': 'high', 'scope': {'type': 'any_task'},
         'condition': {'type': 'no_output'}},
    ])
    failed = runner_task_results()
    failed[1].update(status='failed', error='timeout', result={})
    facts = build_workflow_alert_facts(status_workflow, {'status': 'completed', 'success': True}, merge(failed))
    decision = evaluate_workflow_alert_rules(status_workflow, facts)
    assert [match['rule_id'] for match in decision['matched_rules']] == ['s1'], 'no_output no longer always fires'


def test_saved_preview_is_never_judged_in_place_of_the_output():
    """Without the runner's whole outputs, rules read nothing rather than a 220-character preview."""
    workflow = workflow_with([model_rule()])
    facts = build_workflow_alert_facts(
        workflow,
        {'status': 'completed', 'response_preview': 'Shelter step 1 ...',
         'task_results': [{'task_id': 'task_1', 'task_name': 'Shelter step 1', 'response_preview': 'x' * 220}]},
        {},
    )
    assert facts['final_output'] == '' and facts['task_outputs'] == []


def test_model_judged_rule_reads_the_whole_final_output():
    """The three-task run's last sentence reaches the model whole; nothing is cut."""
    merged = merge(runner_task_results())
    workflow = workflow_with([model_rule()])
    facts = build_workflow_alert_facts(workflow, {'status': 'completed', 'success': True}, merged)
    prompts = []

    def evaluator(prompt):
        prompts.append(prompt)
        return json.dumps({'results': [{'rule_id': 'm1', 'matched': DECIDING in prompt, 'reason': 'Over 90.'}]})

    decision = evaluate_workflow_alert_rules(workflow, facts, model_evaluator=evaluator)
    assert merged['reply'] in prompts[0]
    assert decision['should_alert'] is True
    state = decision['model_evaluation']
    assert state['state'] == 'judged'
    assert state['input'] == {'sections': 1, 'characters': len(merged['reply'])}
    assert decision['unevaluated_rules'] == []


def test_each_rule_lists_only_its_own_scope():
    """Two rules on different tasks share one call; each names only its own sections."""
    merged = merge(runner_task_results())
    rules = normalize_alert_rules([
        model_rule('a', {'type': 'task', 'task_id': 'task_1'}),
        model_rule('b', {'type': 'task', 'task_id': 'task_3'}),
        model_rule('c', {'type': 'task', 'task_id': 'missing'}),
    ])
    workflow = {'id': 'w', 'name': 'w', 'alert_mode': 'rules', 'alert_rules': rules}
    facts = build_workflow_alert_facts(workflow, {'status': 'completed'}, merged)
    sections, by_rule = build_model_evaluation_sections(rules, facts)
    assert [section['label'] for section in sections] == ['Shelter step 1', 'Shelter step 3']
    assert by_rule == {'a': ['S1'], 'b': ['S2'], 'c': []}
    prompt = build_model_evaluation_prompt(rules, facts)
    assert '- rule_id: a\n  sections: S1\n' in prompt
    assert '- rule_id: b\n  sections: S2\n' in prompt
    assert '- rule_id: c\n  sections: (none: no output in this scope)\n' in prompt
    assert 'Judge each condition only on its own listed sections.' in prompt


@pytest.mark.parametrize('on_error', ['skip', 'alert'])
def test_output_too_long_for_the_model_is_not_judged(on_error):
    """A request over the model's budget is never sent in part: the rule is recorded as not judged."""
    merged = merge(runner_task_results())
    workflow = workflow_with([model_rule()], on_error=on_error)
    facts = build_workflow_alert_facts(workflow, {'id': 'run', 'status': 'completed', 'success': True}, merged)
    audit = {'input_tokens': 9100, 'input_budget_tokens': 7936, 'limit_status': 'unknown', 'decision': 'blocked'}

    def evaluator(prompt):
        raise WorkflowAlertInputExceedsModel(audit)

    decision = sanitize_workflow_alert_decision(
        evaluate_workflow_alert_rules(workflow, facts, model_evaluator=evaluator)
    )
    state = decision['model_evaluation']
    assert state['state'] == 'not_judged'
    assert state['error_code'] == WORKFLOW_ALERT_INPUT_EXCEEDS_MODEL_CODE
    assert state['error'] == WORKFLOW_ALERT_INPUT_EXCEEDS_MODEL_MESSAGE
    assert state['input'] == {
        'sections': 1, 'characters': len(merged['reply']),
        'input_tokens': 9100, 'input_budget_tokens': 7936, 'limit_status': 'unknown',
    }
    assert decision['unevaluated_rules'] == [{
        'rule_id': 'm1', 'rule_name': 'Rule m1', 'condition_type': 'model_evaluation',
        'reason_code': WORKFLOW_ALERT_INPUT_EXCEEDS_MODEL_CODE, 'reason': WORKFLOW_ALERT_INPUT_EXCEEDS_MODEL_MESSAGE,
    }]
    assert decision['should_alert'] is (on_error == 'alert')
    if on_error == 'alert':
        match = decision['matched_rules'][0]
        assert (match['category'], match['source'], match['reason_code'], match['reason']) == (
            'failure', 'model_evaluation_not_judged',
            WORKFLOW_ALERT_INPUT_EXCEEDS_MODEL_CODE, WORKFLOW_ALERT_INPUT_EXCEEDS_MODEL_MESSAGE,
        )
    else:
        assert summarize_alert_decision(decision) == 'No alert rule matched this run; 1 rule was not checked.'


def test_failed_and_unavailable_evaluators_are_typed():
    """An evaluation error and a missing evaluator are each recorded with their own code."""
    workflow = workflow_with([model_rule()])
    facts = build_workflow_alert_facts(workflow, {'status': 'completed'}, {'reply': 'All shelters below 85%.'})

    def broken(prompt):
        raise RuntimeError('endpoint down')

    failed = evaluate_workflow_alert_rules(workflow, facts, model_evaluator=broken)
    assert failed['model_evaluation']['state'] == 'not_judged'
    assert failed['unevaluated_rules'][0]['reason_code'] == WORKFLOW_ALERT_EVALUATION_ERROR_CODE
    missing = evaluate_workflow_alert_rules(workflow, facts, model_evaluator=None)
    assert missing['unevaluated_rules'][0]['reason_code'] == WORKFLOW_ALERT_EVALUATOR_UNAVAILABLE_CODE
    assert missing['should_alert'] is False


def test_output_text_searches_the_whole_text_and_regex_is_whole_or_not_checked():
    """Contains reads past the old 20,000-character cut; a regex never searches part of a text."""
    long_text = ('y' * 25000) + ' penalty applies'
    workflow = workflow_with([
        {'id': 'c1', 'name': 'Contains', 'severity': 'high',
         'condition': {'type': 'text_match', 'mode': 'contains_any', 'values': ['penalty']}},
    ])
    facts = build_workflow_alert_facts(workflow, {'status': 'completed'}, {'reply': long_text})
    assert evaluate_workflow_alert_rules(workflow, facts)['should_alert'] is True

    regex_workflow = workflow_with([
        {'id': 'r1', 'name': 'Pattern', 'severity': 'high',
         'condition': {'type': 'text_match', 'mode': 'regex', 'pattern': r'pen\w+'}},
    ])
    within = build_workflow_alert_facts(regex_workflow, {'status': 'completed'}, {'reply': long_text})
    assert evaluate_workflow_alert_rules(regex_workflow, within)['should_alert'] is True
    too_long = build_workflow_alert_facts(
        regex_workflow, {'status': 'completed'}, {'reply': ('y' * WORKFLOW_ALERT_REGEX_TEXT_LIMIT) + ' penalty'},
    )
    decision = sanitize_workflow_alert_decision(evaluate_workflow_alert_rules(regex_workflow, too_long))
    assert decision['should_alert'] is False
    assert decision['unevaluated_rules'] == [{
        'rule_id': 'r1', 'rule_name': 'Pattern', 'condition_type': 'text_match',
        'reason_code': WORKFLOW_ALERT_REGEX_TEXT_LIMIT_CODE, 'reason': WORKFLOW_ALERT_REGEX_TEXT_LIMIT_MESSAGE,
    }]


def test_saved_decision_keeps_typed_state_and_counts_only():
    """The run record keeps the state, rule ids and counts; projections keep only reviewed codes."""
    saved = []
    namespace = load_runner_functions(
        {'_record_workflow_alert_decision', '_saved_model_evaluation_state'},
        {
            'sanitize_workflow_alert_decision': sanitize_workflow_alert_decision,
            'summarize_alert_decision': summarize_alert_decision,
            '_save_workflow_run_record': lambda workflow, run: saved.append(json.loads(json.dumps(run))),
            'log_event': Mock(), 'logging': logging,
        },
    )
    decision = {
        'should_alert': False, 'mode': 'rules', 'matched_rules': [],
        'unevaluated_rules': [{'rule_id': 'm1', 'rule_name': 'Rule m1', 'condition_type': 'model_evaluation',
                               'reason_code': WORKFLOW_ALERT_INPUT_EXCEEDS_MODEL_CODE}],
        'model_evaluation': {
            'used': True, 'state': 'not_judged', 'error': WORKFLOW_ALERT_INPUT_EXCEEDS_MODEL_MESSAGE,
            'error_code': WORKFLOW_ALERT_INPUT_EXCEEDS_MODEL_CODE, 'rule_ids': ['m1'], 'skipped_rule_ids': [],
            'input': {'sections': 1, 'characters': 29219, 'input_tokens': 9100, 'input_budget_tokens': 7936,
                      'limit_status': 'unknown', 'text': 'never saved'},
        },
    }
    run = {'id': 'run'}
    namespace['_record_workflow_alert_decision']({'id': 'w'}, run, decision)
    record = saved[-1]['alert_decision']
    assert record['summary'] == 'No alert rule matched this run; 1 rule was not checked.'
    assert record['model_evaluation'] == {
        'state': 'not_judged', 'rule_ids': ['m1'], 'skipped_rule_ids': [],
        'error_code': WORKFLOW_ALERT_INPUT_EXCEEDS_MODEL_CODE,
        'input': {'sections': 1, 'characters': 29219, 'input_tokens': 9100, 'input_budget_tokens': 7936,
                  'limit_status': 'unknown'},
    }
    projected = sanitize_workflow_alert_record({
        'alert_decision': {**record, 'unevaluated_rules': record['unevaluated_rules'] + [
            {'rule_id': 'x', 'reason_code': 'not_a_reviewed_code', 'reason': 'raw provider text'},
        ]},
    })['alert_decision']
    assert projected['unevaluated_rules'] == [{
        'rule_id': 'm1', 'rule_name': 'Rule m1', 'condition_type': 'model_evaluation',
        'reason_code': WORKFLOW_ALERT_INPUT_EXCEEDS_MODEL_CODE, 'reason': WORKFLOW_ALERT_INPUT_EXCEEDS_MODEL_MESSAGE,
    }]


def test_runner_evaluator_turns_a_blocked_budget_into_a_typed_refusal():
    """The evaluator's budget-guarded client refuses an oversized request; the refusal is typed."""
    audit = {'input_tokens': 9100, 'input_budget_tokens': 7936, 'decision': 'blocked'}

    class Completions:
        def create(self, **kwargs):
            raise WorkflowContextBudgetError(audit)

    client = types.SimpleNamespace(chat=types.SimpleNamespace(completions=Completions()))
    namespace = load_runner_functions({'_build_workflow_alert_model_evaluator'}, {
        'get_settings': lambda: {},
        '_resolve_model_workflow_client': lambda workflow, settings: (client, 'deployment', 'aoai'),
        'log_event': Mock(), 'logging': logging,
        '_extract_message_text': lambda content: content,
        'WorkflowContextBudgetError': WorkflowContextBudgetError,
        'WorkflowAlertInputExceedsModel': WorkflowAlertInputExceedsModel,
    })
    evaluate = namespace['_build_workflow_alert_model_evaluator']({'id': 'w'}, {})
    with pytest.raises(WorkflowAlertInputExceedsModel) as raised:
        evaluate('prompt')
    assert raised.value.audit == audit


def test_alert_evaluation_runs_inside_its_own_budget_scope():
    """The runner builds and calls the evaluator inside a budget scope, on a record of its own."""
    source = (APP / 'functions_workflow_runner.py').read_text(encoding='utf-8')
    body = source.split('def _create_workflow_priority_alert(', 1)[1].split('\ndef ', 1)[0]
    scope = body.split('with workflow_context_budget_scope(alert_budget_record):', 1)
    assert len(scope) == 2, 'the evaluator runs inside a budget scope'
    assert '_build_workflow_alert_model_evaluator(workflow, settings)' in scope[1].split('decision = sanitize')[0]
    assert 'evaluate_workflow_alert_rules(workflow, facts, model_evaluator=model_evaluator)' in scope[1]


def test_activity_page_reads_the_saved_alert_decision():
    """The run page reads the decision's summary and its unchecked rules, as text."""
    snapshot = (ROOT / 'application' / 'v2_ui' / 'src' / 'lib' / 'workflowActivitySnapshot.ts').read_text(encoding='utf-8')
    assert 'alert: normalizeAlert(run.alert_decision)' in snapshot
    assert 'decision.unevaluated_rules' in snapshot
    hero = (ROOT / 'application' / 'v2_ui' / 'src' / 'components' / 'workflowActivity' / 'WorkflowActivityHero.tsx').read_text(encoding='utf-8')
    assert 'data-testid="v2-workflow-activity-alert"' in hero
    assert 'v2-workflow-activity-alert-unchecked' in hero


if __name__ == '__main__':
    sys.exit(pytest.main([__file__, '-q']))
