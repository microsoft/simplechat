#!/usr/bin/env python3
# test_orchestration_waiting_run_holdings.py
"""
Functional test for what a saved orchestration run is bound to.
Version: 1.0.423
Implemented in: 1.0.423

A saved run is bound to what it is (its plan and request) and to what it holds (its model, the
agents and actions its steps name, and the settings it runs under). This test ensures that:
1. Reading an unchanged agent or action twice gives one digest, and every catalog field is placed
   as part of the definition or as a label.
2. Every capability whose step names an agent or an action is a holding.
3. A change to anything else around a waiting run, such as a saved memory, does not end it: at a
   scheduler tick, at a clicked retry and at the start of the attempt that follows.
4. A change to something it holds ends it with a code that says which kind, and no retry that
   could not work is offered.
5. A run saved before 1.0.423 keeps the comparison it was saved with.

Real routes, leases, checkpoints, scheduler ticks and retained results run. Only storage transport,
model calls and what the gather steps read are doubled.
"""

import ast
import importlib
import os
import sys
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_orchestration_dependency_recovery import durable, fail_first  # noqa: E402,F401
from test_orchestration_dependency_runtime import compose, runtime  # noqa: E402,F401
from test_support.orchestration_recovery import RECOVERY_AGENT, RecoveryFixture, frames  # noqa: E402
from test_support.versioning import assert_app_version_at_least  # noqa: E402

APP = Path(__file__).resolve().parents[1] / 'application' / 'single_app'
RUN_ID = 'recovery-run'
OLD_MEMORY = 'Answer in short paragraphs.'
NEW_MEMORY = 'Put the site name first.'
OTHER_AGENT = {**RECOVERY_AGENT, 'id': 'agent2', 'name': 'OtherAgent', 'catalog_key': 'global:global:agent2'}
ACTION = {
    'action_ref': 'action:v1:personal:b3duZXI:YWN0aW9uMQ', 'id': 'action1', 'name': 'lookup',
    'display_name': 'Lookup', 'description': 'Finds a record.', 'type': 'openapi',
    'scope_type': 'personal', 'scope_id': 'owner', 'scope_label': 'Personal',
}


def test_version_includes_run_holdings():
    assert_app_version_at_least('1.0.423')


# ---------------------------------------------------------------------------------------------
# What is held
# ---------------------------------------------------------------------------------------------

def _plan(*steps, final='answer'):
    return {
        'steps': [
            {'step_id': f'step{index}', 'capability_id': capability, 'arguments': arguments, 'enabled': enabled}
            for index, (capability, arguments, enabled) in enumerate(steps)
        ],
        'final_response': final,
    }


def _context(**changes):
    return SimpleNamespace(**{
        'binding_contract': None, 'user_message': 'Do the work.',
        'model_context': {'model_id': 'm1', 'endpoint_id': 'e1', 'provider': 'openai', 'model_deployment': 'd1'},
        'memory_context': {'context_messages': [{'role': 'system', 'content': OLD_MEMORY}]},
        'agent_catalog': [deepcopy(RECOVERY_AGENT), deepcopy(OTHER_AGENT)],
        'action_catalog': [deepcopy(ACTION)],
        **changes,
    })


PLAN = _plan(
    ('agent_invoke', {'agent_name': 'RecoveryAgent', 'task': 'T'}, True),
    ('action_invoke', {'action_ref': ACTION['action_ref'], 'task': 'T'}, True),
    ('agent_invoke', {'agent_name': 'OtherAgent', 'task': 'T'}, False),
)
SETTINGS = {'enable_user_workspace': True}


def _saved(checkpoints, context=None, plan=PLAN, settings=SETTINGS):
    context = context or _context()
    return {
        'execution_binding': checkpoints.context_binding(context, plan, settings),
        'binding_contract': checkpoints.BINDING_CONTRACT,
        'execution_holdings': checkpoints.run_holdings(context, plan, settings),
    }


