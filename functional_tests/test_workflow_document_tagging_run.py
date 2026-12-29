#!/usr/bin/env python3
# test_workflow_document_tagging_run.py
"""
Functional test for whole runs of a workflow that tags a group's documents.
Version: 1.0.492
Implemented in: 1.0.492

This test ensures that a tagging workflow that is saved, queued and carried out by the production store,
runtime, worker and runner tags the group's documents, records its outcome for each one, keeps its place, and
that the scheduler tells the Owner and Admins when the person it runs as can no longer tag.
"""

import copy
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'application' / 'single_app'))
sys.path.insert(0, str(ROOT / 'functional_tests'))

from test_support.offline_cosmos import install_offline_cosmos  # noqa: E402

install_offline_cosmos()

import background_tasks  # noqa: E402
import functions_group_workflows as store  # noqa: E402
import functions_workflow_runner as runner  # noqa: E402
import functions_workflow_runtime as runtime  # noqa: E402
import functions_workflow_runtime_worker as worker  # noqa: E402
import functions_workflow_tagging_access as access  # noqa: E402
from functions_workflow_definitions import WorkflowPublicValidationError  # noqa: E402
from test_support.monitoring_world import NOW, build_world, forget_routes  # noqa: E402

SETUP = {'rules': 'Tag it forensics when it reports on evidence.', 'tags': ['forensics', 'statement'], 'max_tags_per_document': 2}


@pytest.fixture
def world(monkeypatch):
    world = build_world(monkeypatch)
    world.settings.update(enable_workflow_tagging=True, workflow_tagging_max_documents_per_run=3)
    world.groups['gx']['tag_definitions'] = {'forensics': {}, 'statement': {}}
    world.tag_notices = {}

    def save(user_id, group_id, document_id, _changes, *, operation, tag_change):
        assert (user_id, group_id, operation) == ('dora', 'gx', 'tag_documents')
        world.documents[document_id].update(tag_change(world.documents[document_id]))

    monkeypatch.setattr(access, 'read_group_document_record', lambda identity: copy.deepcopy(world.documents[identity]))
    monkeypatch.setattr(access, 'assert_document_available', lambda document, **_options: document)
    monkeypatch.setattr(access, 'get_ordered_document_chunks', lambda identity, _user, group_id: [
        {'chunk_text': text} for text in world.passages[identity]])
    monkeypatch.setattr(access, 'update_group_document_metadata', save)
    monkeypatch.setattr(access, 'create_notification', lambda **fields: world.tag_notices.setdefault(fields['idempotency_key'], fields))
    # The parts of a run that write to a conversation have their own tests.
    monkeypatch.setattr(runner, '_ensure_workflow_conversation', lambda *_args, **_options: {'id': 'talk'})
    monkeypatch.setattr(runner, '_create_user_message', lambda *_args, **_options: {'id': 'asked'})
    monkeypatch.setattr(runner, '_initialize_workflow_assistant_tracking', lambda *_args, **_options: ('answered', None))
    monkeypatch.setattr(runner, '_create_assistant_message', lambda *_args, **_options: {'id': 'answered'})
    monkeypatch.setattr(runner, '_mirror_workflow_visualizations_to_created_conversations', lambda *_args, **_options: None)
    monkeypatch.setattr(runner, '_publish_configured_workflow_results', lambda *_args, **_options: None)
    monkeypatch.setattr(runner, '_create_workflow_priority_alert', lambda *_args, **_options: None)
    yield world
    forget_routes()


def draft(**fields):
    return {
        'name': 'Daily tagging', 'task_prompt': 'Tag new documents.', 'runner_type': 'model', 'trigger_type': 'manual',
        'is_enabled': True, 'durable_execution': True, 'definition_version': 2, 'tasks': [{
            'id': 'tag', 'type': 'instructions', 'name': 'Tag new documents', 'instructions': SETUP['rules'],
            'runner': {'type': 'inherit'}, 'document_action': {
                'type': 'tag', 'target_mode': 'recent', 'tagging': SETUP, 'document_selection': {
                    'scopes': [{'scope_type': 'group', 'scope_id': 'gx'}], 'filters': {'operator': 'and', 'conditions': []},
                    'window': {'kind': 'since_last_run', 'first_run': 'all'}, 'on_empty': 'skip_run'}},
        }], **fields,
    }


