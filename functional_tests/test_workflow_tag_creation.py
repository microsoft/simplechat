#!/usr/bin/env python3
# test_workflow_tag_creation.py
"""
Functional test for tags that a workflow creates.
Version: 1.0.500
Implemented in: 1.0.500

This test ensures that a tagging task creates tags only while the administrator, the workspace and the task all
allow it, that the model's proposals are checked in code and stay within the run's limit even when a run is
interrupted, that a tag that already exists is used instead of a second one, that the tag is saved before any
document gets it, and that a document shows which tags a workflow added without showing a workflow's name to
people who can't open it.
"""

import copy
import json
import sys
from pathlib import Path

import pytest
from flask import Flask, g

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'application' / 'single_app'))
sys.path.insert(0, str(ROOT / 'functional_tests'))

from test_workflow_document_tagging import SETUP, Engine, normalized, tag_action  # noqa: E402
from test_workflow_document_tagging_routes import TRY, api  # noqa: E402,F401 - api is a fixture
from test_workflow_document_tagging_run import NOW, current, draft, go, world  # noqa: E402,F401 - world is a fixture

import functions_document_origin as document_origin  # noqa: E402
import functions_document_provenance as provenance  # noqa: E402
import functions_group_document_management as management  # noqa: E402
import functions_group_workflows as store  # noqa: E402
import functions_workflow_editor as editor  # noqa: E402
import functions_workflow_tag_creation as creation  # noqa: E402
import functions_workflow_tagging as tagging  # noqa: E402
import functions_workflow_tagging_policy as policy  # noqa: E402
from content_screening.access import public_document_payload  # noqa: E402
from functions_workflow_definitions import WorkflowPublicValidationError, workflow_definition_revision  # noqa: E402

CREATES = {**SETUP, 'new_tags_per_run': 2}


def answer(*refs, new=(), why='It reports on evidence.'):
    """An answer from a model that may propose tags. ``new=None`` is one that may not."""
    return json.dumps({'tags': list(refs), 'why': why, **({} if new is None else {'new_tags': [{'name': name, 'why': f'Nothing else fits {name}.'} for name in new]})})


def rules(room=2, known=('forensics', 'statement', 'finance')):
    return policy.NewTags(room, set(known), creation.new_tag_name)


def creating(count, *replies, **fields):
    engine = Engine(count)
    engine.setup = {**CREATES, **fields}
    given = list(replies)
    engine.reply = lambda _name: given.pop(0)
    return engine


# -- the contract -------------------------------------------------------------------

def test_a_task_creates_no_tags_unless_it_says_how_many():
    assert policy.normalize_tagging(SETUP)['new_tags_per_run'] == 0
    assert policy.normalize_tagging({**CREATES, 'tags': []})['tags'] == []
    for wrong in (-1, 26, True, '5', None):
        with pytest.raises(policy.TaggingContractError) as error:
            policy.normalize_tagging({**SETUP, 'new_tags_per_run': wrong})
        assert error.value.code == 'tagging_new_tags_invalid'
    with pytest.raises(policy.TaggingContractError):
        policy.normalize_tagging({**SETUP, 'tags': []})
    assert normalized(tag_action(tagging_block=CREATES))['tagging']['new_tags_per_run'] == 2


def test_the_model_can_propose_a_tag_only_when_it_may():
    assert 'new_tags' not in policy.answer_schema({'t1': 'a'})['properties']
    schema = policy.answer_schema({}, rules())
    assert schema['required'] == ['tags', 'new_tags', 'why'] and 'enum' not in schema['properties']['tags']['items']
    assert policy.read_answer(answer(new=['custody']), {'t1': 'forensics'}, 3)[1][0]['code'] == 'answer_not_valid'


@pytest.mark.parametrize('new,left,most,codes', [
    (['chain of custody'], 2, 3, ['new_tag_name_invalid']), (['x' * 51], 2, 3, ['new_tag_name_invalid']),
    ([''], 2, 3, ['new_tag_name_invalid']), (['Finance'], 2, 3, ['new_tag_exists']),
    (['a', 'b'], 1, 3, ['new_tag_limit_reached']), (['a', 'b'], 2, 1, ['too_many_tags']),
])
def test_a_proposal_that_cannot_be_used_is_named_by_code(new, left, most, codes):
    given, findings = policy.read_answer(answer(new=new), {'t1': 'forensics'}, most, rules(left))
    assert given is None and [finding['code'] for finding in findings] == codes


