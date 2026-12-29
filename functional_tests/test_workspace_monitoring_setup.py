#!/usr/bin/env python3
# test_workspace_monitoring_setup.py
"""
Functional test for setting up a group's monitor and starting its runs.
Version: 1.0.490
Implemented in: 1.0.472

This test ensures that only the Owner sets monitoring up while every member can see it, that the
administrator's limits always hold, that nobody else can change, delete or run the managed workflow,
that pausing keeps the place and turning on again starts a new one, that a scheduled run is always on
the authority of the current Owner, that a monitor which can't run says why once and never holds up
the scheduler, and that deleting a group removes its monitoring unless a legal hold keeps it.

The services, routes, scheduler, workflow runtime and runner are the production ones. Storage,
search and the model are stand-ins.
"""

import copy
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'application' / 'single_app'))
sys.path.insert(0, str(ROOT / 'functional_tests'))

from test_support.offline_cosmos import install_offline_cosmos  # noqa: E402

install_offline_cosmos()

import background_tasks  # noqa: E402
import functions_group_workflows as group_workflows  # noqa: E402
import functions_workflow_runtime as runtime  # noqa: E402
import functions_workspace_monitoring as monitoring  # noqa: E402
import functions_workspace_monitoring_policy as policy  # noqa: E402
from functions_workflow_definition_store import WorkflowDefinitionConflict  # noqa: E402
from test_support.monitoring_world import DAY, NOW, WEEKDAYS, build_world, forget_routes  # noqa: E402

CHANGES = (
    ('PUT', '/monitoring', {'schedule': WEEKDAYS}), ('POST', '/monitoring/turn-on', {}),
    ('POST', '/monitoring/pause', {}), ('POST', '/monitoring/resume', {}),
    ('POST', '/monitoring/turn-off', {}), ('POST', '/monitoring/run', {}),
)
READS = ('/monitoring', '/monitoring/runs', '/monitoring/findings', '/monitoring/findings/summary')


@pytest.fixture
def world(monkeypatch):
    world = build_world(monkeypatch)
    monkeypatch.setattr(background_tasks, 'acquire_distributed_task_lock', lambda *_args, **_kwargs: {'id': 'lock'})
    monkeypatch.setattr(background_tasks, 'release_distributed_task_lock', lambda *_args: None)
    monkeypatch.setattr(background_tasks, 'get_due_personal_workflows', lambda **_kwargs: [], raising=False)
    yield world
    forget_routes()


def make_due(world):
    world.workflow['next_run_at'] = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()


def schedule_passes(world):
    """One pass of the real scheduler over workflows that are due."""
    make_due(world)
    return background_tasks.check_due_workflows_once()


def next_run_is_later(world):
    return datetime.fromisoformat(world.workflow['next_run_at']) > datetime.now(timezone.utc)


# -- who may do what ---------------------------------------------------------------

@pytest.mark.parametrize('off', [
    'enable_workspace_monitoring', 'enable_workspace_follow_ups', 'allow_group_workflows', 'enable_group_workspaces'])
def test_every_route_is_missing_until_everything_it_needs_is_on(world, off):
    world.settings[off] = False
    for path in READS:
        assert world.call('GET', path) == (404, {'error': 'Not found.'})
    for method, path, body in CHANGES:
        assert world.call(method, path, **body)[0] == 404


def test_only_the_owner_changes_monitoring_and_every_member_sees_it(world):
    world.set_up()
    for user in ('adam', 'dora', 'uma'):
        for method, path, body in CHANGES:
            assert world.call(method, path, user=user, **body)[0] == 403, (user, path)
        for path in READS:
            assert world.call('GET', path, user=user)[0] == 200, (user, path)
    seen = {user: world.ok('GET', user=user) for user in ('olga', 'adam', 'uma')}
    assert [(row['can_set_up'], row['can_review']) for row in seen.values()] == [
        (True, True), (False, True), (False, False)]
    for path in READS:
        assert world.call('GET', path, user='stranger')[0] == 403


def test_a_group_that_may_not_use_workflows_cannot_be_monitored(world):
    world.settings.update(require_group_assignment_for_group_workflows=True, group_workflow_allowed_group_ids=['gy'])
    assert world.call('PUT', schedule=WEEKDAYS)[0] == 403


# -- the setup ---------------------------------------------------------------------

