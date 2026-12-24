#!/usr/bin/env python3
# test_workflow_selection_dates_and_tag_exclusions.py
"""
Functional tests for the "any time" and "between dates" windows, and for tag exclusions.
Version: 1.0.473
Implemented in: 1.0.473

This test ensures that a task can choose documents whenever they were added, or between two dates
in a named time zone, that documents can be left out by tag or chosen because they have none, and
that a preview reads a saved task's own last run.
"""

import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'application' / 'single_app'))
sys.path.insert(0, str(ROOT / 'functional_tests'))
sys.path.insert(0, str(ROOT / 'functional_tests' / 'route_tests'))

import functions_workflow_document_selection as selection
from functions_workflow_loop_inputs import iter_workflow_loop_documents
from test_workflow_document_picker_recent_targets import document_actions_over_stubs
from test_workflow_document_selection import action, catalog, predicate  # noqa: F401  (catalog is a fixture)
from test_workflow_document_selection_policy import preview_api, preview_payload  # noqa: F401

BETWEEN = {'kind': 'between', 'from': '2026-03-07', 'to': '2026-03-08', 'timezone': 'America/New_York'}
UNTAGGED = {'field': 'tags', 'operator': 'is_empty'}


def windowed(window, filters=None, **fields):
    config = action(filters)
    config['document_selection'].update({'window': window, **fields})
    return config


def matcher(window, filters=None, now=None, **fields):
    config = windowed(window, filters, **fields)
    return selection.DocumentSelectionMatcher(config['document_selection'], None, now=now)


def seconds(text):
    return int(datetime.fromisoformat(text).timestamp())


def test_any_time_includes_old_documents_and_ones_without_a_date():
    match = matcher({'kind': 'none'}, time_basis='added')
    assert match.matches({'file_name': 'old.pdf', 'upload_date': '1999-01-01T00:00:00Z'})
    assert match.matches({'file_name': 'undated.pdf'})
    # The filters still decide.
    assert not matcher({'kind': 'none'}, predicate()).matches({'file_name': 'other.pdf', '_ts': 5})


def test_dates_cover_both_whole_days_in_their_time_zone_across_a_clock_change():
    # The clocks go forward on 2026-03-08 in New York, so that day lasts 23 hours.
    match = matcher(BETWEEN, now=seconds('2026-06-01T00:00:00+00:00'))
    for moment, expected in [
        ('2026-03-07T04:59:59+00:00', False), ('2026-03-07T05:00:00+00:00', True),
        ('2026-03-09T03:59:59+00:00', True), ('2026-03-09T04:00:00+00:00', False),
    ]:
        assert match.matches({'_ts': seconds(moment), 'file_name': 'a.pdf'}) is expected, moment
    one_day = matcher({**BETWEEN, 'to': '2026-03-07'}, now=seconds('2026-06-01T00:00:00+00:00'))
    assert one_day.matches({'_ts': seconds('2026-03-07T12:00:00+00:00'), 'file_name': 'a.pdf'})
    assert not one_day.matches({'_ts': seconds('2026-03-08T12:00:00+00:00'), 'file_name': 'a.pdf'})


@pytest.mark.parametrize('change', [
    {'from': '2026-03-09'}, {'from': '2026-02-30'}, {'from': '20260307'}, {'to': ''}, {'to': None},
    {'to': '9999-12-31'}, {'timezone': 'Nowhere/Land'}, {'timezone': ''}, {'timezone': '../etc'}, {'minutes': 5},
])
def test_dates_that_make_no_sense_are_refused(change):
    with pytest.raises(selection.DocumentSelectionError) as caught:
        selection.normalize_selection_window({**BETWEEN, **change})
    assert caught.value.code == 'document_selection_window_invalid'


@pytest.mark.parametrize('window', [{'kind': 'none'}, BETWEEN])
def test_saving_keeps_the_window_and_only_since_last_run_can_skip(window):
    with document_actions_over_stubs() as actions:
        saved = actions.normalize_document_action_config(windowed(window))
        assert saved['document_selection']['window'] == window
        assert saved['recent_window_minutes'] == 7200
        again = actions.normalize_document_action_config(saved)
        assert again['document_selection'] == saved['document_selection']
    with pytest.raises(selection.DocumentSelectionError):
        matcher(window, on_empty='skip_run')


@pytest.mark.parametrize('condition,tags,expected', [
    (predicate('tags', 'has_none', ['Done', 'Old']), ['new'], True),
    (predicate('tags', 'has_none', ['Done', 'Old']), ['new', 'done'], False),
    (predicate('tags', 'has_none', ['Done'], match_case=True), ['done'], True),
    (predicate('tags', 'has_none', ['Done']), [], True),
    (predicate('tags', 'has_none', ['Done']), None, True),
    (predicate('tags', 'has_none', ['Done']), 'Done', False),
    (UNTAGGED, [], True), (UNTAGGED, None, True), (UNTAGGED, ['new'], False), (UNTAGGED, 'new', False),
])
def test_tags_can_be_excluded_and_untagged_documents_chosen(condition, tags, expected):
    document = {'file_name': 'a.pdf', '_ts': 1000, **({} if tags is None else {'tags': tags})}
    assert matcher({'kind': 'none'}, condition).matches(document) is expected


