#!/usr/bin/env python3
# test_workflow_document_tagging_routes.py
"""
Functional test for what the screens of a tagging workflow ask the server.
Version: 1.0.498
Implemented in: 1.0.498

This test ensures that a person can try a tagging task on a document without tagging it, run a group's tagging
workflow as themselves, have documents a run gave up on tried again, and read what a run counted, and that each
of these is refused to people who may not do it.
"""

import copy
import json
import sys
from pathlib import Path

import pytest
from flask import Blueprint, Flask

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'application' / 'single_app'))
sys.path.insert(0, str(ROOT / 'functional_tests'))

from test_workflow_document_tagging_run import (  # noqa: E402,F401 - world is a fixture
    NOW, SETUP, access, answer, current, draft, go, saved, store, world,
)

import functions_authentication as authentication  # noqa: E402
import functions_settings  # noqa: E402
import functions_workflow_editor as editor  # noqa: E402
import route_backend_workflows as routes  # noqa: E402
from functions_workflow_run_steps import _tagging_numbers  # noqa: E402
from functions_workflow_tagging import retry_given_up  # noqa: E402

RUN_AS_ME = '/api/group/workflows/{}/run-as-me'
TRY = '/api/group/workflows/document-tagging/try'


@pytest.fixture
def api(world, monkeypatch):  # noqa: F811
    def settings(*_args, **_options):
        return world.settings

    def require_active_group(user_id, allowed_roles=None, **_options):
        authentication_roles.append(tuple(allowed_roles or ()))
        routes.assert_group_role(user_id, 'gx', allowed_roles=tuple(allowed_roles or ()))
        return 'gx'

    authentication_roles = []
    monkeypatch.setattr(functions_settings, 'get_settings', settings)
    monkeypatch.setattr(routes, 'get_settings', settings)
    monkeypatch.setattr(routes, 'get_current_user_id', lambda: world.user)
    monkeypatch.setattr(authentication, 'check_user_access_status', lambda _user: (True, None))
    monkeypatch.setattr(routes, 'require_active_group', require_active_group)
    monkeypatch.setattr(routes, 'log_workflow_update', lambda **fields: world.activity.append(fields))
    monkeypatch.setattr(routes, 'log_event', lambda *args, **options: world.logs.append((args, options)))
    app = Flask('workflow-tagging-routes')
    app.secret_key = 'test-only'
    blueprint = Blueprint('workflows', __name__)
    routes.register_route_backend_workflows(blueprint)
    app.register_blueprint(blueprint)
    client = app.test_client()

    def call(path, user='adam', method='POST', group='gx', **body):
        world.user = user
        with client.session_transaction() as session:
            session['user'] = {'oid': user, 'roles': ['User'], 'name': user, 'preferred_username': f'{user}@example.test'}
        response = client.open(path, method=method, query_string={'group_id': group} if group else None,
                               **({'json': body} if method != 'GET' else {}))
        return response.status_code, response.get_json()

    world.call_workflows = call
    return world


# -- trying a task ---------------------------------------------------------------

def test_a_try_out_shows_the_tags_and_changes_nothing(api):
    api.add_document('d0', 'text', at=NOW, tags=['forensics'])
    before = copy.deepcopy(api.documents)
    api.answers = [answer('t1', 't2')]
    status, body = api.call_workflows(TRY, tagging=SETUP, document_id='d0')
    assert status == 200, body
    assert (body['state'], body['tags'], body['already_has']) == ('updated', ['statement'], ['forensics'])
    assert body['file_name'] == 'd0.pdf' and body['why'] == 'It reports on evidence.'
    assert api.documents == before and api.run_items.items == {} and api.runs.items == {}


def test_a_try_out_says_why_a_document_would_be_skipped_or_fail(api):
    api.add_document('d0', 'text', at=NOW, percentage_complete=40, status='Processing')
    status, body = api.call_workflows(TRY, tagging=SETUP, document_id='d0')
    assert (status, body['state'], body['tags']) == (200, 'skipped', []) and body['message']
    api.add_document('d1', 'text', at=NOW)
    api.answers = ['nonsense', 'nonsense']
    status, body = api.call_workflows(TRY, tagging=SETUP, document_id='d1')
    assert (status, body['state']) == (200, 'failed') and body['message']