def saved(world, user='dora', **fields):
    world.user = user
    workflow = store.save_group_workflow('gx', draft(**fields), actor_user_id=user)
    return workflow['id']


def current(world, workflow_id):
    return world.workflows.items[('gx', workflow_id)]


def go(world, workflow_id):
    world.now += 60
    run_id = runtime.queue_durable_workflow_run(current(world, workflow_id), actor_user_id='dora')['run']['id']
    worker.continue_durable_workflow_run(current(world, workflow_id), run_id)
    return world.runs.items[('gx', run_id)]


def answer(*refs):
    return json.dumps({'tags': list(refs), 'why': 'It reports on evidence.'})


def items(world, run):
    return {row['document_id']: row for (run_id, _), row in world.run_items.items.items()
            if run_id == run['id'] and row.get('item_type') == 'document'}


def test_a_workflow_tags_a_groups_documents_over_several_runs(world):
    for index in range(4):
        world.add_document(f'd{index}', f'text {index}', at=NOW - 1000 + index, tags=['mine'])
    workflow_id = saved(world)
    world.answers = [answer('t1'), answer(), answer('t2')]

    run = go(world, workflow_id)

    assert (run['status'], run['success'], run.get('error')) == ('completed', True, ''), run
    assert [world.documents[f'd{index}']['tags'] for index in range(4)] == [
        ['mine', 'forensics'], ['mine'], ['mine', 'statement'], ['mine']]
    assert run['response_preview'].startswith('## Tag new documents')
    summary = run['task_results'][0]['workflow_result']['document_selection']
    assert summary['tagging']['updated'] == 2 and summary['tagging']['unchanged'] == 1 and summary['tagging']['waiting'] == 1
    rows = items(world, run)
    assert set(rows) == {'d0', 'd1', 'd2'} and all(row['status'] == 'succeeded' for row in rows.values())
    assert rows['d0']['tagging']['tags'] == ['forensics'] and rows['d0']['file_name'] == 'd0.pdf'
    source = world.documents['d0']['tag_sources']['tags']['forensics']['workflow']
    assert (source['workflow_id'], source['run_id']) == (workflow_id, run['id'])
    assert [row['additional_context']['source'] for row in world.token_logs] == ['workflow_tagging'] * 3

    world.answers = [answer('t1')]
    assert go(world, workflow_id)['task_results'][0]['workflow_result']['document_selection']['tagging']['matched'] == 1
    assert world.documents['d3']['tags'] == ['mine', 'forensics'] and len(world.requests) == 4
    # Nothing is left, so the next run ends before it does anything.
    assert go(world, workflow_id)['status'] == 'skipped' and len(world.requests) == 4


def test_a_document_that_failed_is_tried_again_though_nothing_is_new(world):
    world.add_document('d0', 'text', at=NOW - 1000)
    workflow_id = saved(world)
    world.answers = ['nonsense', 'nonsense']
    run = go(world, workflow_id)
    assert items(world, run)['d0']['status'] == 'failed' and items(world, run)['d0']['error']
    [mark] = current(world, workflow_id)['selection_watermarks'].values()
    assert mark['retry'] == {'d0': [1, 0]}
    world.answers = [answer('t1')]
    assert go(world, workflow_id)['status'] == 'completed' and world.documents['d0']['tags'] == ['forensics']