def test_names_are_saved_the_way_other_tags_are():
    given, _ = policy.read_answer(answer('t1', new=[' Chain-Of-Custody ', 'chain-of-custody']), {'t1': 'forensics'}, 3, rules())
    assert given['tags'] == ['forensics'] and [tag['name'] for tag in given['new_tags']] == ['chain-of-custody']


# -- a run --------------------------------------------------------------------------

def test_a_new_tag_is_saved_first_used_and_listed_with_its_reason():
    engine = creating(2, answer(new=['custody']), answer('t3'))
    order = []
    services = Engine.services

    def recorded(self):
        built = services(self)
        return tagging.TaggingServices(**{**vars(built), **{
            'create_tag': lambda name: (order.append(('create', name)), built.create_tag(name))[1],
            'add_tags': lambda name, tags, why: (order.append(('add', *tags)), built.add_tags(name, tags, why))[1],
        }})

    engine.services = recorded.__get__(engine)
    result = engine.run()
    assert order == [('create', 'custody'), ('add', 'custody'), ('add', 'custody')]
    assert [row['tags'] for row in engine.documents.values()] == [['custody'], ['custody']]
    assert result['new_tags'] == {'limit': 2, 'refused': None, 'created': [
        {'name': 'custody', 'why': 'Nothing else fits custody.', 'documents': 2}]}
    assert 'New tag created in this run: custody.' in tagging.tagging_reply(result)


def test_a_proposed_tag_that_exists_is_offered_and_used_instead():
    engine = creating(1, answer(new=['finance']), answer('t3'))
    engine.tags.append('finance')
    result = engine.run()
    correction = json.loads(engine.messages[-1]['content'].split('\n\n', 1)[1])
    assert correction['problems'] == [{'code': 'new_tag_exists', 'name': 'finance', 'ref': 't3'}]
    assert correction['schema'] == engine.schema and engine.schema['properties']['tags']['items']['enum'] == ['t1', 't2', 't3']
    assert engine.documents['d0000']['tags'] == ['finance'] and engine.made == {} and result['new_tags']['created'] == []


def test_the_limit_is_for_the_whole_run_and_the_rest_can_use_what_exists():
    engine = creating(4, answer(new=['a']), answer(new=['b']), answer('t3', new=None), answer(new=None))
    result = engine.run()
    assert engine.made == {'a': 1, 'b': 1} and 'new_tags' not in engine.schema['properties']
    assert [row['tags'] for row in engine.documents.values()] == [['a'], ['b'], ['a'], []]
    assert 'as many as this task can create in one run' in tagging.tagging_reply(result)


def test_the_limit_holds_across_batches_and_an_interruption():
    engine = creating(30)
    engine.reply = lambda name: answer(new=[f'tag-{name}']) if 'new_tags' in engine.schema['properties'] else json.dumps({'tags': [], 'why': 'x'})
    engine.crash_after = 1
    with pytest.raises(KeyboardInterrupt):
        engine.run()
    assert list(engine.made) == ['tag-d0000']
    engine.crash_after = None
    result = engine.run(new=False)
    assert list(engine.made) == ['tag-d0000', 'tag-d0001'] and result['matched'] == 30
    assert [tag['name'] for tag in result['new_tags']['created']] == ['tag-d0000', 'tag-d0001']


def test_a_tag_that_was_created_just_before_an_interruption_is_not_created_twice():
    engine = creating(1, answer('t3'))
    engine.made = {'custody': 1}  # Saved by this run, which then stopped before it saved the document's outcome.
    result = engine.run()
    assert engine.documents['d0000']['tags'] == ['custody'] and list(engine.made) == ['custody']
    assert result['new_tags']['created'] == [{'name': 'custody', 'why': '', 'documents': 1}]


def test_later_runs_can_choose_a_tag_an_earlier_one_created():
    engine = creating(1, answer(new=['custody']))
    engine.run()
    engine.documents['d9'] = {'tags': [], 'time': 20_000}
    engine.reply = lambda _name: answer('t3')
    assert engine.run()['new_tags']['created'] == [] and engine.documents['d9']['tags'] == ['custody']


@pytest.mark.parametrize('refused,words', [('administrator', 'administrator'), ('workspace', 'This workspace')])
def test_a_run_goes_on_with_existing_tags_when_creating_is_turned_off(refused, words):
    engine = creating(1, json.dumps({'tags': ['t1'], 'why': 'It fits.'}))
    engine.new_refused = refused
    result = engine.run()
    assert result['updated'] == 1 and result['new_tags']['refused'] == refused and words in tagging.tagging_reply(result)


