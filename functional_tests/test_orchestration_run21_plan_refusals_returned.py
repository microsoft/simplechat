#!/usr/bin/env python3
# test_orchestration_run21_plan_refusals_returned.py
"""
Functional test for returning every refusal of the planner's own plan to the planner.
Version: 1.0.208
Implemented in: 1.0.158
Earlier-run source scope by reference in: 1.0.193

This test ensures that a plan the server refuses goes back to the planner whatever the
refusal's code is, that only the closed list of refusals no reply can change is not returned,
and that the correction allowance still bounds how often the planner is asked.

The first case is built from a real failed turn of test run 21 (case USFS-03, turn 3, build
1.0.139), read from the saved turn, its ledger and the telemetry of the deployed test
application. Identifiers and names are placeholders; the structure is the turn's own:

- the request was a follow-up with no documents selected, an earlier answer offered as a
  result, and a personal map action and a personal Document Search action in the catalog;
- the planner's first reply held an ``action_invoke`` step with ``document_read_mode`` and no
  ``document_ids``, refused as ``source_binding_invalid`` / ``source_binding_required``;
- the turn's ledger held one planner call of six, then ``ended`` / ``failed`` with that code
  and rule, and no finding: the planner was never asked again, and the person got no answer;
- the next turn's accepted plan for the same action is the corrected reply used here: the
  action step with ``execution_intent`` ``operate`` and the earlier answer bound as an input,
  then a compose step bound to the action's ``prepared`` output.

The refused reply itself is not stored, so the first reply here is that accepted plan with the
one argument the refusal names.
"""

import importlib
import json
import os
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.app_stubs import stubbed_config  # noqa: E402
from test_support.orchestration_research import document_action_policy_module  # noqa: E402
from test_support.workflow_step_preparers import workflow_step_preparers  # noqa: E402


SETTINGS = {
    'enable_chat_orchestration': True,
    'enable_chat_orchestration_actions': True,
    'enable_semantic_kernel': True,
    # The harness defaults of the build the turn ran on.
    'enable_chat_orchestration_turn_ledger': True,
    'enable_chat_orchestration_sources_by_name': True,
}
MAP_ACTION = {
    'action_ref': 'personal:actor:map-action',
    'id': 'map-action',
    'name': 'map_action',
    'display_name': 'Map action',
    'description': 'Show features on a map.',
    'type': 'azure_maps_openlayers',
    'scope_type': 'personal',
    'scope_id': 'actor',
    'scope_label': 'Personal',
}
SEARCH_ACTION = {
    'action_ref': 'personal:actor:workspace-search',
    'id': 'workspace-search',
    'name': 'workspace_search',
    'display_name': 'Workspace search',
    'description': 'Search and read documents in my personal workspace.',
    'type': 'document_search',
    'scope_type': 'personal',
    'scope_id': 'actor',
    'scope_label': 'Personal',
}
CATALOG = [SEARCH_ACTION, MAP_ACTION]
EARLIER_ANSWER = 'earlier_track_sketch'
REQUEST = 'Show the tracks, review points, and legend on the map.'
# The turn's real ledger, planner entries only: what was recorded before this fix.
REAL_LEDGER_BEFORE = [
    {'kind': 'call', 'attempt': 1, 'ceiling': 6},
    {'kind': 'ended', 'outcome': 'failed', 'code': 'source_binding_invalid', 'rule': 'source_binding_required'},
]


@pytest.fixture(scope='module')
def modules():
    with stubbed_config(cognitive_services_scope='https://cognitiveservices.azure.com/.default'), patch.dict(
        sys.modules, {'functions_document_actions': document_action_policy_module()},
    ):
        loaded = SimpleNamespace(**{
            name: importlib.import_module(f'functions_orchestration_{name}')
            for name in ('registry', 'context', 'schema', 'planner', 'turn_ledger', 'result_contracts')
        })
        yield loaded


# Request-time services an external Gather step needs; the tests supply inert callables.
BINDINGS = {
    name: (lambda *args, **kwargs: None) for name in (
        'external_source_admission', 'external_source_preflight',
        'capture_external_source_configuration', 'external_source_authorizer',
    )
}