@pytest.mark.parametrize('body', [
    {'document_id': 'd0'}, {'tagging': {**SETUP, 'rules': ''}, 'document_id': 'd0'}, {'tagging': SETUP},
    {'tagging': SETUP, 'document_id': 7}, {'tagging': SETUP, 'document_id': 'd0', 'user_id': 'olga'},
    {'tagging': SETUP, 'document_id': 'd0', 'model': {'api_key': 'x'}},
])
def test_a_try_out_refuses_anything_but_its_own_fields(api, body):
    status, answered = api.call_workflows(TRY, **body)
    assert status == 400 and answered['error'] and api.requests == []


def test_only_people_who_can_save_such_a_task_can_try_it(api):
    api.add_document('d0', 'text', at=NOW)
    for user in ('uma', 'dora'):  # A Document Manager tags by hand, but doesn't manage the group's workflows.
        assert api.call_workflows(TRY, user=user, tagging=SETUP, document_id='d0')[0] == 403
    assert api.call_workflows(TRY, group=None, tagging=SETUP, document_id='d0')[0] == 400
    api.settings['enable_workflow_tagging'] = False
    status, body = api.call_workflows(TRY, tagging=SETUP, document_id='d0')
    assert status == 409 and 'administrator' in body['error'] and api.requests == []


# -- running it as somebody else -------------------------------------------------

def test_a_blocked_workflow_can_be_run_as_the_person_who_fixes_it(api):
    api.add_document('d0', 'text', at=NOW - 1000)
    workflow_id = saved(api)
    api.groups['gx']['documentManagers'] = []
    go(api, workflow_id)
    row = current(api, workflow_id)
    assert row['tagging_blocked'] and row['user_id'] == 'dora'
    shown = access.tagging_run_as(row, user_id='adam', settings=api.settings)
    assert shown['name'] == 'Dora Documents' and shown['can_take_over'] and not shown['is_you'] and shown['message']

    row['conversation_id'] = 'dora-talk'
    status, body = api.call_workflows(RUN_AS_ME.format(workflow_id), user='adam')
    assert status == 200, body
    assert body['workflow']['tagging_run_as'] == {
        'name': 'Adam Admin', 'is_you': True, 'blocked': None, 'message': '', 'can_take_over': False}
    row = current(api, workflow_id)
    # Its conversation was the other person's, so the next run starts a new one.
    assert (row['user_id'], row['conversation_id'], row['tagging_blocked']) == ('adam', '', '')
    assert row['tasks'][0]['document_action']['tagging']['tags'] == SETUP['tags']


def test_people_who_cannot_tag_cannot_take_a_workflow_over(api):
    workflow_id = saved(api)
    assert access.tagging_run_as(current(api, workflow_id), user_id='uma', settings=api.settings)['can_take_over'] is False
    assert api.call_workflows(RUN_AS_ME.format(workflow_id), user='uma')[0] == 403
    assert current(api, workflow_id)['user_id'] == 'dora'


def test_a_running_a_missing_and_another_kind_of_workflow_keep_their_person(api):
    workflow_id = saved(api)
    current(api, workflow_id)['active_run_id'] = 'now'
    status, body = api.call_workflows(RUN_AS_ME.format(workflow_id), user='adam')
    assert status == 409 and 'running' in body['error']
    assert api.call_workflows(RUN_AS_ME.format('missing'), user='adam')[0] == 404
    fields = draft()
    fields['tasks'][0]['document_action'] = {'type': 'none'}
    api.user = 'dora'
    other = store.save_group_workflow('gx', fields, actor_user_id='dora')['id']
    assert api.call_workflows(RUN_AS_ME.format(other), user='adam')[0] == 404
    assert current(api, other)['user_id'] == current(api, workflow_id)['user_id'] == 'dora'