def _refusal(checkpoints, record, context, plan=PLAN, settings=SETTINGS):
    try:
        checkpoints.check_run_binding(record, context, plan, settings, stage='test')
    except checkpoints.CheckpointError as exc:
        return exc.code, getattr(exc, 'holding_changes', None)
    return None


def test_a_run_holds_the_agents_and_actions_its_enabled_steps_name(runtime):  # noqa: F811
    holdings = runtime.checkpoints.run_holdings(_context(), PLAN, SETTINGS)
    assert [(item['kind'], item['ref']) for item in holdings] == [
        ('model', 'model'), ('action', ACTION['action_ref']), ('agent', 'RecoveryAgent'), ('settings', 'settings'),
    ]
    assert all(len(item['digest']) == 64 for item in holdings)


@pytest.mark.parametrize('name, changes', [
    ('memory added', {'memory_context': {'context_messages': [{'content': OLD_MEMORY}, {'content': NEW_MEMORY}]}}),
    ('memory removed', {'memory_context': None}),
    ('an agent no enabled step names is edited', {
        'agent_catalog': [RECOVERY_AGENT, {**OTHER_AGENT, 'instructions': 'Other.'}]}),
    ('an agent no enabled step names is removed', {'agent_catalog': [RECOVERY_AGENT]}),
    ('an agent is added', {'agent_catalog': [RECOVERY_AGENT, OTHER_AGENT, {**OTHER_AGENT, 'id': 'a3', 'name': 'Third'}]}),
    ('the agents are listed in another order', {'agent_catalog': [OTHER_AGENT, RECOVERY_AGENT]}),
    ('an action is added', {'action_catalog': [ACTION, {**ACTION, 'action_ref': 'other', 'id': 'other'}]}),
    ('the held agent has another icon and label', {
        'agent_catalog': [{**RECOVERY_AGENT, 'icon': {'value': 'bi-star'}, 'display_name': 'New label'}, OTHER_AGENT]}),
    ('the held action has another label', {'action_catalog': [{**ACTION, 'display_name': 'New label'}]}),
])
def test_what_a_run_does_not_hold_never_ends_it(runtime, name, changes):  # noqa: F811
    checkpoints = runtime.checkpoints
    record, now = _saved(checkpoints), _context(**deepcopy(changes))
    assert _refusal(checkpoints, record, now) is None, name
    for step in PLAN['steps'][:2]:
        # A step finished before the change is still that step after it.
        assert _step_stamp(checkpoints, step, now) == _step_stamp(checkpoints, step, _context()), name


def _step_stamp(checkpoints, step, context):
    context.task_results, context.result_aliases = {}, {}
    context.composition_profiles, context.execution_manifest = {}, []
    return checkpoints.step_input_fingerprint(
        {**step, 'inputs': {}, 'outputs': [], 'role': 'gather'}, context, None, settings=SETTINGS,
    )


@pytest.mark.parametrize('changes, settings, code, finding', [
    ({'agent_catalog': [{**RECOVERY_AGENT, 'instructions': 'New.'}]}, SETTINGS, 'agent_changed', ('agent', 'replaced')),
    ({'agent_catalog': [{**RECOVERY_AGENT, 'actions_to_load': ['a']}]}, SETTINGS, 'agent_changed', ('agent', 'replaced')),
    ({'agent_catalog': [OTHER_AGENT]}, SETTINGS, 'agent_changed', ('agent', 'withdrawn')),
    # Two agents of one name: the step refuses to choose, so the run no longer has the one it named.
    ({'agent_catalog': [RECOVERY_AGENT, {**OTHER_AGENT, 'name': 'RecoveryAgent'}]}, SETTINGS,
     'agent_changed', ('agent', 'withdrawn')),
    ({'action_catalog': [{**ACTION, 'type': 'sql'}]}, SETTINGS, 'action_changed', ('action', 'replaced')),
    ({'action_catalog': []}, SETTINGS, 'action_changed', ('action', 'withdrawn')),
    ({'model_context': {'model_id': 'm2'}}, SETTINGS, 'model_routing_changed', ('model', 'replaced')),
    ({}, {'enable_user_workspace': False}, 'settings_changed', ('settings', 'replaced')),
])
def test_a_change_to_what_a_run_holds_ends_it_by_kind(runtime, changes, settings, code, finding):  # noqa: F811
    checkpoints = runtime.checkpoints
    refusal = _refusal(checkpoints, _saved(checkpoints), _context(**deepcopy(changes)), settings=settings)
    assert refusal == (code, [{'kind': finding[0], 'change': finding[1]}])