def binding(step_id=None, output_name=None, existing_result=None):
    return {
        'version': 'orchestration-input-binding-v1', 'step_id': step_id,
        'output_name': output_name, 'existing_result': existing_result,
    }


def accepted_plan():
    """The next turn's accepted plan for the same action, as the planner wrote it."""
    return {
        'steps': [
            {'capability_id': 'action_invoke', 'step_id': 'show_tracks_on_map',
             'arguments': {
                 'action_ref': MAP_ACTION['action_ref'], 'execution_intent': 'operate',
                 'task': 'Show the tracks, review points and legend on the map.',
             },
             'inputs': {'observation_track_plan': {
                 'binding': binding(existing_result=EARLIER_ANSWER), 'allow_partial': False,
             }},
             'outputs': [{'name': 'prepared', 'kind': 'structured-v1'}]},
            {'capability_id': 'compose', 'step_id': 'report_map_outcome',
             'arguments': {
                 'instruction': 'Report what the map shows.', 'knowledge_basis': 'sources',
                 'content_intent': 'substantive', 'response_policy': 'available_information',
             },
             'inputs': {'operation_result': {
                 'binding': binding('show_tracks_on_map', 'prepared'), 'allow_partial': True,
             }},
             'outputs': [{'name': 'answer', 'kind': 'markdown-v1'}], 'delivers': ['answer']},
        ],
        'deliverables': [{
            'id': 'answer', 'kind': 'answer', 'description': 'The map outcome.',
            'requested': 'explicit', 'status': 'planned',
        }],
        'final_response': binding('report_map_outcome', 'answer'),
    }


def refused_plan():
    """The refused shape: the action step with a document read purpose and no documents."""
    plan = accepted_plan()
    plan['steps'][0]['arguments']['document_read_mode'] = 'content'
    return plan


def earlier_answer(contracts):
    """An earlier turn's answer, offered to this request as a result."""
    text = 'An earlier answer.'
    completeness = contracts.Completeness(
        'complete', 1, 1, contracts.Coverage(1, 1, 'work_units'), 'valid',
        ('prepared_output_schema', 'authoritative_input_reads', contracts.NARRATIVE_READY_CHECK), (),
    )
    return contracts.ResultRef(
        contracts.ProducerIdentity('actor', 'conversation', 'earlier-run', 1, 'earlier-step', 'compose', '1'),
        'answer', 'markdown-v1', 'a' * 64, 'b' * 64, len(text.encode('utf-8')), 1, completeness,
        character_count=len(text),
    )


def plan_the_turn(modules, monkeypatch, replies, *, ledger=None, **options):
    """Plan the turn with the planner's replies in order. Returns (outcome, calls, records)."""
    replies = iter(replies)
    calls, records = [], []

    def complete(_client, _deployment, messages, *args, **kwargs):
        calls.append(messages)
        return json.dumps(next(replies)), None

    monkeypatch.setattr(modules.planner, 'resolve_planner_client', lambda settings: (None, 'planner'))
    monkeypatch.setattr(modules.planner, '_call_planner', complete)
    monkeypatch.setattr(
        modules.planner, 'log_event',
        lambda message, **kwargs: records.append((message, kwargs.get('extra') or {})),
    )
    context = modules.context.build_planner_context(REQUEST, actions=CATALOG)
    try:
        outcome = modules.planner.plan_request(
            REQUEST, context, 'conversation', 'actor', settings=SETTINGS,
            request_context={**BINDINGS, 'action_catalog': CATALOG},
            existing_results={EARLIER_ANSWER: earlier_answer(modules.result_contracts)},
            ledger=ledger, **options,
        )
    except modules.planner.PlannerError as error:
        outcome = error
    return outcome, calls, records


def planner_entries(ledger):
    """The planner's ledger entries, as the fields the real turn's ledger is compared on."""
    names = ('kind', 'attempt', 'ceiling', 'outcome', 'code', 'rule')
    return [
        {name: entry[name] for name in names if entry.get(name) is not None}
        for entry in ledger.entries() if entry.get('author') == 'planner'
    ]