def test_a_task_that_only_creates_tags_stops_when_it_cannot():
    engine = creating(1, answer(new=['custody']), tags=[])
    assert engine.run()['updated'] == 1
    stopped = creating(1, tags=[])
    stopped.new_refused = 'workspace'
    with pytest.raises(tagging.TaggingBlocked) as error:
        stopped.run()
    assert error.value.code == 'tagging_new_tags_off' and stopped.asked == []


def test_a_tag_that_cannot_be_saved_fails_only_its_document():
    engine = creating(2, answer(new=['custody']), answer('t1'))
    built = Engine.services(engine)

    def refuse(_name):
        raise tagging.DocumentFailed('new_tag_not_saved')

    engine.services = lambda: tagging.TaggingServices(**{**vars(built), 'create_tag': refuse})
    result = engine.run()
    assert (result['failed'], result['updated'], result['codes']) == (1, 1, {'new_tag_not_saved': 1})
    assert engine.documents['d0000']['tags'] == []


# -- a group's tags, through the production store and routes --------------------------

@pytest.fixture
def room(api, monkeypatch):  # noqa: F811
    """The group with tag creation on, its definitions kept as the group document keeps them."""
    api.settings['enable_workflow_tag_creation'] = True
    api.groups['gx']['workflows_can_create_tags'] = True
    api.people = {}

    def context(user_id, group_id, operation):
        assert operation == 'manage_tags'
        group = api.groups[group_id]
        if user_id not in ('olga', 'adam', *group['documentManagers']):
            raise PermissionError('No.')
        return copy.deepcopy(group), 'DocumentManager', api.settings

    def patch(_user, group_id, group, changes, removals=()):
        api.groups[group_id].setdefault('tag_definitions', {}).update(changes)
        return api.groups[group_id]

    def guard(group_id, change, *, cache_reason):
        if group_id not in api.groups:
            return None
        api.groups[group_id] = change(copy.deepcopy(api.groups[group_id]))
        return api.groups[group_id]

    def save_settings(user_id, fields, **_options):
        api.people.setdefault(user_id, {}).update(fields)
        return True

    monkeypatch.setattr(management, 'require_group_document_management_context', context)
    monkeypatch.setattr(management, '_patch_tag_definitions', patch)
    monkeypatch.setattr(creation, 'get_settings', lambda: api.settings)
    monkeypatch.setattr(creation, 'find_group_by_id', lambda group_id: api.groups.get(group_id))
    monkeypatch.setattr(creation, 'update_group_document_with_etag_guard', guard)
    monkeypatch.setattr(creation, 'get_user_settings', lambda user_id: {'settings': api.people.get(user_id, {}), '_etag': 'a'})
    monkeypatch.setattr(creation, 'update_user_settings', save_settings)
    monkeypatch.setattr(creation, 'get_workspace_tag_definitions', lambda user_id, group_id=None: (
        api.groups[group_id].get('tag_definitions') or {} if group_id
        else (api.people.get(user_id, {}).get('tag_definitions') or {}).get('personal') or {}))
    monkeypatch.setattr(creation, 'get_workspace_tags', lambda _user, group_id=None: [{'name': 'in-use'}])
    return api


def saved(room, user='dora', **tagging_fields):
    body = draft()
    body['tasks'][0]['document_action']['tagging'] = {**CREATES, **tagging_fields}
    room.user = user
    return store.save_group_workflow('gx', body, actor_user_id=user)['id']


def test_a_group_workflow_creates_a_tag_and_later_runs_use_it(room):
    room.add_document('d0', 'text', at=NOW - 1000)
    room.add_document('d1', 'text', at=NOW - 900)
    workflow_id = saved(room)
    room.answers = [answer(new=['custody']), answer('t3')]
    run = go(room, workflow_id)
    definition = room.groups['gx']['tag_definitions']['custody']
    assert definition['created_by_workflow'] == {'workflow_id': workflow_id, 'task_id': 'tag', 'run_id': run['id']}
    assert definition['color'].startswith('#') and definition['created_at']
    assert [room.documents[name]['tags'] for name in ('d0', 'd1')] == [['custody'], ['custody']]
    summary = run['task_results'][0]['workflow_result']['document_selection']['tagging']
    assert summary['new_tags']['created'] == [{'name': 'custody', 'why': 'Nothing else fits custody.', 'documents': 2}]

    room.add_document('d2', 'text', at=NOW + 100)
    room.answers = [answer('t3')]
    assert go(room, workflow_id)['success'] and room.documents['d2']['tags'] == ['custody']