def test_a_run_fails_with_its_reason_when_the_person_can_no_longer_tag(world):
    world.add_document('d0', 'text', at=NOW - 1000)
    workflow_id = saved(world)
    world.groups['gx']['documentManagers'] = []
    run = go(world, workflow_id)
    assert run['success'] is False and world.requests == [] and 'tags' not in world.documents['d0']
    assert 'can no longer tag documents' in run['error'], run['error']
    assert {notice['user_id'] for notice in world.tag_notices.values()} == {'olga', 'adam'}
    go(world, workflow_id)
    assert len(world.tag_notices) == 2, 'the same reason is told once'
    world.groups['gx']['documentManagers'] = ['dora']
    world.answers = [answer('t1')]
    assert go(world, workflow_id)['success'] is True and current(world, workflow_id)['tagging_blocked'] == ''


def scheduled(world, monkeypatch):
    workflow_id = saved(world, trigger_type='interval', schedule={
        'kind': 'calendar', 'frequency': 'daily', 'time_of_day': '06:00', 'timezone': 'UTC'})
    monkeypatch.setattr(background_tasks, 'get_due_personal_workflows', lambda **_options: [])
    monkeypatch.setattr(background_tasks, 'get_due_group_workflows', lambda **_options: [copy.deepcopy(current(world, workflow_id))])
    monkeypatch.setattr(background_tasks, 'acquire_distributed_task_lock', lambda *_args, **_options: SimpleNamespace())
    monkeypatch.setattr(background_tasks, 'release_distributed_task_lock', lambda _lock: None)
    return workflow_id


def come_due(world, workflow_id, day):
    """One look by the real scheduler on that day, and the run it started, if any."""
    world.now += 60
    row = current(world, workflow_id)
    row['next_run_at'] = f'2020-01-{day:02d}T06:00:00+00:00'
    [result] = background_tasks.check_due_workflows_once()
    run_id = current(world, workflow_id).get('active_run_id')
    if not run_id:
        return result['success']
    worker.continue_durable_workflow_run(current(world, workflow_id), run_id)
    return world.runs.items[('gx', run_id)]['status']


def times_told(world):
    told = [notice['user_id'] for notice in world.tag_notices.values()]
    assert told.count('olga') == told.count('adam') and set(told) <= {'olga', 'adam'}
    return told.count('olga')


@pytest.mark.parametrize('documents', [True, False])
def test_a_second_stop_for_the_same_reason_is_told_again(world, monkeypatch, documents):
    workflow_id = scheduled(world, monkeypatch)
    group = world.groups['gx']
    group['documentManagers'] = []
    assert come_due(world, workflow_id, 1) is False and times_told(world) == 1

    group['documentManagers'] = ['dora']
    if documents:
        world.add_document('d0', 'text', at=NOW - 1000)
        world.answers = [answer('t1')]
    assert come_due(world, workflow_id, 2) == ('completed' if documents else 'skipped')
    assert come_due(world, workflow_id, 3) == 'skipped'
    assert current(world, workflow_id)['tagging_blocked'] == '' and times_told(world) == 1

    group['documentManagers'] = []
    assert come_due(world, workflow_id, 4) is False and times_told(world) == 2


def test_a_stop_that_lasts_is_told_once(world, monkeypatch):
    workflow_id = scheduled(world, monkeypatch)
    world.groups['gx']['documentManagers'] = []
    assert [come_due(world, workflow_id, day) for day in (1, 2, 3)] == [False] * 3
    go(world, workflow_id)
    assert times_told(world) == 1


def test_a_stop_that_could_not_be_saved_is_told_once(world, monkeypatch):
    workflow_id = scheduled(world, monkeypatch)
    world.groups['gx']['documentManagers'] = []
    due = '2020-01-01T06:00:00+00:00'
    current(world, workflow_id)['next_run_at'] = due
    save, lost = background_tasks.update_group_workflow_runtime_fields, []

    def lose_the_first(*args):
        if not lost:
            lost.append(args)
            raise ConnectionError('The store did not answer.')
        return save(*args)

    monkeypatch.setattr(background_tasks, 'update_group_workflow_runtime_fields', lose_the_first)
    assert background_tasks.check_due_workflows_once() == [] and times_told(world) == 1
    row = current(world, workflow_id)
    assert not row.get('tagging_blocked') and row['next_run_at'] == due

    assert background_tasks.check_due_workflows_once()[0]['success'] is False
    assert current(world, workflow_id)['tagging_blocked'] == 'tagging_permission_lost' and times_told(world) == 1