def test_a_different_plan_or_request_is_not_the_saved_run(runtime):  # noqa: F811
    checkpoints = runtime.checkpoints
    record = _saved(checkpoints)
    assert _refusal(checkpoints, record, _context(user_message='Other work.')) == ('recovery_changed', None)
    assert _refusal(checkpoints, record, _context(), plan={**PLAN, 'final_response': 'other'})[0] == 'recovery_changed'
    # Also when something it holds changed with it, and when the saved holdings are not the ones hashed.
    assert _refusal(checkpoints, record, _context(user_message='Other work.', agent_catalog=[]))[0] == 'recovery_changed'
    forged = {**record, 'execution_holdings': checkpoints.run_holdings(_context(agent_catalog=[]), PLAN, SETTINGS)}
    assert _refusal(checkpoints, forged, _context(agent_catalog=[]))[0] == 'recovery_changed'


def test_a_role_gated_action_is_read_the_same_with_and_without_the_role(runtime):  # noqa: F811
    """The scheduler holds no app role, so it is never offered such an action (0.261.476)."""
    checkpoints = runtime.checkpoints
    gated = {**ACTION, 'type': checkpoints.CONTROL_CENTER_ACTION_TYPE}
    record = _saved(checkpoints, _context(action_catalog=[gated]))
    assert _refusal(checkpoints, record, _context(action_catalog=[])) is None


def test_every_capability_that_names_an_agent_or_action_is_a_holding(runtime):  # noqa: F811
    """By the registry's own declarations: the arguments, and the gate that needs a catalog."""
    named, gated = {}, set()
    for capability in runtime.registry.CAPABILITY_REGISTRY:
        for argument in (capability.get('inputs') or {}).get('properties') or {}:
            if argument in ('agent_name', 'action_ref'):
                named[capability['id']] = argument
        gate = capability.get('request_gate')
        if gate in (runtime.registry._agent_request_gate, runtime.registry._action_request_gate):
            gated.add(capability['id'])
    held = {capability: argument for capability, (_, argument) in runtime.checkpoints.HOLDING_ARGUMENTS.items()}
    assert held == named and set(held) == gated


def test_only_known_code_reads_the_catalogs_of_a_run():
    """Every module that reads a running context's catalogs, so a new use is looked at here.

    The adapters run the two steps that name an entry. The others read the entry such a step names,
    or hand the catalogs to the check that a plan only names what is offered.
    """
    readers = set()
    for path in APP.glob('functions_orchestration_*.py'):
        for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
            if isinstance(node, ast.Attribute) and node.attr in ('agent_catalog', 'action_catalog'):
                if isinstance(node.ctx, ast.Load):
                    readers.add(path.name)
            elif isinstance(node, ast.Call) and getattr(node.func, 'id', '') in ('getattr', '_ctx'):
                if len(node.args) > 1 and isinstance(node.args[1], ast.Constant) and node.args[1].value in (
                    'agent_catalog', 'action_catalog',
                ):
                    readers.add(path.name)
    assert readers == {
        'functions_orchestration_actions.py', 'functions_orchestration_adapters.py',
        'functions_orchestration_checkpoints.py', 'functions_orchestration_executor.py',
        'functions_orchestration_field_requests.py', 'functions_orchestration_recovery.py',
        'functions_orchestration_result_runtime.py',
    }


# ---------------------------------------------------------------------------------------------
# Runs saved before 1.0.423
# ---------------------------------------------------------------------------------------------

