#!/usr/bin/env python3
# test_orchestration_agent_steps_bounded_by_plan_limit.py
"""
Functional test for agent steps bounded only by the plan's step limit.
Version: 1.0.209
Implemented in: 1.0.178

This test ensures that a plan may hold more than one agent_invoke step, that the plan's own
step limit is the only bound on how many, that the planner's capability list no longer shows
an agent limit, and that each agent kernel build is recorded with its time.

The first case is built from a real turn of test run 22 (case OAGT-04, build 1.0.170), read
from the saved run on the deployed test application. The request named two existing agents
("Ask the Health Reviewer and the Logistics Reviewer to each review the training site plan,
then show me where they agree and where they conflict"), no agent was selected for the turn,
and two documents were selected. The planner's accepted plan had one compose step whose
rationale was that "the available agent invocation capability permits only one agent step
per plan"; neither agent ran. The plan below is the one the request needs: one agent step per
reviewer, both bound into one compose step that selects the answer. Agent names are the case's
own; nothing else from the turn is copied.
"""

import importlib
import os
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.app_stubs import stubbed_app_imports, stubbed_config  # noqa: E402
from test_support.orchestration_research import document_action_policy_module  # noqa: E402
from test_support.workflow_step_preparers import workflow_step_preparers  # noqa: E402


SETTINGS = {
    'enable_chat_orchestration': True,
    'enable_semantic_kernel': True,
}
AGENTS = ['Health Reviewer', 'Logistics Reviewer']
CAPABILITIES = ['agent_invoke', 'compose']


@pytest.fixture(scope='module')
def modules():
    with stubbed_config(cognitive_services_scope='https://cognitiveservices.azure.com/.default'), patch.dict(
        sys.modules, {'functions_document_actions': document_action_policy_module()},
    ):
        yield SimpleNamespace(**{
            name: importlib.import_module(f'functions_orchestration_{name}')
            for name in ('registry', 'context', 'schema', 'planner')
        })


def binding(step_id, output_name):
    return {
        'version': 'orchestration-input-binding-v1', 'step_id': step_id,
        'output_name': output_name, 'existing_result': None,
    }


def agent_step(step_id, agent_name):
    return {
        'capability_id': 'agent_invoke', 'step_id': step_id,
        'arguments': {'agent_name': agent_name, 'task': 'Review the training site plan.'},
    }


def plan_with_agent_steps(count):
    """``count`` agent steps, alternating between the two reviewers, all bound into one answer."""
    agents = [agent_step(f'review_{index + 1}', AGENTS[index % 2]) for index in range(count)]
    return {
        'steps': [
            *agents,
            {'capability_id': 'compose', 'step_id': 'compare',
             'arguments': {
                 'instruction': 'Show where the reviews agree and where they conflict, naming each reviewer.',
                 'knowledge_basis': 'sources',
             },
             'inputs': {
                 step['step_id']: {'binding': binding(step['step_id'], 'prepared'), 'allow_partial': False}
                 for step in agents
             },
             'outputs': [{'name': 'answer', 'kind': 'markdown-v1'}]},
        ],
        'final_response': binding('compare', 'answer'),
    }


def normalize(modules, raw, settings=SETTINGS):
    return modules.schema.normalize_plan(
        raw, 'conversation', 'actor', settings=settings,
        available_capability_ids=CAPABILITIES, agent_names=AGENTS,
        workflow_step_preparers=workflow_step_preparers(),
    )


def test_the_oagt_04_plan_runs_both_reviewers(modules):
    """The two-reviewer plan the run 22 turn needed is accepted."""
    plan = normalize(modules, plan_with_agent_steps(2))
    steps = {step['step_id']: step for step in plan['steps']}
    assert [steps['review_1']['arguments']['agent_name'], steps['review_2']['arguments']['agent_name']] == AGENTS
    assert sorted(steps['compare']['depends_on']) == ['review_1', 'review_2']


@pytest.mark.parametrize('limit', [3, 8, 30])
def test_agent_steps_are_bounded_by_the_plan_step_limit_only(modules, limit):
    """Agent steps fill the plan up to its step limit; one more is refused by the plan step rule."""
    settings = {**SETTINGS, 'chat_orchestration_max_steps': limit}
    assert modules.schema.effective_plan_step_limit(settings) == limit

    plan = normalize(modules, plan_with_agent_steps(limit - 1), settings)
    assert sum(step['capability_id'] == 'agent_invoke' for step in plan['steps']) == limit - 1

    with pytest.raises(modules.schema.PlanValidationError) as caught:
        normalize(modules, plan_with_agent_steps(limit), settings)
    error = caught.value
    assert error.code == 'result_step_limit'
    # The plan's own step rule, which names the plan's size and limit; the per-capability rule
    # ("exceeds a capability work limit") carries neither.
    assert error.diagnostics.get('plan_step_limit') == limit
    assert error.diagnostics.get('plan_step_count') == limit + 1