def test_a_tag_that_is_only_in_use_counts_as_existing(room):
    assert 'in-use' in creation.new_tags_for_run({'id': 'w', 'user_id': 'dora', 'group_id': 'gx'}, task_id='a', run_id='r')['known']


def test_somebody_else_creating_the_same_tag_first_is_not_a_failure(room):
    workflow = {'id': 'w', 'user_id': 'dora', 'group_id': 'gx'}
    assert creation.create_workflow_tag(workflow, 'forensics', task_id='a', run_id='r') is False
    assert creation.create_workflow_tag(workflow, 'custody', task_id='a', run_id='r') is True
    room.groups['gx']['workflows_can_create_tags'] = False
    with pytest.raises(tagging.DocumentFailed):
        creation.create_workflow_tag(workflow, 'other', task_id='a', run_id='r')
    assert 'other' not in room.groups['gx']['tag_definitions']


def test_a_group_that_changes_while_a_tag_is_saved_is_read_again(room, monkeypatch):
    refused = [management._vocabulary_conflict(), management._vocabulary_conflict()]
    patched = management._patch_tag_definitions

    def patch(*args, **options):
        if refused:
            raise refused.pop()
        return patched(*args, **options)

    monkeypatch.setattr(management, '_patch_tag_definitions', patch)
    assert management.add_workflow_tag_definition('dora', 'gx', 'custody', {'color': '#000000'}) is True
    refused.extend(management._vocabulary_conflict() for _ in range(3))
    with pytest.raises(management.GroupDocumentOperationError):
        management.add_workflow_tag_definition('dora', 'gx', 'another', {'color': '#000000'})


def test_a_personal_tag_keeps_the_others(room):
    room.people['ann'] = {'workflowsCanCreateTags': True, 'tag_definitions': {'personal': {'mine': {'color': '#111111'}}, 'other': 1}}
    assert creation.create_workflow_tag({'id': 'w', 'user_id': 'ann'}, 'custody', task_id='a', run_id='r') is True
    stored = room.people['ann']['tag_definitions']
    assert set(stored['personal']) == {'mine', 'custody'} and stored['other'] == 1


def test_a_task_that_could_not_create_tags_is_told_again_after_it_could(room):
    workflow_id = saved(room, tags=[])
    for told in (1, 2):
        room.groups['gx']['workflows_can_create_tags'] = False
        room.add_document('d0', 'text', at=room.now + 30)
        for _again in range(2):
            assert go(room, workflow_id)['success'] is False
            assert current(room, workflow_id)['tagging_blocked'] == 'tagging_new_tags_off'
            assert len(room.tag_notices) == told * 2, 'the owner and the admin'
        room.groups['gx']['workflows_can_create_tags'] = True
        room.documents.clear()
        assert go(room, workflow_id)['status'] == 'skipped' and current(room, workflow_id)['tagging_blocked'] == ''


@pytest.mark.parametrize('off', ['administrator', 'workspace'])
def test_a_new_task_cannot_be_saved_while_creating_is_off_and_an_old_one_still_can(room, off):
    workflow_id = saved(room, user='adam')
    if off == 'administrator':
        room.settings['enable_workflow_tag_creation'] = False
    else:
        room.groups['gx']['workflows_can_create_tags'] = False
    with pytest.raises(WorkflowPublicValidationError) as error:
        saved(room, user='adam')
    assert 'create tags' in str(error.value)
    before = current(room, workflow_id)
    changed = {**draft(), 'id': workflow_id, 'name': 'Another name', 'definition_revision': workflow_definition_revision(before)}
    changed['tasks'][0]['document_action']['tagging'] = CREATES
    store.save_group_workflow('gx', changed, actor_user_id='adam')
    assert current(room, workflow_id)['name'] == 'Another name'
    assert saved(room, user='adam', new_tags_per_run=0)


def test_a_try_out_shows_a_new_tag_and_creates_nothing(room):
    room.add_document('d0', 'text', at=NOW)
    before = copy.deepcopy(room.groups)
    room.answers = [answer('t1', new=['custody'])]
    status, body = room.call_workflows(TRY, tagging=CREATES, document_id='d0')
    assert status == 200, body
    assert body['tags'] == ['forensics'] and body['new_tags'] == [{'name': 'custody', 'why': 'Nothing else fits custody.'}]
    assert room.groups == before