# Taken from 1.0.419 (42c51183e) for exactly these inputs. They must never change: a run saved by
# an earlier version is compared with the hash that version wrote.
BEFORE_UPGRADE_BINDING = 'ec44752cbed71197572d7e21c1bb7fb411fd90ffb8e47ccd772b7860d2d4bcfd'
BEFORE_UPGRADE_STEP = 'ec93af999483ed944f8783ca891170375336cba808bb790046bc69f4abbb87f7'


def test_a_run_saved_before_the_upgrade_keeps_its_comparison(runtime):  # noqa: F811
    checkpoints = runtime.checkpoints
    record = {'execution_binding': BEFORE_UPGRADE_BINDING}
    context = _context()
    assert checkpoints.check_run_binding(record, context, PLAN, SETTINGS, stage='test') == BEFORE_UPGRADE_BINDING
    assert _step_stamp(checkpoints, PLAN['steps'][0], context) == BEFORE_UPGRADE_STEP
    assert _refusal(checkpoints, record, _context(memory_context=None)) == ('recovery_changed', None)
    assert _refusal(checkpoints, record, _context(agent_catalog=[RECOVERY_AGENT])) == ('recovery_changed', None)


def test_the_contract_of_a_run(runtime):  # noqa: F811
    contract = runtime.checkpoints.record_binding_contract
    assert contract({}) == 2
    assert contract({'execution_binding': 'x'}) == 1
    # The attempt written to follow an older run has no binding yet, and is compared with that run.
    assert contract({'continuation_source_binding': 'x'}) == 1
    assert contract({'execution_binding': 'x', 'binding_contract': 2}) == 2
    with pytest.raises(runtime.checkpoints.CheckpointError):
        contract({'execution_binding': 'x', 'binding_contract': 3})


# ---------------------------------------------------------------------------------------------
# The entries themselves, from the real catalog builders
# ---------------------------------------------------------------------------------------------