def test_usfs03_refused_action_step_is_returned_and_the_corrected_plan_is_accepted(modules, monkeypatch):
    ledger = modules.turn_ledger.TurnLedger()
    outcome, calls, records = plan_the_turn(
        modules, monkeypatch, [refused_plan(), accepted_plan()], ledger=ledger,
    )

    # Before: one call, then the turn failed. Now the planner is asked again and its plan runs.
    assert len(calls) == 2
    kind, plan = outcome
    assert kind == 'plan'
    assert [step['capability_id'] for step in plan['steps']] == ['action_invoke', 'compose']
    assert 'document_read_mode' not in plan['steps'][0]['arguments']
    assert plan['steps'][0]['arguments']['execution_intent'] == 'operate'

    # What the planner was told: the refusal, by name, with the catalog's own fact about the
    # action. The action reference reaches it as the label it reads and writes.
    told = calls[1][-1]
    assert told['role'] == 'user'
    assert 'A document read purpose requires an exact document source binding.' in told['content']
    feedback = json.loads(told['content'].split('What was wrong, by name (correct every item listed): ', 1)[1])
    assert feedback['step'] == 'show_tracks_on_map'
    assert feedback['action_reads_workspace_documents'] is False
    assert feedback['document_arguments_the_step_has'] == ['document_read_mode']
    assert 'Remove document_read_mode' in feedback['correction']
    assert MAP_ACTION['action_ref'] not in json.dumps(calls[1])
    # The reply it is corrected on is its own.
    assert calls[1][-2]['role'] == 'assistant' and 'document_read_mode' in calls[1][-2]['content']

    # The record the real turn lacked.
    asked = [extra for message, extra in records if message.endswith('Asking the planner to correct a rejected plan.')]
    assert len(asked) == 1
    assert (asked[0]['validation_code'], asked[0]['validation_rule'], asked[0]['stage'], asked[0]['attempt']) == (
        'source_binding_invalid', 'source_binding_required', 'plan_normalization', 1,
    )
    assert not [message for message, _extra in records if message.endswith('The request could not be planned.')]

    # The ledger: the real turn's two entries, with the finding and the second call between.
    assert planner_entries(ledger) == [
        REAL_LEDGER_BEFORE[0],
        {'kind': 'finding', 'attempt': 1, 'ceiling': 6, 'outcome': 'asked_again',
         'code': 'source_binding_invalid', 'rule': 'source_binding_required'},
        {'kind': 'call', 'attempt': 2, 'ceiling': 6},
        {'kind': 'ended', 'attempt': 2, 'outcome': 'plan'},
    ]


def test_the_same_refusal_twice_ends_planning_within_the_allowance(modules, monkeypatch):
    ledger = modules.turn_ledger.TurnLedger()
    outcome, calls, _records = plan_the_turn(
        modules, monkeypatch, [refused_plan(), refused_plan(), accepted_plan()], ledger=ledger,
    )
    # Told the same thing twice, the planner is not asked a third time: the rule that bounds
    # every correction loop still holds, well inside the six calls one request may make.
    assert isinstance(outcome, modules.planner.PlannerError)
    assert (outcome.code, outcome.rule, outcome.stage) == (
        'source_binding_invalid', 'source_binding_required', 'plan_normalization',
    )
    assert len(calls) == 2
    assert [entry.get('outcome') for entry in planner_entries(ledger) if entry['kind'] == 'finding'] == [
        'asked_again', 'repeated',
    ]