# -- the workspace's switch ------------------------------------------------------------

GROUP_SWITCH = '/api/groups/gx/workflow-tag-creation'
OWN_SWITCH = '/api/user/workflow-tag-creation'


def test_the_owner_and_admins_change_the_groups_switch_and_members_only_see_it(room):
    room.groups['gx']['workflows_can_create_tags'] = False
    status, body = room.call_workflows(GROUP_SWITCH, user='uma', method='GET', group=None)
    assert (status, body) == (200, {'available': True, 'allowed': False, 'can_change': False})
    for user in ('uma', 'dora'):
        assert room.call_switch(GROUP_SWITCH, user, allowed=True)[0] == 403
    assert room.call_switch(GROUP_SWITCH, 'mallory', allowed=True)[0] == 403
    status, body = room.call_switch(GROUP_SWITCH, 'adam', allowed=True)
    assert (status, body['allowed'], body['can_change']) == (200, True, True)
    assert room.groups['gx']['name'] == 'Vendor review' and room.groups['gx']['workflows_can_create_tags'] is True
    for wrong in ({}, {'allowed': 'yes'}, {'allowed': True, 'group_id': 'gy'}):
        assert room.call_switch(GROUP_SWITCH, 'adam', **wrong)[0] == 400


def test_a_switch_cannot_change_while_the_administrator_or_an_archive_forbids_it(room):
    room.groups['gx']['lifecycle'] = {'archive': {'state': 'archived'}}
    assert room.call_switch(GROUP_SWITCH, 'adam', allowed=False)[0] == 409
    assert room.groups['gx']['workflows_can_create_tags'] is True
    room.settings['enable_workflow_tag_creation'] = False
    assert room.call_switch(GROUP_SWITCH, 'adam', allowed=False)[0] == 409
    assert room.call_workflows(GROUP_SWITCH, user='adam', method='GET', group=None)[1]['available'] is False


def test_a_person_changes_the_switch_of_their_own_workspace(room):
    room.settings['allow_user_workflows'] = True
    assert room.call_switch(OWN_SWITCH, 'uma', allowed=True)[1] == {'available': True, 'allowed': True, 'can_change': True}
    assert room.people == {'uma': {'workflowsCanCreateTags': True}}
    assert creation.new_tags_refusal({'user_id': 'uma'}, settings=room.settings) is None
    assert creation.new_tags_refusal({'user_id': 'adam'}, settings=room.settings) == 'workspace'


@pytest.fixture(autouse=True)
def _switch_calls(request):
    if 'room' not in request.fixturenames:
        return
    room = request.getfixturevalue('room')
    room.call_switch = lambda path, user, **body: room.call_workflows(path, user=user, method='PATCH', group=None, **body)


# -- which tags a workflow added ---------------------------------------------------------

SOURCES = {'tags': {
    'forensics': {'workflow': {'workflow_id': 'w', 'task_id': 'a', 'run_id': 'r', 'at': '2026-12-28T06:00:00+00:00', 'why': 'A lab report.'}},
    'mine': {'person': {'user_id': 'dora', 'at': '2026-12-27T06:00:00+00:00'}}, 'synced': {'file_sync': ['s']},
    'gone': {'workflow': {'workflow_id': 'w'}},
}}
DOCUMENT = {'id': 'one', 'group_id': 'gx', 'user_id': 'dora', 'file_name': 'one.pdf', 'status': 'Processing complete',
            'tags': ['mine', 'forensics', 'synced', 'old'], 'tag_sources': SOURCES}


def test_a_list_says_only_which_tags_a_workflow_added():
    shown = public_document_payload(DOCUMENT)
    assert shown['workflow_tags'] == ['forensics'] and 'tag_sources' not in shown and 'tag_origins' not in shown
    assert 'A lab report.' not in json.dumps(shown) and 'dora' not in json.dumps(shown['workflow_tags'])
    # What a document claims about itself is never passed on.
    claimed = public_document_payload({**DOCUMENT, 'tag_sources': {}, 'workflow_tags': ['mine'], 'tag_origins': [{'tag': 'mine'}]})
    assert 'workflow_tags' not in claimed and 'tag_origins' not in claimed