def test_the_first_save_needs_a_schedule_and_leaves_monitoring_off(world):
    assert world.call('PUT', what_matters='Dates')[0] == 400
    assert world.ok('GET')['state'] == 'off'
    saved = world.ok('PUT', schedule=WEEKDAYS, what_matters=' Dates ')
    assert (saved['state'], saved['what_matters'], saved['compare_earlier']) == ('off', 'Dates', True)
    assert saved['runs_as'] == {'user_id': 'olga', 'display_name': 'Olga Owner'}
    assert not world.workflows.items, 'nothing is scheduled before it is turned on'


@pytest.mark.parametrize('body', [
    {'schedule': {'unit': 'minutes', 'value': 5}}, {'schedule': 'daily'}, {'schedule': {**WEEKDAYS, 'time_of_day': '6'}},
    {'compare_earlier': 'yes'}, {'what_matters': 'x' * 2001}, {'what_matters': 5}, {'limits': {'max_tokens_per_run': 0}},
    {'limits': {'max_tokens_per_run': True}}, {'limits': {'max_documents_per_run': 26}}, {'limits': {'other': 1}},
    {'limits': []}, {'state': 'on'},
])
def test_a_setting_that_is_not_allowed_is_refused_and_changes_nothing(world, body):
    before = world.ok('PUT', schedule=WEEKDAYS)
    assert world.call('PUT', revision=before['revision'], **body)[0] == 400
    assert world.ok('GET') == before


def test_the_most_frequent_schedule_the_administrator_allows_holds(world):
    world.settings['workspace_monitoring_most_frequent'] = 'weekly'
    base = {name: WEEKDAYS[name] for name in ('kind', 'time_of_day', 'timezone')}
    weekly = {**base, 'frequency': 'weekly'}
    assert world.call('PUT', schedule=WEEKDAYS)[0] == 400
    assert world.call('PUT', schedule={**weekly, 'days_of_week': ['monday', 'thursday']})[0] == 400
    monthly = world.ok('PUT', schedule={**base, 'frequency': 'monthly', 'day_of_month': 1})
    assert monthly['allowed_frequencies'] == ['weekly', 'monthly']
    world.ok('PUT', revision=monthly['revision'], schedule={**weekly, 'days_of_week': ['monday']})


def test_a_lower_administrator_limit_wins_over_the_owners_choice(world):
    payload = world.ok('PUT', schedule=WEEKDAYS, limits={'max_tokens_per_run': 400_000})
    assert payload['effective_limits']['max_tokens_per_run'] == 400_000
    world.settings['workspace_monitoring_max_tokens_per_run'] = 100_000
    assert world.ok('GET')['effective_limits'] == {
        'max_tokens_per_run': 100_000, 'max_documents_per_run': 25, 'max_run_minutes': 30,
        'max_outside_checks_per_run': 25, 'max_tool_calls_per_request': 8}


def test_two_people_cannot_overwrite_each_other(world):
    first = world.ok('PUT', schedule=WEEKDAYS)
    world.ok('PUT', revision=first['revision'], what_matters='Dates')
    assert world.call('PUT', revision=first['revision'], what_matters='Amounts')[0] == 409
    assert world.call('PUT', what_matters='Amounts')[0] == 409
    assert world.ok('GET')['what_matters'] == 'Dates'


def test_a_run_that_ends_does_not_refuse_the_owners_open_form(world):
    opened = world.set_up()
    world.groups['gx']['owner'] = {}
    schedule_passes(world)
    world.groups['gx']['owner'] = {'id': 'olga'}
    assert world.monitor['attention'], 'the record changed since the form was opened'
    assert world.ok('PUT', revision=opened['revision'], what_matters='Dates')['what_matters'] == 'Dates'


def test_a_new_schedule_reaches_the_workflow_that_is_running_on_it(world):
    payload = world.set_up()
    marks = copy.deepcopy(world.workflow['selection_watermarks'])
    world.ok('PUT', revision=payload['revision'], schedule={**WEEKDAYS, 'time_of_day': '18:30'})
    assert world.workflow['schedule']['time_of_day'] == '18:30' and world.workflow['is_enabled'] is True
    assert 'T18:30' in world.workflow['next_run_at'] and world.workflow['selection_watermarks'] == marks


# -- on, paused and off --------------------------------------------------------------

def test_turning_on_starts_from_now_and_only_once(world):
    assert world.call('POST', '/monitoring/turn-on')[0] == 409, 'set it up first'
    payload = world.set_up()
    [mark] = world.workflow['selection_watermarks'].values()
    assert payload['state'] == 'on' and mark['timestamp'] == NOW and next_run_is_later(world)
    assert world.call('POST', '/monitoring/turn-on')[0] == 409