class World(RecoveryFixture):
    """The recovery world with memories and agents a test can change while a run is saved."""

    def setUp(self):
        super().setUp()
        self.memories = [OLD_MEMORY]
        self.agents = [deepcopy(RECOVERY_AGENT), deepcopy(OTHER_AGENT)]
        self.waits, self.pending = False, {}
        for module in (self.route, self.harness.execution, self.harness.bootstrap):
            if hasattr(module, 'resolve_agent_catalog'):
                self.monkeypatch.setattr(module, 'resolve_agent_catalog', lambda *a, **k: deepcopy(self.agents))
            if hasattr(module, 'load_orchestration_memory'):
                self.monkeypatch.setattr(module, 'load_orchestration_memory', self.load_memory)
        gather = self.modules.executor._dependency_adapter
        contracts = importlib.import_module('functions_orchestration_result_contracts')

        def adapter(capability_id):
            run = gather(capability_id)

            def waiting(step, context, **kwargs):
                if step['step_id'] != 'c' or not self.waits:
                    return run(step, context, **kwargs)
                self.calls.append('c')
                stamp = context.result_input_fingerprint_for_step('c')
                self.pending = {'producer': context.result_producer(step), 'stamp': stamp}
                return self.modules.schema.build_step_result(
                    status='waiting',
                    task_result=contracts.TaskResult(context.result_producer(step), 'gather', 'pending', ()),
                    wait={'kind': 'orchestration_result', 'input_fingerprint': stamp},
                )
            return waiting if capability_id == 'agent_invoke' else run

        self.monkeypatch.setattr(self.modules.executor, '_dependency_adapter', adapter)
        self.monkeypatch.setattr(self.harness.execution, '_dependency_adapter', adapter, raising=False)

    def _plan_document(self):
        """The recovery plan with an agent in step c too: the step that waits."""
        normalize = self.modules.schema.normalize_plan

        def with_agent(raw, *args, **kwargs):
            raw['steps'][2].update(
                capability_id='agent_invoke', arguments={'agent_name': 'RecoveryAgent', 'task': 'C'},
            )
            return normalize(raw, *args, **kwargs)

        with self.monkeypatch.context() as patched:
            patched.setattr(self.modules.schema, 'normalize_plan', with_agent)
            return super()._plan_document()

    def load_memory(self, *args, **kwargs):
        text = '\n'.join(self.memories)
        return {
            'audience': {'kind': 'personal', 'owner_id': self.user_id, 'collaboration_id': ''},
            'scope': None, 'status': 'available' if text else 'empty', 'scope_type': 'user', 'citations': [],
            'context_messages': [{'role': 'system', 'content': text}] if text else [],
            'instruction_messages': [], 'notices': [],
        }

    def start(self, *, waits):
        self.waits, self.fail_b = waits, not waits
        self.sent = frames(self.run_attempt(self.plan_attempt()))
        return self.record()

    def record(self, run_id=RUN_ID):
        return self.runs.read_item(run_id, self.conversation_id)

    def tick(self):
        """One scheduler tick, as the background loop makes it."""
        scheduler_test = importlib.import_module('test_orchestration_harness_scheduler')
        outcome, _, _ = scheduler_test.tick(self.harness, max_outputs=0)
        assert outcome['ok'] is True, outcome
        return self.record()

    def finish_wait(self):
        """The result the run waits for is committed by the time the next continuation asks for it."""
        results = importlib.import_module('functions_orchestration_results')
        complete = importlib.import_module('test_support.orchestration_results').complete
        recover = results.OrchestrationResults.recover_task_result

        def committed(service, *, producer, input_fingerprint):
            found = recover(service, producer=producer, input_fingerprint=input_fingerprint)
            if found is not None or producer.step_id != 'c':
                return found
            assert (producer, input_fingerprint) == (self.pending['producer'], self.pending['stamp'])
            service.persist_task_result(
                producer=producer, role='gather', status='complete',
                outputs=[results.NamedOutput('prepared', 'structured-v1', {
                    'version': 'orchestration-gathered-content-v1', 'capability_id': 'agent_invoke',
                    'content_scope': 'reported_external_content', 'evidence': [], 'citations': [],
                    'notes': ['Saved findings c'], 'limitations': [],
                }, complete(1))],
                sources=[], origin='generated', guard_token=self.record()['execution_lease']['token'],
                input_fingerprint=input_fingerprint,
            )
            return recover(service, producer=producer, input_fingerprint=input_fingerprint)

        self.monkeypatch.setattr(results.OrchestrationResults, 'recover_task_result', committed)


@pytest.fixture
def world():
    with World() as fixture:
        yield fixture


def _stored_agent(**changes):
    return {
        'id': 'agent1', 'name': 'field-agent', 'display_name': 'Field agent', 'description': 'Reads readings.',
        'instructions': 'Read them.', 'agent_type': 'local', 'actions_to_load': ['action1'],
        'tags': ['Field'], 'icon': {'kind': 'bootstrap', 'value': 'bi-stars'}, 'model_id': 'm1',
        'other_settings': {'assigned_knowledge': {'enabled': True, 'document_ids': ['d2', 'd1'], 'tags': ['b', 'a']}},
        **changes,
    }


def test_an_unchanged_agent_is_read_the_same_twice(world):
    catalog = importlib.import_module('functions_agent_catalog')
    checkpoints = importlib.import_module('functions_orchestration_checkpoints')
    stored = {'agent': _stored_agent(), 'actions': {'action1': 'Lookup'}}
    world.monkeypatch.setattr(catalog, 'ensure_migration_complete', lambda *a, **k: None)
    world.monkeypatch.setattr(catalog, 'get_personal_agents', lambda *a, **k: [deepcopy(stored['agent'])])
    world.monkeypatch.setattr(catalog, '_build_model_label_map', lambda *a, **k: {})
    world.monkeypatch.setattr(catalog, '_build_action_label_map', lambda *a, **k: dict(stored['actions']))
    settings = {'allow_user_agents': True}
    plan = _plan(('agent_invoke', {'agent_name': 'field-agent', 'task': 'T'}, True))

    def digest():
        entries = catalog.build_accessible_agent_catalog('owner', settings=settings)
        assert set(entries[0]) == checkpoints.AGENT_DEFINITION_FIELDS | checkpoints.AGENT_LABEL_FIELDS
        return checkpoints.run_holdings(_context(agent_catalog=entries), plan, {})[1]['digest']

    first = digest()
    assert first and digest() == first
    # Renaming an action the agent uses changes a label of the agent, not the agent.
    stored['actions'] = {'action1': 'Find a record'}
    assert digest() == first
    stored['agent'] = _stored_agent(instructions='Read them twice.')
    assert digest() != first