def test_the_group_list_says_who_only_for_workflows_that_tag(api):
    saved(api)
    fields = draft(name='Plain')
    fields['tasks'][0]['document_action'] = {'type': 'none'}
    store.save_group_workflow('gx', fields, actor_user_id='dora')
    status, body = api.call_workflows('/api/group/workflows', user='olga', method='GET')
    assert status == 200, body
    people = {row['name']: row.get('tagging_run_as') for row in body['workflows']}
    assert people['Plain'] is None and people['Daily tagging']['name'] == 'Dora Documents'


# -- documents a run gave up on --------------------------------------------------

def test_documents_a_run_gave_up_on_are_tried_again_when_asked(api):
    api.add_document('d0', 'text', at=NOW - 1000)
    workflow_id = saved(api)
    for _ in range(3):
        api.answers = ['nonsense', 'nonsense']
        run = go(api, workflow_id)
    numbers = _tagging_numbers(run['task_results'][0]['workflow_result'])
    assert (numbers['failed'], numbers['given_up'], numbers['runs_per_document']) == (1, 1, 3)
    asked = len(api.requests)
    assert go(api, workflow_id)['status'] == 'skipped' and len(api.requests) == asked

    path = f'/api/group/workflows/{workflow_id}/runs/{run["id"]}/tasks/tag/tagging/retry'
    assert api.call_workflows(path, user='uma')[0] == 403
    assert api.call_workflows(path) == (200, {'success': True, 'count': 1})
    api.answers = [answer('t1')]
    assert go(api, workflow_id)['status'] == 'completed' and api.documents['d0']['tags'] == ['forensics']


def test_trying_again_needs_the_run_the_task_and_an_idle_workflow(api):
    api.add_document('d0', 'text', at=NOW - 1000)
    workflow_id, other = saved(api), saved(api, name='Other')
    api.answers = ['nonsense', 'nonsense']
    run_id = go(api, workflow_id)['id']
    retry = '/api/group/workflows/{}/runs/{}/tasks/{}/tagging/retry'.format
    assert api.call_workflows(retry(workflow_id, 'missing', 'tag'))[0] == 404
    assert api.call_workflows(retry(other, run_id, 'tag'))[0] == 404, 'a run of another workflow'
    assert api.call_workflows(retry(workflow_id, run_id, 'gone'))[0] == 404
    # It failed in one run so far, and the next one tries it anyway.
    assert api.call_workflows(retry(workflow_id, run_id, 'tag')) == (200, {'success': True, 'count': 0})
    current(api, workflow_id)['active_run_id'] = 'now'
    assert api.call_workflows(retry(workflow_id, run_id, 'tag'))[0] == 409


def test_asking_twice_does_not_undo_a_later_try():
    given_up = [{'document_id': 'd0', 'state': 'failed', 'tried': [3, 0]}, {'document_id': 'd1', 'state': 'updated', 'tried': [0, 0]}]
    mark, count = retry_given_up({'to_ts': 5, 'retry': {'d0': [1, 0], 'd2': [2, 0]}}, given_up)
    assert count == 1 and mark == {'to_ts': 5, 'retry': {'d0': [1, 0], 'd2': [2, 0]}}


# -- what the editor is told -----------------------------------------------------

def test_the_editor_offers_tagging_only_while_it_is_on(api, monkeypatch):
    monkeypatch.setattr(editor, 'workflow_assist_available', lambda *_args, **_options: False)
    allowed = editor.get_workflow_editor_options('dora', api.settings, group_id='gx')['document_actions']['tag']
    assert allowed == {
        'enabled': True, 'workflow_max_documents': 3, 'new_tags': {'refused': 'administrator', 'most': 25}}
    refused = editor.get_workflow_editor_options('uma', api.settings, group_id='gx')['document_actions']['tag']
    assert 'tag documents' in refused['refusal']
    api.settings['enable_workflow_tagging'] = False
    assert 'tag' not in editor.get_workflow_editor_options('dora', api.settings, group_id='gx')['document_actions']


def test_a_step_that_did_not_tag_has_no_tagging_numbers():
    assert _tagging_numbers(None) is None and _tagging_numbers({'document_selection': {'count': 2}}) is None
    assert _tagging_numbers(json.loads('{"document_selection": {"tagging": {"matched": 1}}}')) == {'matched': 1}


if __name__ == '__main__':
    sys.exit(pytest.main([__file__, '-q']))