@pytest.mark.parametrize('days', [-1, 366, True, '7', 1.5])
def test_looking_back_has_bounds(world, days):
    world.set_up(turn_on=False)
    assert world.call('POST', '/monitoring/turn-on', look_back_days=days)[0] == 400
    assert world.ok('GET')['state'] == 'off'


def test_documents_added_while_paused_are_read_after_it_goes_on(world):
    world.add_follow_up('Signed copy')
    world.set_up(compare_earlier=False)
    assert world.ok('POST', '/monitoring/pause')['state'] == 'paused'
    assert world.workflow['is_enabled'] is False
    for path in ('/monitoring/pause', '/monitoring/turn-on', '/monitoring/run'):
        assert world.call('POST', path)[0] == 409
    world.add_document('meanwhile', 'The signed copy.', at=NOW + 10)
    world.ok('POST', '/monitoring/resume')
    assert world.run()['monitoring']['new_documents'] == 1


def test_turning_on_again_starts_from_that_moment(world):
    world.add_follow_up('Signed copy')
    world.set_up(compare_earlier=False)
    world.ok('POST', '/monitoring/turn-off')
    assert world.call('POST', '/monitoring/turn-off')[0] == 409
    world.add_document('unwatched', 'The signed copy.', at=NOW + 10)
    world.now += DAY
    world.ok('POST', '/monitoring/turn-on')
    assert world.run()['status'] == 'skipped'


def test_turning_on_again_can_look_back_further_than_the_last_run(world):
    world.add_follow_up('Signed copy')
    world.set_up(compare_earlier=False)
    world.now += 5 * DAY
    world.run()
    world.add_document('older', 'The signed copy.', at=NOW - DAY)
    world.ok('POST', '/monitoring/turn-off')
    world.ok('POST', '/monitoring/turn-on', look_back_days=30)
    assert world.run()['monitoring']['new_documents'] == 1


def test_it_cannot_be_turned_on_while_the_last_run_is_still_working(world):
    world.set_up()
    run_id = world.ok('POST', '/monitoring/run')['run']['id']
    assert world.call('POST', '/monitoring/run')[0] == 409
    world.ok('POST', '/monitoring/turn-off')
    assert world.call('POST', '/monitoring/turn-on')[0] == 409
    assert world.work(run_id)['status'] == 'skipped', 'a run that starts after turning off does nothing'
    world.ok('POST', '/monitoring/turn-on')


# -- the managed workflow --------------------------------------------------------------

def test_nobody_else_can_change_or_run_the_managed_workflow(world):
    world.set_up()
    stored = copy.deepcopy(world.workflow)
    payload = {**stored, 'name': 'Mine now', 'workflow_id': stored['id']}
    with pytest.raises(WorkflowDefinitionConflict):
        group_workflows.build_group_workflow_document('gx', payload, 'olga')
    for user in ('adam', 'uma', None):
        with pytest.raises(PermissionError):
            runtime.queue_durable_workflow_run(stored, actor_user_id=user)
    assert world.workflow == stored


def test_a_workflow_is_the_monitor_by_its_id_in_its_own_group_only():
    identity = policy.monitor_workflow_id('gx')
    assert policy.is_monitor_workflow({'group_id': 'gx', 'id': identity})
    for other in ({'group_id': 'gy', 'id': identity}, {'id': identity}, {'group_id': 'gx', 'id': 'x', 'managed_by': 'workspace_monitoring'}, None):
        assert not policy.is_monitor_workflow(other)


# -- scheduled runs ----------------------------------------------------------------------

def test_a_scheduled_run_is_on_the_authority_of_the_current_owner(world):
    world.set_up()
    world.groups['gx']['owner'] = {'id': 'uma', 'displayName': 'Uma User'}
    [result] = schedule_passes(world)
    assert result['success'] is True and next_run_is_later(world)
    run = world.work(world.workflow['active_run_id'])
    assert (run['triggered_by'], run['trigger_source'], run['status']) == ('uma', 'scheduled', 'skipped')


@pytest.mark.parametrize('trouble, code', [
    ({'status': 'locked'}, 'workspace_read_only'),
    ({'owner': {}}, 'owner_unavailable'),
])
def test_a_monitor_that_cannot_run_says_why_once_and_goes_on_by_itself(world, trouble, code):
    world.set_up()
    good = copy.deepcopy(world.groups['gx'])
    world.groups['gx'].update(trouble)
    for _pass in range(3):
        assert [row['success'] for row in schedule_passes(world)] == [False]
        assert next_run_is_later(world), 'it waits for its next time instead of being tried again at once'
    attention = world.ok('GET', user='adam')['attention']
    assert attention['code'] == code and attention['message'] == policy.ATTENTION_MESSAGES[code]
    assert len(world.notices) == (1 if code == 'owner_unavailable' else 2)

    world.groups['gx'] = good
    assert schedule_passes(world)[0]['success'] is True
    world.work(world.workflow['active_run_id'])
    assert world.monitor['attention'] is None