def test_an_unchanged_action_is_read_the_same_twice(world):
    catalog = importlib.import_module('functions_action_catalog')
    checkpoints = importlib.import_module('functions_orchestration_checkpoints')
    stored = {'id': 'action1', 'name': 'lookup', 'displayName': 'Lookup', 'description': 'Finds a record.',
              'type': 'openapi', 'metadata': {}, 'additionalFields': {}, 'user_id': 'owner', '_etag': '1', '_ts': 1}

    def entry():
        return catalog._descriptor(deepcopy(stored), 'personal', 'owner', 'Personal')

    def digest(item):
        plan = _plan(('action_invoke', {'action_ref': item['action_ref'], 'task': 'T'}, True))
        return checkpoints.run_holdings(_context(action_catalog=[item]), plan, {})[1]['digest']

    first = digest(entry())
    assert set(entry()) | {'operation_capabilities'} == (
        checkpoints.ACTION_DEFINITION_FIELDS | checkpoints.ACTION_LABEL_FIELDS
    )
    # Storage metadata of a save that changed nothing is not part of the entry.
    stored.update(_etag='2', _ts=2)
    assert first and digest(entry()) == first
    stored['description'] = 'Finds and changes a record.'
    assert digest(entry()) != first


# ---------------------------------------------------------------------------------------------
# Every driver
# ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize('memories', [[OLD_MEMORY, NEW_MEMORY], [NEW_MEMORY], []], ids=['added', 'changed', 'removed'])
def test_a_memory_change_does_not_end_a_waiting_run(world, memories):
    saved = world.start(waits=True)
    assert saved['status'] == 'waiting', world.sent[-1]
    assert saved['binding_contract'] == 2 and saved['execution_holdings']
    assert OLD_MEMORY not in str(saved) and 'memory' not in str(saved['execution_holdings'])
    world.memories = memories
    assert world.tick()['status'] == 'waiting'
    world.finish_wait()
    ended = world.tick()
    assert ended['status'] == 'completed', ended.get('failure')
    assert world.calls == ['a', 'b', 'c'], 'No finished step ran again.'
    # The answer is written with the memories as they stand.
    written = str(world.model.calls[-1])
    assert (NEW_MEMORY in written) == (NEW_MEMORY in memories)
    assert (OLD_MEMORY in written) == (OLD_MEMORY in memories)


@pytest.mark.parametrize('change, code', [
    ('agent_edited', 'agent_changed'), ('agent_removed', 'agent_changed'), ('settings', 'settings_changed'),
])
def test_a_change_to_what_it_holds_ends_a_waiting_run_and_offers_no_retry(world, change, code):
    assert world.start(waits=True)['status'] == 'waiting'
    if change == 'settings':
        world.settings['enable_group_workspaces'] = True
    else:
        # Another agent is left: with none, the run already ended for the capability it needs.
        world.agents = [OTHER_AGENT, *([{**RECOVERY_AGENT, 'instructions': 'New.'}] if change == 'agent_edited' else [])]
    logged = []
    recovery_module = importlib.import_module('functions_orchestration_recovery')
    world.monkeypatch.setattr(recovery_module, 'log_event', lambda message, **kwargs: logged.append(kwargs.get('extra') or {}))
    ended = world.tick()
    assert ended['status'] == 'failed' and ended['failure']['code'] == code
    changed = [extra for extra in logged if extra.get('binding_outcome') == 'changed']
    assert [extra['validation_issue_codes'] for extra in changed] == [
        {'agent_edited': 'agent_replaced', 'agent_removed': 'agent_withdrawn', 'settings': 'settings_replaced'}[change],
    ]
    failures = importlib.import_module('functions_orchestration_failures')
    recovery = world.detail(RUN_ID)['recovery']
    assert recovery['eligible'] is False and recovery['reason_code'] == code
    assert recovery['message'] == failures.FAILURE_MESSAGES[code]
    assert not recovery.get('can_use_available_information') and not recovery.get('can_revise_plan')
    reply = [message for message in world.harness.assistant_messages()][-1]['content']
    assert failures.FAILURE_MESSAGES[code] in reply
    assert world.calls == ['a', 'b', 'c']


