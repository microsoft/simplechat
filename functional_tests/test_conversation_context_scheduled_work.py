#!/usr/bin/env python3
# test_conversation_context_scheduled_work.py
"""
Functional test for scheduled-work facts in a chat turn's context.
Version: 1.0.319
Implemented in: 1.0.319

This test ensures that every chat turn's conversation context states that the reply runs once,
now, and whether and where this user can set up work that runs later, repeats or alerts (a saved
workflow on the Workflows page, or a proposal with Orchestrate on), with the closed reason when it
is not available. In run 26 (WF-03) an agent asked to watch a battery hourly said it could not
schedule anything and had no fact that would let it say where scheduling lives.
"""

import ast
import json
import sys
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
APP_DIR = REPO_ROOT / 'application' / 'single_app'
SETTINGS_FILE = APP_DIR / 'functions_settings.py'
ROUTE_FILE = APP_DIR / 'route_backend_chats.py'
RUNNER_FILE = APP_DIR / 'functions_workflow_runner.py'

sys.path.insert(0, str(APP_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_support.versioning import assert_app_version_at_least  # noqa: E402
from functions_conversation_context import (  # noqa: E402
    CONVERSATION_CONTEXT_MAX_JSON_CHARS,
    build_conversation_context_snapshot,
    build_conversation_context_system_message,
    serialize_conversation_context_snapshot,
)
import functions_scheduled_work_facts as facts_module  # noqa: E402

GATE_FUNCTIONS = (
    'normalize_app_role_claims', 'has_workflow_user_app_role', 'has_orchestration_user_app_role',
    'is_user_workflows_enabled_for_user', 'is_chat_orchestration_enabled_for_user',
)
ALL_ON = {
    'allow_user_workflows': True,
    'enable_chat_orchestration': True,
    'enable_chat_orchestration_workflows': True,
}


def _settings_module():
    """The real role and workflow gates of functions_settings.py, without its storage."""
    tree = ast.parse(SETTINGS_FILE.read_text(encoding='utf-8'))
    nodes = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in GATE_FUNCTIONS]
    assert sorted(node.name for node in nodes) == sorted(GATE_FUNCTIONS)
    constants = [
        node for node in tree.body if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id.endswith('_APP_ROLE') for target in node.targets
        )
    ]
    module = ModuleType('functions_settings')
    exec(compile(ast.Module(body=constants + nodes, type_ignores=[]), str(SETTINGS_FILE), 'exec'), module.__dict__)
    return module


def _facts(settings, roles=()):
    with patch.dict(sys.modules, {'functions_settings': _settings_module()}):
        return facts_module.build_scheduled_work_facts(settings, list(roles))


def test_version():
    assert_app_version_at_least('1.0.319')


def test_this_reply_runs_once_now():
    facts = _facts(ALL_ON)
    assert facts['this_reply'] == {
        'runs': 'once_now', 'can_run_later': False,
        'can_repeat_on_a_schedule': False, 'can_send_alerts_later': False,
    }
    assert facts['saved_workflows']['run_kinds'] == ['schedule', 'on_demand']
    assert facts['saved_workflows']['made_on'] == 'Workspace > Workflows'
    assert facts['propose_from_chat']['needs'] == 'Orchestrate'
    assert facts['propose_from_chat']['orchestrate_on_this_turn'] is False


def test_all_on_offers_both_places():
    facts = _facts(ALL_ON)
    assert facts['saved_workflows']['available'] is True
    assert facts['saved_workflows']['unavailable_reason'] is None
    assert facts['propose_from_chat']['available'] is True
    assert facts['propose_from_chat']['unavailable_reason'] is None