def test_the_planner_is_shown_no_agent_limit(modules):
    """The capability list the planner reads has no limit for agent_invoke; other limits stay."""
    registry = modules.registry
    capability = registry.get_capability('agent_invoke')
    assert capability['max_per_plan'] is None
    projection = registry.build_planner_capability_projection([capability])
    assert projection[0]['id'] == 'agent_invoke' and projection[0]['max_per_plan'] is None

    # From 1.0.209 only capabilities whose steps spend something the person agrees to, or act
    # outside the conversation, keep a per-plan limit; reading has none.
    assert registry.get_capability('document_inspect')['max_per_plan'] is None
    assert registry.get_capability('workflow_propose')['max_per_plan'] == 1
    assert registry.get_capability('generate_image')['max_per_plan'] == registry.MAX_GENERATED_IMAGES_PER_PLAN


def _module(name, **attributes):
    result = ModuleType(name)
    result.__dict__.update(attributes)
    return result


def test_each_agent_kernel_build_is_recorded_with_its_time(monkeypatch):
    """One typed record per kernel build, with its time and no agent name, user or conversation."""
    with stubbed_app_imports():
        monkeypatch.setitem(sys.modules, 'functions_authentication', _module(
            'functions_authentication', get_current_user_id=lambda: None,
        ))
        monkeypatch.setitem(sys.modules, 'functions_debug', _module(
            'functions_debug', debug_print=lambda *args, **kwargs: None,
        ))
        monkeypatch.delitem(sys.modules, 'agent_delegation_runtime', raising=False)
        runtime = importlib.import_module('agent_delegation_runtime')
        contexts = importlib.import_module('agent_execution_context')

        class Kernel:
            def __init__(self):
                self.plugins = {}

        def load_core(kernel, settings, *, construction_profile, **kwargs):
            kernel.plugins['core'] = object()

        def load_agent(kernel, target, settings, namespace, **kwargs):
            kernel.plugins['reviewer_tools'] = object()
            kernel.plugins['sql_schema'] = object()
            return kernel, {target['name']: SimpleNamespace(name=target['name'])}

        # An agent of a step is built on the step's kernel (from 1.0.269).
        monkeypatch.setitem(sys.modules, 'functions_orchestration_step_kernel', _module(
            'functions_orchestration_step_kernel', StepKernel=Kernel,
        ))
        monkeypatch.setitem(sys.modules, 'semantic_kernel_loader', _module(
            'semantic_kernel_loader', load_agent_core_plugins=load_core, load_single_agent_for_kernel=load_agent,
        ))
        records = []
        monkeypatch.setattr(runtime, 'log_event', lambda message, extra=None, **kwargs: records.append((message, extra)))

        target = {
            'id': 'health-reviewer', 'name': 'Health Reviewer', 'scope_type': 'personal',
            'scope_id': 'user-secret-id', 'user_id': 'user-secret-id', 'agent_type': 'local',
        }
        frame = contexts.AgentExecutionFrame(
            contexts.ExecutionIdentity('user-secret-id', 'conversation-secret-id'), target, contexts.DelegationBudget(),
        )
        with contexts.agent_execution(frame):
            kernel, agent = runtime._build_local_agent(target, {})
            runtime._build_local_agent({**target, 'id': 'logistics-reviewer', 'name': 'Logistics Reviewer'}, {})

    assert agent.name == 'Health Reviewer' and len(kernel.plugins) == 3
    built = [extra for message, extra in records if message == '[AGENT_DELEGATION] Agent kernel built.']
    assert len(built) == 2, 'each agent call builds, and records, its own kernel'
    record = built[0]
    assert set(record) == {
        'build_seconds', 'core_plugin_seconds', 'construction_profile', 'plugin_count', 'delegation_depth',
    }
    assert type(record['build_seconds']) is float and record['build_seconds'] >= record['core_plugin_seconds'] >= 0
    assert record['construction_profile'] == 'agent-core'
    assert record['plugin_count'] == 3 and record['delegation_depth'] == 0
    text = repr(built)
    for private in ('Reviewer', 'user-secret-id', 'conversation-secret-id', 'health-reviewer'):
        assert private not in text


if __name__ == '__main__':
    sys.exit(pytest.main([__file__, '-q']))