@pytest.mark.parametrize('stage,check', [
    ('plan_normalization', 'normalize_plan'),
    ('plan_normalization', 'validate_plan_document_source_kinds'),
    ('selected_requirements', 'validate_plan_requirements'),
])
def test_a_refusal_code_no_list_names_is_returned_by_default(modules, monkeypatch, stage, check):
    real = getattr(modules.planner, check)
    refused = []

    def refuse_once(*args, **kwargs):
        if not refused:
            refused.append(True)
            raise modules.schema.PlanValidationError(
                'A check added after this list was written refused the plan.',
                code='refusal_added_later', rule='rule_added_later',
            )
        return real(*args, **kwargs)

    monkeypatch.setattr(modules.planner, check, refuse_once)
    outcome, calls, records = plan_the_turn(modules, monkeypatch, [accepted_plan(), accepted_plan()])

    assert modules.planner.plan_refusal_correctable('refusal_added_later', 'rule_added_later') is True
    assert len(calls) == 2 and outcome[0] == 'plan'
    assert 'A check added after this list was written refused the plan.' in calls[1][-1]['content']
    asked = [extra for message, extra in records if message.endswith('Asking the planner to correct a rejected plan.')]
    assert [(extra['validation_code'], extra['validation_rule'], extra['stage']) for extra in asked] == [
        ('refusal_added_later', 'rule_added_later', stage),
    ]


def test_the_refusals_no_reply_can_change_are_a_closed_named_list(modules):
    planner = modules.planner
    context_unavailable = planner.WORKFLOW_CONTEXT_UNAVAILABLE_RULE
    assert planner.UNCORRECTABLE_PLAN_REFUSALS == {
        ('workflow_blueprint_invalid', context_unavailable): 'workflow_context_unavailable',
        ('workflow_run_invalid', context_unavailable): 'workflow_context_unavailable',
        ('workflow_results_invalid', context_unavailable): 'workflow_context_unavailable',
        ('workflow_handoff_invalid', context_unavailable): 'workflow_context_unavailable',
        ('source_metadata_invalid', None): 'source_context_unavailable',
        ('plan_version_unsupported', None): 'server_plan_contract',
        ('legacy_plan', None): 'server_plan_contract',
        ('referenced_source_set_requires_restore', None): 'server_restores_sources',
    }
    for code, rule in planner.UNCORRECTABLE_PLAN_REFUSALS:
        assert planner.plan_refusal_correctable(code, rule) is False
    # The same workflow codes with a rule the plan broke go back, as before.
    for code in ('workflow_blueprint_invalid', 'workflow_run_invalid', 'workflow_results_invalid',
                 'workflow_handoff_invalid'):
        assert planner.plan_refusal_correctable(code, 'workflow_run_unknown') is True
    # What the allow list held, and what it did not.
    for code, rule in (
        ('deliverables_invalid', 'missing_final_response'), ('source_binding_required', 'document_sources_required'),
        ('source_binding_invalid', 'source_binding_required'), ('source_binding_invalid', 'document_limit_exceeded'),
        ('capability_unavailable', None), ('capability_unavailable', 'agent_unavailable'),
        ('capability_unavailable', 'action_unavailable'), ('merge_options_invalid', 'merge_options_invalid'),
        ('mapping_profile_required', 'merge_mapping_profile'), ('plan_budget_exceeded', 'plan_document_budget'),
        ('plan_invalid', None), ('source_unavailable', 'document_authorization_required'),
    ):
        assert planner.plan_refusal_correctable(code, rule) is True, (code, rule)
    # The allow list is gone: nothing decides by it any more.
    assert not hasattr(planner, 'REPAIRABLE_PLAN_CODES')
    assert not hasattr(planner, 'HANDOFF_REPAIRABLE_PLAN_CODES')


def test_a_refusal_no_reply_can_change_ends_planning_and_is_recorded_as_such(modules, monkeypatch):
    def unavailable(*args, **kwargs):
        raise modules.schema.PlanValidationError(
            'Document type metadata is unavailable.', code='source_metadata_invalid',
        )

    monkeypatch.setattr(modules.planner, 'validate_plan_document_source_kinds', unavailable)
    ledger = modules.turn_ledger.TurnLedger()
    outcome, calls, records = plan_the_turn(modules, monkeypatch, [accepted_plan(), accepted_plan()], ledger=ledger)

    assert isinstance(outcome, modules.planner.PlannerError) and outcome.code == 'source_metadata_invalid'
    assert len(calls) == 1
    assert not [message for message, _extra in records if 'correct a rejected plan' in message]
    assert [entry.get('outcome') for entry in planner_entries(ledger) if entry['kind'] == 'finding'] == [
        'not_correctable',
    ]