def test_each_gate_has_its_closed_reason():
    workflows_off = _facts({**ALL_ON, 'allow_user_workflows': False})
    assert workflows_off['saved_workflows'] == {**workflows_off['saved_workflows'], 'available': False,
                                                'unavailable_reason': 'workflow_proposals_disabled'}
    assert workflows_off['propose_from_chat']['unavailable_reason'] == 'workflow_proposals_disabled'

    role_missing = _facts({**ALL_ON, 'require_member_of_workflow_user': True}, roles=['User'])
    assert role_missing['saved_workflows']['unavailable_reason'] == 'workflow_role_required'
    assert role_missing['propose_from_chat']['available'] is False
    role_held = _facts({**ALL_ON, 'require_member_of_workflow_user': True}, roles=['WorkflowUser'])
    assert role_held['saved_workflows']['available'] is True

    orchestration_off = _facts({**ALL_ON, 'enable_chat_orchestration': False})
    assert orchestration_off['saved_workflows']['available'] is True
    assert orchestration_off['propose_from_chat']['unavailable_reason'] == 'orchestration_unavailable'

    orchestration_role = _facts({**ALL_ON, 'require_member_of_orchestration_user': True}, roles=['User'])
    assert orchestration_role['propose_from_chat']['unavailable_reason'] == 'orchestration_unavailable'

    proposals_off = _facts({**ALL_ON, 'enable_chat_orchestration_workflows': False})
    assert proposals_off['saved_workflows']['available'] is True
    assert proposals_off['propose_from_chat']['unavailable_reason'] == 'workflow_proposals_disabled'

    allowlist_without_propose = _facts({**ALL_ON, 'chat_orchestration_enabled_capabilities': ['answer']})
    assert allowlist_without_propose['propose_from_chat']['available'] is False


def _wf03_metadata():
    """The saved WF-03 turn's shape: an agent selected, every button off, no sources."""
    return {
        'agent_selection': {'selected_agent': 'Exercise-Reviewer', 'agent_display_name': 'Exercise Reviewer'},
        'button_states': {key: False for key in (
            'deep_research', 'document_search', 'image_generation', 'url_access', 'web_search')},
        'chat_context': {'chat_type': 'personal_single_user', 'conversation_id': 'conversation-1'},
    }


def test_snapshot_carries_the_facts_for_an_agent_turn():
    facts = _facts(ALL_ON)
    snapshot = build_conversation_context_snapshot(
        _wf03_metadata(), application_version='1.0.319', agent_name='Exercise-Reviewer',
        scheduled_work=facts,
    )
    assert snapshot['scheduled_work'] == facts
    serialized = json.loads(serialize_conversation_context_snapshot(snapshot))
    assert serialized['scheduled_work']['propose_from_chat']['needs'] == 'Orchestrate'
    without = build_conversation_context_snapshot(_wf03_metadata(), application_version='1.0.319')
    assert 'scheduled_work' not in without


def test_facts_survive_the_smallest_context():
    facts = _facts(ALL_ON)
    metadata = {f'field_{index}': 'x' * 1900 for index in range(80)}
    snapshot = build_conversation_context_snapshot(metadata, application_version='1.0.319', scheduled_work=facts)
    assert snapshot.get('truncated') is True
    assert snapshot['scheduled_work'] == facts
    assert len(serialize_conversation_context_snapshot(snapshot)) <= CONVERSATION_CONTEXT_MAX_JSON_CHARS


def test_policy_defines_the_field():
    policy = build_conversation_context_system_message('{}')
    assert 'scheduled_work' in policy
    assert 'runs once' in policy


def test_chat_route_passes_the_facts_and_the_runner_does_not():
    route = ROUTE_FILE.read_text(encoding='utf-8')
    tree = ast.parse(route)
    prepare = next(
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == '_prepare_conversation_context_for_invocation'
    )
    calls = [
        node for node in ast.walk(prepare)
        if isinstance(node, ast.Call) and getattr(node.func, 'id', None) == 'build_conversation_context_snapshot'
    ]
    assert len(calls) == 1
    keyword = next(item for item in calls[0].keywords if item.arg == 'scheduled_work')
    assert getattr(keyword.value.func, 'id', None) == '_current_scheduled_work_facts'
    # Inside a workflow run the reply is the run's own step: these facts do not describe it.
    assert 'scheduled_work' not in RUNNER_FILE.read_text(encoding='utf-8')


if __name__ == '__main__':
    import pytest
    sys.exit(pytest.main([__file__, '-q']))