def test_an_agent_added_while_a_run_waits_does_not_end_it(world):
    assert world.start(waits=True)['status'] == 'waiting'
    world.agents.append({**OTHER_AGENT, 'id': 'agent3', 'name': 'ThirdAgent', 'catalog_key': 'global:global:agent3'})
    assert world.tick()['status'] == 'waiting'


def test_a_run_waiting_across_the_upgrade_keeps_today_s_comparison(world):
    checkpoints = importlib.import_module('functions_orchestration_checkpoints')
    # Written as 1.0.419 wrote it: the whole surroundings, and no contract.
    world.monkeypatch.setattr(checkpoints, 'BINDING_CONTRACT', 1)
    saved = world.start(waits=True)
    world.monkeypatch.setattr(checkpoints, 'BINDING_CONTRACT', 2)
    assert saved['status'] == 'waiting' and 'binding_contract' not in saved
    unchanged = world.tick()
    assert unchanged['status'] == 'waiting' and 'binding_contract' not in unchanged
    world.memories = [NEW_MEMORY]
    assert world.tick()['failure']['code'] == 'recovery_changed'


def test_a_memory_change_does_not_refuse_a_retry_or_its_attempt(world):
    assert world.start(waits=False)['status'] == 'failed'
    world.memories, world.fail_b = [NEW_MEMORY], False
    prepared = world.retry(RUN_ID)
    assert prepared.status_code == 200, prepared.get_data(as_text=True)
    child = prepared.get_json()['run']
    # Changed again between preparing the attempt and running it.
    world.memories = [OLD_MEMORY, NEW_MEMORY]
    world.run_attempt(child['plan'])
    ended = world.record(child['run_id'])
    assert ended['status'] == 'completed', ended.get('failure')
    assert ended['binding_contract'] == 2 and ended['execution_binding'] == world.record()['execution_binding']
    assert world.calls == ['a', 'b', 'b', 'c'], 'The finished step is reused.'


def test_a_retry_after_its_agent_changed_is_refused_with_the_reason(world):
    failures = importlib.import_module('functions_orchestration_failures')
    assert world.start(waits=False)['status'] == 'failed'
    world.agents = [{**RECOVERY_AGENT, 'instructions': 'New.'}]
    refused = world.retry(RUN_ID)
    body = refused.get_json()
    assert refused.status_code == 409 and body['code'] == 'recovery_unavailable'
    assert body['recovery']['eligible'] is False and body['recovery']['reason_code'] == 'agent_changed'
    assert body['error'] == body['recovery']['message'] == failures.FAILURE_MESSAGES['agent_changed']


def test_an_attempt_refused_for_a_holding_is_ended_not_handed_back(world):
    """The server's own next attempt, refused when it starts, would be refused every time."""
    follow = importlib.import_module('functions_orchestration_attempt_follow')
    codes = importlib.import_module('functions_orchestration_checkpoints').HOLDING_FAILURE_CODES
    assert {('recovery_unavailable', code) for code in codes.values()} <= follow.ADMISSION_REFUSALS_THAT_END_AN_ATTEMPT


if __name__ == '__main__':
    sys.exit(pytest.main([__file__, '-q']))