def test_a_question_about_an_earlier_source_set_still_reaches_the_route_at_once(modules, monkeypatch):
    replies = iter([{
        'kind': 'elicitation', 'message': 'Which sources should I use?',
        'clarification_context': {'reason': 'source_selection', 'document_ids': []},
    }])
    calls = []

    def complete(_client, _deployment, messages, *args, **kwargs):
        calls.append(messages)
        return json.dumps(next(replies)), None

    monkeypatch.setattr(modules.planner, 'resolve_planner_client', lambda settings: (None, 'planner'))
    monkeypatch.setattr(modules.planner, '_call_planner', complete)
    context = modules.context.build_planner_context(REQUEST, actions=CATALOG)
    context['request_resolution'] = {'message_ids': ['earlier-message']}
    context['earlier_runs'] = {'runs': [{
        'source_message_ids': ['earlier-message'],
        'source_scope': {'state': 'stated', 'source_count': 2, 'document_count': 2},
    }]}
    with pytest.raises(modules.planner.PlannerError) as caught:
        modules.planner.plan_request(
            REQUEST, context, 'conversation', 'actor', settings=SETTINGS,
            request_context={**BINDINGS, 'action_catalog': CATALOG},
        )
    # The route asks the person on exactly this code, offering what the named turn read.
    assert caught.value.code == 'referenced_source_set_requires_restore'
    assert len(calls) == 1


def test_a_question_where_none_may_be_asked_is_returned_for_a_plan(modules, monkeypatch):
    question = {'kind': 'elicitation', 'message': 'Which map layer?'}
    ledger = modules.turn_ledger.TurnLedger()
    outcome, calls, records = plan_the_turn(
        modules, monkeypatch, [question, accepted_plan()], ledger=ledger, allow_elicitation=False,
    )
    assert len(calls) == 2 and outcome[0] == 'plan'
    assert 'no elicitation is allowed' in calls[1][-1]['content']
    assert [message for message, _extra in records if message.endswith('Discarding a question where none may be asked.')]
    assert {'kind': 'finding', 'attempt': 1, 'ceiling': 6, 'outcome': 'asked_again',
            'code': 'plan_structure_invalid', 'rule': 'elicitation_not_allowed'} in planner_entries(ledger)

    # Asked for a plan once, a planner that asks again ends planning as before.
    outcome, calls, _records = plan_the_turn(
        modules, monkeypatch, [question, question, accepted_plan()], allow_elicitation=False,
    )
    assert isinstance(outcome, modules.planner.PlannerError) and outcome.reason == 'repeated_elicitation'
    assert len(calls) == 2


def _normalize(modules, plan, *, actions=CATALOG, capabilities=('action_invoke', 'compose'), **options):
    return modules.schema.normalize_plan(
        plan, 'conversation', 'actor', settings=SETTINGS, actions=actions,
        available_capability_ids=list(capabilities),
        existing_results={EARLIER_ANSWER: earlier_answer(modules.result_contracts)}, **options,
        workflow_step_preparers=workflow_step_preparers(),
    )