@pytest.mark.parametrize('condition', [
    {**UNTAGGED, 'value': []}, {**UNTAGGED, 'value': None}, {**UNTAGGED, 'match_case': False},
    {'field': 'author', 'operator': 'is_empty'}, predicate('file_type', 'has_none', ['pdf']),
    predicate('tags', 'has_none', []),
])
def test_malformed_tag_exclusions_are_refused(condition):
    with pytest.raises(selection.DocumentSelectionError):
        matcher({'kind': 'none'}, condition)


def test_a_run_reads_matching_documents_newest_first_with_undated_ones_last(catalog):  # noqa: F811
    now = int(time.time())
    catalog.add_document('old', file_name='Old.pdf', _ts=1000, upload_date='2001-01-01T00:00:00Z', tags=[])
    catalog.add_document('new', file_name='New.pdf', _ts=now, upload_date='2026-01-01T00:00:00Z', tags=[])
    catalog.add_document('undated', file_name='Undated.pdf', _ts=now, upload_date=None, tags=[])
    catalog.add_document('tagged', file_name='Tagged.pdf', _ts=now, upload_date='2026-01-02T00:00:00Z', tags=['done'])
    details = {}
    result = selection.resolve_document_selection(
        {'user_id': 'owner'}, windowed({'kind': 'none'}, UNTAGGED, time_basis='added'), catalog.settings,
        actor_user_id='owner', limit=10, iter_documents=iter_workflow_loop_documents, details=details,
    )
    assert [entry['document']['document_id'] for entry in result['entries']] == ['new', 'old', 'undated']
    assert result['cutoff_ts'] == 0
    assert details['undated'] == {'time': None, 'tags': []}
    # A run stores the result, so the preview's details never travel in it.
    assert 'details' not in result and 'tags' not in result['entries'][0]['document']


def test_preview_returns_each_documents_time_and_tags(preview_api):  # noqa: F811
    client, store, _access = preview_api
    now = int(time.time())
    store.add_document('one', file_name='Tim.pdf', _ts=now, tags=['forensics'])
    response = client.post('/user', json=preview_payload(windowed({'kind': 'none'})))
    assert response.status_code == 200, response.json
    item = response.json['items'][0]
    assert item['time'] == now and item['tags'] == ['forensics'] and item['file_name'] == 'Tim.pdf'


def test_preview_reads_only_what_is_new_for_the_saved_task(preview_api, monkeypatch):  # noqa: F811
    client, store, _access = preview_api
    now = int(time.time())

    def stamp(value):
        return datetime.fromtimestamp(value, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')

    store.add_document('read', file_name='Read.pdf', _ts=now - 900, upload_date=stamp(now - 900))
    store.add_document('new', file_name='New.pdf', _ts=now - 300, upload_date=stamp(now - 300))
    config = windowed({'kind': 'since_last_run', 'first_run_minutes': 1440}, time_basis='added')
    digest = selection.selection_digest(selection.normalize_document_selection(config['document_selection']), config)
    saved = {'selection_watermarks': {'task-1': {
        'timestamp': now - 600, 'document_id': '', 'time_basis': 'added', 'selection_digest': digest,
    }}}
    asked = []

    def load(user_id, workflow_id):
        asked.append((user_id, workflow_id))
        return saved if workflow_id == 'workflow-1' else None

    monkeypatch.setitem(client.application.config['PREVIEW_NAMESPACE'], 'get_personal_workflow', load)

    def names(**fields):
        response = client.post('/user', json={**preview_payload(config), **fields})
        assert response.status_code == 200, response.json
        return [item['file_name'] for item in response.json['items']], response.json['window']['first_run']

    assert names(workflow_id='workflow-1', task_id='task-1') == (['New.pdf'], False)
    assert asked == [('owner', 'workflow-1')]
    # A task or workflow with no last run shows what its first run would read.
    assert names(workflow_id='workflow-1', task_id='task-2') == (['New.pdf', 'Read.pdf'], True)
    assert names(workflow_id='gone', task_id='task-1') == (['New.pdf', 'Read.pdf'], True)
    assert names() == (['New.pdf', 'Read.pdf'], True)
    refused = client.post('/user', json={**preview_payload(config), 'workflow_id': {'id': 1}})
    assert refused.status_code == 400


if __name__ == '__main__':
    sys.exit(pytest.main([__file__, '-q']))