def test_a_group_being_archived_gets_no_run_and_no_change_to_its_record(world):
    world.set_up()
    before = copy.deepcopy(world.monitor)
    world.groups['gx']['lifecycle'] = {'archive': {'state': 'archiving', 'archive_id': 'a'}}
    assert [row['success'] for row in schedule_passes(world)] == [False]
    assert next_run_is_later(world) and world.monitor == before and not world.notices


def test_an_owner_who_has_to_accept_the_agreement_is_named_as_the_reason(world):
    world.set_up()
    world.settings['enable_group_workspace_agreements'] = True
    world.groups['gx']['workspace_agreement'] = {'enabled': True, 'ask_on': ['chat'], 'version': 1, 'text': 'Terms.'}
    schedule_passes(world)
    assert world.monitor['attention']['code'] == 'workspace_agreement' and next_run_is_later(world)
    world.accepted.add('olga')
    assert schedule_passes(world)[0]['success'] is True


@pytest.mark.parametrize('archive, code', [
    ({'state': 'archiving'}, 'workspace_archiving'), ({'state': 'gaps'}, 'workspace_archiving'),
    ({'state': 'archived', 'finished_at': '2026-12-01T00:00:00Z'}, 'workspace_archived'),
])
def test_an_archived_group_says_it_is_archived_though_nothing_was_recorded(world, archive, code):
    world.set_up()
    world.groups['gx'].update(status='locked', lifecycle={'archive': {'archive_id': 'a', **archive}})
    shown = world.ok('GET', user='uma')
    assert (shown['state'], shown['attention']) == ('on', None)
    assert shown['blocked'] == {'code': code, 'message': policy.ATTENTION_MESSAGES[code]}


@pytest.mark.parametrize('trouble, code', [
    (lambda world: world.groups['gx'].update(status='locked'), 'workspace_read_only'),
    (lambda world: world.groups['gx'].update(owner={}), 'owner_unavailable'),
])
def test_what_stops_a_run_is_named_before_the_next_scheduled_time(world, trouble, code):
    world.set_up()
    assert world.ok('GET')['blocked'] is None
    trouble(world)
    blocked = world.ok('GET', user='uma')['blocked']
    assert (blocked or {}).get('code') == code


def test_the_agreement_the_owner_has_to_accept_is_named_until_they_do(world):
    world.set_up()
    world.settings['enable_group_workspace_agreements'] = True
    world.groups['gx']['workspace_agreement'] = {'enabled': True, 'ask_on': ['chat'], 'version': 1, 'text': 'Terms.'}
    assert world.ok('GET', user='uma')['blocked']['code'] == 'workspace_agreement'
    world.accepted.add('olga')
    assert world.ok('GET', user='uma')['blocked'] is None


def test_a_group_that_lost_its_workflows_says_so(world, monkeypatch):
    world.set_up()
    monkeypatch.setattr(monitoring, 'is_group_workflows_enabled_for_group', lambda *_args: False)
    assert world.ok('GET')['blocked']['code'] == 'workflows_unavailable'


def test_the_owner_sees_how_much_looking_back_would_read(world, monkeypatch):
    asked = []

    def candidates(scope, **request):
        asked.append((scope, request['group_ids'], request['uploaded_after']))
        return iter(range(7))

    monkeypatch.setattr(monitoring, 'iter_document_access_index_candidates', candidates)
    monkeypatch.setattr(monitoring.time, 'time', lambda: NOW)
    path = '/monitoring/look-back'
    assert world.ok('GET', path, query={'days': '2'}) == {'days': 2, 'documents': 7, 'more': False}
    since = datetime.fromtimestamp(NOW - 2 * DAY, timezone.utc).strftime('%Y-%m-%dT%H:%M:%S')
    assert asked == [('group', ['gx'], since)]
    monkeypatch.setattr(monitoring, 'LOOK_BACK_COUNT_LIMIT', 5)
    assert world.ok('GET', path, query={'days': '2'}) == {'days': 2, 'documents': 5, 'more': True}

    assert world.call('GET', path, user='adam', query={'days': '2'})[0] == 403
    for days in ('', '-1', '1.5', str(monitoring.MAX_LOOK_BACK_DAYS + 1)):
        assert world.call('GET', path, query={'days': days})[0] == 400, days

    def unavailable(*_args, **_kwargs):
        raise monitoring.DocumentAccessIndexEnumerationError()
        yield  # The real one is a generator, so it fails while it is read.

    monkeypatch.setattr(monitoring, 'iter_document_access_index_candidates', unavailable)
    assert world.ok('GET', path, query={'days': '2'})['documents'] is None