def test_a_run_started_by_hand_with_nothing_to_tag_forgets_the_stop(world):
    workflow_id = saved(world)
    for expected in (1, 2):
        world.groups['gx']['documentManagers'] = []
        world.add_document(f'd{expected}', 'text', at=world.now + 30)
        assert go(world, workflow_id)['success'] is False and times_told(world) == expected
        world.groups['gx']['documentManagers'] = ['dora']
        world.documents.clear()
        assert go(world, workflow_id)['status'] == 'skipped' and current(world, workflow_id)['tagging_blocked'] == ''


def test_missing_tags_are_told_again_only_after_they_were_back(world, monkeypatch):
    workflow_id = scheduled(world, monkeypatch)
    group, tags = world.groups['gx'], world.groups['gx']['tag_definitions']
    monkeypatch.setattr(access, 'get_workspace_tags', lambda *_args, **_options: [])
    world.add_document('d0', 'text', at=NOW - 1000)
    group['tag_definitions'] = {}
    assert [come_due(world, workflow_id, day) for day in (1, 2)] == ['failed', 'failed'] and times_told(world) == 1
    assert current(world, workflow_id)['tagging_blocked'] == 'tagging_tags_missing'

    group['tag_definitions'] = tags
    world.answers = [answer('t1')]
    assert come_due(world, workflow_id, 3) == 'completed' and current(world, workflow_id)['tagging_blocked'] == ''

    group['tag_definitions'] = {}
    world.add_document('d1', 'text', at=world.now + 30)
    assert come_due(world, workflow_id, 4) == 'failed' and times_told(world) == 2


def test_the_scheduler_says_so_when_the_person_left_the_group(world, monkeypatch):
    world.add_document('d0', 'text', at=NOW - 1000)
    workflow_id = saved(world, trigger_type='interval', schedule={
        'kind': 'calendar', 'frequency': 'daily', 'time_of_day': '06:00', 'timezone': 'UTC'})
    row = current(world, workflow_id)
    row['next_run_at'] = '2020-01-01T00:00:00+00:00'
    world.groups['gx'].update(documentManagers=[], users=[user for user in world.groups['gx']['users'] if user['userId'] != 'dora'])
    monkeypatch.setattr(background_tasks, 'get_due_personal_workflows', lambda **_options: [])
    monkeypatch.setattr(background_tasks, 'get_due_group_workflows', lambda **_options: [copy.deepcopy(current(world, workflow_id))])
    monkeypatch.setattr(background_tasks, 'acquire_distributed_task_lock', lambda *_args, **_options: SimpleNamespace())
    monkeypatch.setattr(background_tasks, 'release_distributed_task_lock', lambda _lock: None)

    assert background_tasks.check_due_workflows_once() == [{'scope': 'group', 'workflow_id': workflow_id, 'success': False}]

    row = current(world, workflow_id)
    assert row['tagging_blocked'] == 'tagging_permission_lost' and row['last_run_status'] == 'failed'
    assert 'can no longer tag' in row['last_run_error'] and row['next_run_at'] > '2020-01-02'
    assert {notice['user_id'] for notice in world.tag_notices.values()} == {'olga', 'adam'} and world.runs.items == {}


@pytest.mark.parametrize('user,change,words', [
    ('uma', {}, None), ('dora', {'tags': ['unknown']}, 'not a tag in this workspace'), ('dora', {'rules': ''}, 'when each tag should be added'),
])
def test_saving_refuses_a_task_that_could_not_run(world, user, change, words):
    fields = draft()
    fields['tasks'][0]['document_action']['tagging'] = {**SETUP, **change}
    with pytest.raises((WorkflowPublicValidationError, PermissionError)) as refused:
        store.save_group_workflow('gx', fields, actor_user_id=user)
    assert words is None or words in str(refused.value)


if __name__ == '__main__':
    sys.exit(pytest.main([__file__, '-q']))