def test_a_binding_refusal_names_the_step_and_what_the_action_reads(modules):
    schema = modules.schema
    # A document read purpose on an action that reads no documents: remove it.
    with pytest.raises(schema.PlanValidationError) as caught:
        _normalize(modules, refused_plan())
    error = caught.value
    assert (error.code, error.rule) == ('source_binding_invalid', 'source_binding_required')
    assert error.feedback['action_reads_workspace_documents'] is False
    assert 'Remove document_read_mode' in error.feedback['correction']

    # The same purpose on a Document Search action: the documents are what is missing.
    plan = refused_plan()
    plan['steps'][0]['arguments'].update(action_ref=SEARCH_ACTION['action_ref'], execution_intent='gather')
    with pytest.raises(schema.PlanValidationError) as caught:
        _normalize(modules, plan)
    error = caught.value
    assert (error.code, error.rule) == ('source_binding_invalid', 'source_binding_required')
    assert error.feedback['action_reads_workspace_documents'] is True
    assert 'Add the exact document IDs' in error.feedback['correction']

    # Documents bound to an action that reads none.
    plan = accepted_plan()
    plan['steps'][0]['arguments']['document_ids'] = ['document-1']
    with pytest.raises(schema.PlanValidationError) as caught:
        _normalize(modules, plan, authorized_document_ids=['document-1'])
    error = caught.value
    assert (error.code, error.rule) == ('source_binding_invalid', 'action_document_reader_required')
    assert error.feedback['step'] == 'show_tracks_on_map'
    assert error.feedback['document_arguments_the_step_has'] == ['document_ids']
    # Diagnostics stay content-free: the step is a hash there, and a name only for the planner.
    assert 'show_tracks_on_map' not in json.dumps(error.diagnostics)


def test_a_name_the_request_does_not_offer_is_told_with_the_names_it_does(modules):
    schema = modules.schema
    plan = accepted_plan()
    plan['steps'][0]['arguments']['action_ref'] = 'personal:actor:another-action'
    with pytest.raises(schema.PlanValidationError) as caught:
        _normalize(modules, plan)
    error = caught.value
    assert (error.code, error.rule) == ('capability_unavailable', 'action_unavailable')
    assert error.feedback == {
        'step': 'show_tracks_on_map', 'action_ref_the_step_names': 'personal:actor:another-action',
        'action_refs_this_request_offers': [SEARCH_ACTION['action_ref'], MAP_ACTION['action_ref']],
    }

    plan = accepted_plan()
    plan['steps'][0]['capability_id'] = 'web_search'
    with pytest.raises(schema.PlanValidationError) as caught:
        _normalize(modules, plan)
    error = caught.value
    assert (error.code, error.rule) == ('capability_unavailable', None)
    assert error.feedback == {
        'step': 'show_tracks_on_map', 'capability_the_step_names': 'web_search',
        'capabilities_this_request_offers': ['action_invoke', 'compose'],
    }

    plan = accepted_plan()
    plan['steps'][0] = {
        'capability_id': 'agent_invoke', 'step_id': 'show_tracks_on_map',
        'arguments': {'agent_name': 'an agent nobody offered', 'task': 'Show the tracks.'},
    }
    with pytest.raises(schema.PlanValidationError) as caught:
        modules.schema.normalize_plan(
            plan, 'conversation', 'actor', settings=SETTINGS, agent_names=['specialist'],
            available_capability_ids=['agent_invoke', 'compose'],
            workflow_step_preparers=workflow_step_preparers(),
        )
    error = caught.value
    assert (error.code, error.rule) == ('capability_unavailable', 'agent_unavailable')
    assert error.feedback == {
        'step': 'show_tracks_on_map', 'agent_the_step_names': 'an agent nobody offered',
        'agents_this_request_offers': ['specialist'],
    }


def test_a_plan_over_a_budget_is_told_to_hand_off_only_when_hand_off_is_offered(modules):
    planner, schema = modules.planner, modules.schema
    # The plan-wide step budget is the one budget that names hand-off (from 1.0.208 the
    # calculation document rule is gone).
    error = schema.PlanValidationError(
        'The complete plan exceeds the available step budget.',
        code=schema.PLAN_BUDGET_EXCEEDED_CODE, rule='plan_step_budget',
        feedback={'steps_in_the_plan': 12, 'steps_a_plan_may_have': 8},
    )
    offered = planner.plan_repair_message(error)
    assert 'workflow_handoff' in offered and offered == planner.plan_repair_message(error, handoff_offered=True)
    not_offered = planner.plan_repair_message(error, handoff_offered=False)
    assert 'workflow_handoff' not in not_offered
    assert 'Hand-off is not available for this request.' in not_offered
    assert '"steps_a_plan_may_have": 8' in not_offered


if __name__ == '__main__':
    sys.exit(pytest.main([__file__, '-q']))