def test_a_run_that_waits_for_a_person_makes_way_for_the_next_one(world):
    world.set_up()
    schedule_passes(world)
    first = world.workflow['active_run_id']
    owner = world.groups['gx']['owner']
    world.groups['gx']['owner'] = {}
    world.groups['gx']['users'] = [row for row in world.groups['gx']['users'] if row['userId'] != 'olga']
    world.work(first)
    assert world.workflow['status'] == 'paused' and world.ok('GET', user='uma')['run_is_waiting'] is True
    world.groups['gx']['owner'] = owner
    world.groups['gx']['users'].append({'userId': 'olga'})
    assert schedule_passes(world)[0]['success'] is True
    assert world.workflow['active_run_id'] not in ('', first)
    assert world.runs.items[('gx', first)]['status'] == 'cancelled'


def test_turning_the_feature_off_stops_scheduled_runs_without_a_complaint(world):
    world.set_up()
    world.settings['enable_workspace_monitoring'] = False
    assert [row['success'] for row in schedule_passes(world)] == [False]
    assert next_run_is_later(world) and not world.notices and not world.runs.items


# -- archive, hold and deletion -------------------------------------------------------------

@pytest.mark.parametrize('state', ['archiving', 'gaps', 'archived'])
def test_an_archived_group_refuses_every_change_and_is_still_read(world, state):
    world.set_up()
    world.settings.update(enable_workspace_archive=True, enable_workspace_conversation_usage_index=True)
    world.groups['gx'].update(lifecycle={'archive': {'state': state, 'archive_id': 'a'}})
    for method, path, body in CHANGES:
        code, answer = world.call(method, path, **body)
        assert (code, answer['error_code']) == (409, 'group_archived'), (path, answer)
    assert world.ok('GET')['can_set_up'] is False


def test_deleting_a_group_removes_its_monitoring_and_only_its_own(world):
    world.set_up()
    world.work(world.ok('POST', '/monitoring/run')['run']['id'])
    world.ok('PUT', group='gy', schedule=WEEKDAYS)
    del world.groups['gx']
    assert monitoring.delete_group_monitoring('gx') is True
    assert {partition for partition, _id in world.records.items} == {'gy'}
    assert not world.workflows.items and not world.runs.items
    assert monitoring.delete_group_monitoring('gx') is True, 'nothing left to delete is not a failure'


def test_a_legal_hold_keeps_monitoring_when_a_group_is_deleted(world):
    world.set_up()
    world.held.add('gx')
    assert monitoring.delete_group_monitoring('gx') is False
    assert world.records.items and world.workflows.items


# -- administrator settings and activity --------------------------------------------------------

def test_monitoring_cannot_be_left_on_without_what_it_needs(world):
    errors = policy.workspace_monitoring_setting_errors
    assert errors({'enable_workspace_monitoring': True}, {}).keys() == {'enable_workspace_monitoring'}
    assert errors({'enable_workspace_follow_ups': False}, world.settings).keys() == {'enable_workspace_follow_ups'}
    assert errors({'allow_group_workflows': False}, world.settings).keys() == {'allow_group_workflows'}
    assert not errors({'enable_workspace_monitoring': False, 'allow_group_workflows': False}, world.settings)
    assert not errors({'app_title': 'x'}, {'enable_workspace_monitoring': True})


def test_each_change_is_in_the_activity_log_with_who_made_it(world):
    payload = world.set_up()
    world.ok('PUT', revision=payload['revision'], what_matters='')
    world.ok('POST', '/monitoring/pause')
    world.ok('POST', '/monitoring/resume')
    world.ok('POST', '/monitoring/turn-off')
    rows = [row for row in world.activity if row['activity_type'].startswith('workspace_monitoring_')]
    assert [row['activity_type'].removeprefix('workspace_monitoring_') for row in rows] == [
        'changed', 'turned_on', 'paused', 'resumed', 'turned_off'], 'a save that changes nothing is not recorded'
    assert {row['actor']['user_id'] for row in rows} == {'olga'}


if __name__ == '__main__':
    sys.exit(pytest.main([__file__, '-q']))