@pytest.fixture
def opened(world, monkeypatch):  # noqa: F811
    import functions_group
    world.can_open = True
    monkeypatch.setattr(functions_group, 'find_group_by_id', lambda group_id: world.groups.get(group_id))
    monkeypatch.setattr(provenance, '_current_settings', lambda: world.settings)
    monkeypatch.setattr(provenance, '_session_user_roles', lambda: [])
    monkeypatch.setattr(provenance, '_authorized_workflow', lambda user, kind, scope, workflow_id, *_rest: (
        {'name': 'Daily tagging'} if world.can_open and (kind, scope, workflow_id) == ('group', 'gx', 'w') else None))
    return world


def test_a_document_says_who_added_each_tag(opened):
    origins = {origin['tag']: origin for origin in provenance.resolve_tag_origins('uma', DOCUMENT)}
    assert set(origins) == {'mine', 'forensics', 'synced'}  # Nothing is known about the old one.
    assert origins['forensics']['label'] == 'Added by the workflow Daily tagging' and origins['forensics']['why'] == 'A lab report.'
    assert origins['forensics']['href'] == '/groups/gx/workflows?workflow_id=w&run_id=r'
    assert origins['mine']['label'] == 'Added by Dora Documents' and origins['synced']['label'] == 'Added by File Sync'
    assert provenance.resolve_tag_origins('dora', DOCUMENT)[0]['label'] == 'Added by you'


def test_the_group_is_read_once_for_a_document_however_many_tags_people_added(opened, monkeypatch):
    import functions_group
    reads = []
    monkeypatch.setattr(functions_group, 'find_group_by_id', lambda group_id: reads.append(group_id) or opened.groups.get(group_id))
    tags = [f'tag-{number}' for number in range(6)]
    added = {tag: {'person': {'user_id': 'dora' if number % 2 else 'uma', 'at': '2026-12-27T06:00:00+00:00'}}
             for number, tag in enumerate(tags)}
    document = {**DOCUMENT, 'tags': tags, 'tag_sources': {**SOURCES, 'tags': added}}
    labels = [origin['label'] for origin in provenance.resolve_tag_origins('uma', document)]
    assert labels == ['Added by you', 'Added by Dora Documents'] * 3 and reads == ['gx']
    # A group that is gone is also asked for once, and the reader's own tags need no read.
    reads.clear()
    labels = [origin['label'] for origin in provenance.resolve_tag_origins('uma', {**document, 'group_id': 'gone'})]
    assert labels == ['Added by you', 'Added by a person'] * 3 and reads == ['gone']
    reads.clear()
    assert provenance.resolve_tag_origins('uma', {**document, 'tags': tags[::2]}) and reads == []


def test_people_who_cannot_open_the_workflow_or_the_group_get_no_names(opened):
    opened.can_open = False
    shown = json.dumps(provenance.resolve_tag_origins('mallory', DOCUMENT))
    assert 'Added by a workflow' in shown and 'Added by a person' in shown
    for secret in ('Daily tagging', 'A lab report.', 'Dora', 'dora', '"href"', '"why"', '"w"'):
        assert secret not in shown


def test_the_details_are_attached_only_where_they_were_resolved(opened):
    with Flask('tag-origins').test_request_context('/'):
        provenance.remember_document_origin_summary('uma', DOCUMENT)
        shown = document_origin.attached_origin_summary(public_document_payload(DOCUMENT))
        assert [origin['tag'] for origin in shown['tag_origins']] == ['mine', 'forensics', 'synced'] and 'origin_summary' not in shown
        other = document_origin.attached_origin_summary({**public_document_payload(DOCUMENT), 'id': 'two'})
        assert 'tag_origins' not in other
        held = document_origin.attached_origin_summary({'id': 'one', 'file_name': 'one.pdf'})
        assert 'tag_origins' not in held
        g.pop(document_origin._TAG_ORIGINS_STASH)
        provenance.remember_document_origin_summary('uma', {**DOCUMENT, 'tag_sources': {}})
        assert not hasattr(g, document_origin._TAG_ORIGINS_STASH)


def test_the_editor_says_which_switch_is_off(room, monkeypatch):
    monkeypatch.setattr(editor, 'get_settings', lambda *_args, **_options: room.settings, raising=False)
    author = {'user_id': 'adam', 'group_id': 'gx'}
    assert creation.new_tags_refusal(author, settings=room.settings) is None
    room.groups['gx']['workflows_can_create_tags'] = False
    assert creation.new_tags_refusal(author, settings=room.settings) == 'workspace'
    room.settings['enable_workflow_tagging'] = False
    assert creation.new_tags_refusal(author, settings=room.settings) == 'administrator'


if __name__ == '__main__':
    sys.exit(pytest.main([__file__, '-q']))
