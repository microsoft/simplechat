#!/usr/bin/env python3
# test_workflow_selection_since_last_run.py
"""
Functional test for the since-last-run window of a workflow task's document selection.
Version: 1.0.470
Implemented in: 1.0.470

This test ensures that a task can read only the documents added since its last good run: the first
run is bounded, the mark moves only when a run ends well, a failed run reads the same documents
again, a document added or still processing during a run is read by a later one, a backlog is read
oldest first in batches that never lose a document, and a run with nothing new ends quietly.

The catalog reader, the workflow store and the workflow runner are the production ones, over
in-memory storage.
"""

import copy
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'application' / 'single_app'))
sys.path.insert(0, str(ROOT / 'functional_tests'))

import functions_workflow_document_selection as selection
import functions_workflow_runtime as runtime
import functions_workflow_runtime_worker as runtime_worker
import test_workflow_loop_inputs as loop_tests
from functions_workflow_definition_store import save_workflow_definition_record, update_workflow_runtime_record
from functions_workflow_definitions import WorkflowDefinitionError, workflow_definition_revision
from functions_workflow_flow import compile_workflow_flow
from functions_workflow_loop_inputs import iter_workflow_loop_documents
from test_support import workflow_assist as wa
from test_support.orchestration_revisions import AtomicMemoryContainer
from test_workflow_document_picker_recent_targets import document_actions_over_stubs
from test_workflow_document_selection import action as rolling_action
from test_workflow_document_selection import catalog, extracted_runner, predicate  # noqa: F401 - catalog is a fixture
from test_workflow_runtime_integration import integration  # noqa: F401 - a fixture

NOW = 1_790_000_000
HOUR = 3600


def stamp(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def since(filters=None, *, first_run_minutes=1440, on_empty='report', scopes=None, time_basis=None, kind='analyze'):
    config = rolling_action(filters, kind=kind, scopes=scopes)
    config.pop('recent_window_minutes')
    config['document_selection'].update(
        window={'kind': 'since_last_run', 'first_run_minutes': first_run_minutes}, on_empty=on_empty,
        **({'time_basis': time_basis} if time_basis else {}),
    )
    return config


class Runs:
    """One task run again and again: a good run saves its mark, a failed one doesn't."""

    def __init__(self, catalog, monkeypatch, config=None, limit=10):
        self.catalog, self.config, self.limit = catalog, config or since(), limit
        self.now = NOW
        monkeypatch.setattr(selection.time, 'time', lambda: self.now)

    def add(self, identity, at, **fields):
        fields.setdefault('percentage_complete', 100)
        return self.catalog.add_document(identity, upload_date=stamp(at), _ts=at, **fields)

    def finish(self, identity, **fields):
        self.catalog.personal.items[identity].update({'percentage_complete': 100, 'status': 'Processing complete', **fields})

    def run(self, *, at=None, ok=True):
        self.now = at if at is not None else self.now
        self.last = selection.resolve_document_selection(
            self.catalog.workflow, self.config, self.catalog.settings, actor_user_id='owner', limit=self.limit,
            iter_documents=iter_workflow_loop_documents,
        )
        if ok:
            marks = selection.collect_selection_marks({'selection_summary': self.last})
            self.catalog.workflow['selection_watermarks'] = selection.merge_selection_marks(
                self.catalog.workflow.get('selection_watermarks'), marks,
            )
        return [entry['document']['document_id'] for entry in self.last['entries']]


@pytest.fixture
def runs(catalog, monkeypatch):  # noqa: F811 - pytest fixture
    # The catalog harness answers the time filter the way Cosmos does: text order, oldest first.
    original = loop_tests.IndexContainer.query_items

    def query_items(self, *, query, parameters, **arguments):
        after = {entry['name']: entry['value'] for entry in parameters}.get('@uploaded_after')
        if after is None:
            assert 'upload_date' not in query
            return original(self, query=query, parameters=parameters, **arguments)
        assert 'c.upload_date >= @uploaded_after' in query and 'ORDER BY c.upload_date ASC' in query
        response = original(self, query=query, parameters=parameters, **arguments)
        response.rows = sorted(
            (row for row in response.rows if isinstance(row.get('upload_date'), str) and row['upload_date'] >= after),
            key=lambda row: row['upload_date'],
        )
        return response

    monkeypatch.setattr(loop_tests.IndexContainer, 'query_items', query_items)
    return lambda config=None, limit=10: Runs(catalog, monkeypatch, config, limit)


# -- the setting ----------------------------------------------------------------


def test_the_window_is_a_closed_object_and_an_unknown_kind_is_refused_by_name():
    normalized = selection.normalize_document_selection(since()['document_selection'])
    assert normalized['window'] == {'kind': 'since_last_run', 'first_run_minutes': 1440}
    assert normalized['time_basis'] == 'added'
    for window, code in [
        ({'kind': 'until_told'}, 'document_selection_window_unsupported'),
        ({'kind': 'none', 'minutes': 5}, 'document_selection_window_invalid'),
        ({'kind': 'between', 'from': 1, 'to': 2}, 'document_selection_window_invalid'),
        ({'kind': 'since_last_run', 'minutes': 5}, 'document_selection_window_invalid'),
        ({'kind': 'since_last_run', 'first_run_minutes': 0}, 'document_selection_window_invalid'),
        ({'kind': 'since_last_run', 'first_run_minutes': True}, 'document_selection_window_invalid'),
        ({'kind': 'rolling'}, 'document_selection_window_invalid'),
        (None, 'document_selection_window_invalid'), ('rolling', 'document_selection_window_invalid'),
        ({'kind': ['rolling']}, 'document_selection_window_invalid'),
    ]:
        config = since()['document_selection']
        config['window'] = window
        with pytest.raises(selection.DocumentSelectionError) as caught:
            selection.normalize_document_selection(config)
        assert caught.value.code == code, window


def test_only_a_since_last_run_window_can_skip_the_run():
    selection.normalize_document_selection(since(on_empty='skip_run')['document_selection'])
    config = rolling_action()['document_selection']
    config['on_empty'] = 'skip_run'
    with pytest.raises(selection.DocumentSelectionError):
        selection.normalize_document_selection(config)


def test_saving_keeps_the_window_and_stores_a_rolling_one_in_its_existing_form():
    with document_actions_over_stubs() as actions:
        kept = actions.normalize_document_action_config(since(first_run_minutes=600))
        again = actions.normalize_document_action_config(kept)
        rolling = rolling_action()
        rolling.pop('recent_window_minutes')
        rolling['document_selection']['window'] = {'kind': 'rolling', 'minutes': 90}
        saved = actions.normalize_document_action_config(rolling)
        with pytest.raises(selection.DocumentSelectionError):
            missing = rolling_action()
            missing.pop('recent_window_minutes')
            actions.normalize_document_action_config(missing)
    assert kept['document_selection']['window'] == {'kind': 'since_last_run', 'first_run_minutes': 600}
    assert again['document_selection'] == kept['document_selection']
    assert saved['recent_window_minutes'] == 90 and 'window' not in saved['document_selection']


def test_asking_for_a_window_in_minutes_makes_the_selection_rolling_again():
    draft = wa.new_draft()
    draft['tasks'][0]['document_action'] = {**since(on_empty='skip_run'), 'recent_window_minutes': 1440}
    result = wa.run(wa.request_body(draft=draft), wa.services(wa.ScriptedModel(wa.reply('changed', 'Updated.', [
        {'op': 'update_task_document_window', 'task': 'task_1', 'recent_window_minutes': 120},
    ]))))
    changed = result['candidate']['tasks'][0]['document_action']
    assert changed['recent_window_minutes'] == 120
    assert 'window' not in changed['document_selection'] and changed['document_selection']['on_empty'] == 'report'


# -- which documents a run reads ------------------------------------------------


def test_the_first_run_is_bounded_and_the_next_reads_only_what_was_added_since(runs):
    task = runs()
    task.add('old', NOW - 25 * HOUR)
    task.add('first', NOW - 2 * HOUR)
    task.add('second', NOW - HOUR)
    assert task.run() == ['second', 'first']
    assert task.last['mark']['key'] == 'workflow'
    task.add('third', NOW + HOUR)
    assert task.run(at=NOW + 2 * HOUR) == ['third']
    assert task.run(at=NOW + 3 * HOUR) == []


def test_a_first_run_with_nothing_still_starts_the_next_window(runs):
    task = runs(since(first_run_minutes=60))
    assert task.run() == []
    task.add('while-idle', NOW + 60)
    # Far beyond the first-run window, so only a saved mark can find it.
    assert task.run(at=NOW + 30 * 24 * HOUR) == ['while-idle']


def test_a_failed_run_reads_the_same_documents_again(runs):
    task = runs()
    task.add('one', NOW - HOUR)
    assert task.run(ok=False) == ['one']
    task.add('two', NOW + 60)
    assert task.run(at=NOW + HOUR) == ['two', 'one']


def test_a_document_added_while_a_run_reads_goes_to_the_next_run(runs):
    task = runs()
    task.add('before', NOW - HOUR)
    # Stamped in the last seconds: another upload with the same time may not be written yet.
    task.add('just-now', NOW - 1)
    task.add('after', NOW + 1)
    assert task.run() == ['before']
    assert task.run(at=NOW + HOUR) == ['after', 'just-now']


def test_a_document_still_processing_holds_the_window_and_is_never_missed(runs):
    task = runs()
    task.add('ready', NOW - 3 * HOUR)
    task.add('slow', NOW - 2 * HOUR, percentage_complete=40, status='Extracting')
    task.add('later', NOW - HOUR)
    assert task.run() == ['ready']
    assert task.last['window']['passed_over'] == 0
    task.finish('slow')
    assert task.run(at=NOW + 60) == ['later', 'slow']


def test_a_filter_does_not_rule_out_a_document_whose_tags_are_still_to_come(runs):
    task = runs(since(predicate('tags', 'has_any', ['review'])))
    task.add('slow', NOW - 2 * HOUR, percentage_complete=40, status='Extracting', tags=[])
    assert task.run() == []
    task.finish('slow', tags=['review'])
    assert task.run(at=NOW + HOUR) == ['slow']


def test_a_document_that_failed_or_is_stuck_for_a_day_is_passed_over_and_counted(runs):
    task = runs(since(first_run_minutes=3 * 1440))
    task.add('stuck', NOW - 25 * HOUR, percentage_complete=40, status='Extracting')
    task.add('failed', NOW - 2 * HOUR, percentage_complete=0, status='Error: Processing failed')
    task.add('ready', NOW - HOUR)
    assert task.run() == ['ready']
    assert task.last['window']['passed_over'] == 2
    task.run(at=NOW + HOUR)
    assert task.last['window']['passed_over'] == 0


def test_a_backlog_is_read_oldest_first_and_every_document_once(runs):
    task = runs(limit=3)
    # Seven documents share one second, so batches must be cut between them.
    for index in range(7):
        task.add(f'same-{index}', NOW - 2 * HOUR)
    task.add('newest', NOW - HOUR)
    seen = []
    # Reading stops once a batch is certain, so the first two counts leave out the newest document.
    for remaining, exact in ((4, False), (1, False), (0, True)):
        batch = task.run()
        window = task.last['window']
        assert (window['remaining'], window['remaining_exact'], window['more']) == (remaining, exact, not exact)
        seen.extend(reversed(batch))
    assert seen == [f'same-{index}' for index in range(7)] + ['newest']
    assert task.run() == []


def test_a_failed_batch_is_read_again_before_the_next_one(runs):
    task = runs(limit=2)
    for index in range(4):
        task.add(f'doc-{index}', NOW - 4 * HOUR + index)
    assert task.run(ok=False) == ['doc-1', 'doc-0']
    assert task.run() == ['doc-1', 'doc-0']
    assert task.run() == ['doc-3', 'doc-2']


def test_a_large_import_is_read_in_parts_and_never_blocks_the_window(runs, monkeypatch):
    monkeypatch.setattr(selection, 'MAX_SELECTION_CANDIDATES', 5)
    task = runs(since(predicate(value='wanted')))
    for index in range(20):
        task.add(f'doc-{index:02d}', NOW - 3 * HOUR + index, file_name=f'other-{index}.txt')
    task.add('wanted', NOW - HOUR, file_name='wanted.txt')
    found, looks = [], 0
    while not found and looks < 10:
        found, looks = task.run(), looks + 1
        assert found or task.last['window']['more'] is True
    assert found == ['wanted'] and 1 < looks < 10


def test_a_full_batch_stops_reading_the_catalog_early(runs):
    task = runs(limit=2)
    for index in range(300):
        task.add(f'doc-{index:03d}', NOW - 5 * HOUR + index)
    before = len(task.catalog.personal.reads)
    assert task.run() == ['doc-001', 'doc-000']
    assert len(task.catalog.personal.reads) - before < 30
    assert task.last['window']['more'] is True


def test_the_oldest_documents_are_chosen_across_workspaces(runs):
    scopes = [{'scope_type': 'personal'}, {'scope_type': 'group', 'scope_id': 'group-1'}]
    task = runs(since(scopes=scopes), limit=2)
    for index in range(6):
        task.add(f'mine-{index}', NOW - 2 * HOUR + index * 10)
        task.add(f'group-{index}', NOW - 2 * HOUR + index * 10 + 5, scope='group')
    seen = []
    for _run in range(6):
        seen.extend(reversed(task.run()))
    assert seen == [name for index in range(6) for name in (f'mine-{index}', f'group-{index}')]


def test_a_changed_selection_starts_again_from_the_first_run_window(runs):
    task = runs()
    task.add('one', NOW - HOUR, tags=['x'])
    assert task.run() == ['one'] and task.run() == []
    task.config = since(predicate('tags', 'has_any', ['x']))
    assert task.run() == ['one']
    # How long the first run reads, and what an empty run does, are not what the mark was made for.
    task.config = since(predicate('tags', 'has_any', ['x']), first_run_minutes=5000, on_empty='error')
    assert task.run() == []


def test_updated_documents_are_read_again_when_asked_for(runs):
    task = runs(since(time_basis='added_or_updated'))
    document = task.add('one', NOW - HOUR)
    assert task.run() == ['one'] and task.run(at=NOW + 60) == []
    document['_ts'] = NOW + 120
    assert task.run(at=NOW + HOUR) == ['one']


def test_access_and_catalog_problems_fail_the_run_and_never_look_like_nothing_new(runs):
    task = runs(since(scopes=[{'scope_type': 'group', 'scope_id': 'group-1'}]))
    task.add('one', NOW - HOUR, scope='group')
    task.catalog.index.incomplete = True
    with pytest.raises(loop_tests.WorkflowLoopInputError):
        task.run()
    task.catalog.index.incomplete = False
    task.catalog.memberships.remove(('owner', 'group-1'))
    with pytest.raises(loop_tests.WorkflowLoopInputError):
        task.run()


def test_a_rolling_window_reads_the_catalog_as_before(runs):
    task = runs(rolling_action())
    task.add('one', NOW - HOUR)
    assert task.run() == ['one']
    assert 'mark' not in task.last and 'window' not in task.last
    assert 'uploaded_after' not in task.catalog.index.requests[-1]['query']


# -- when the mark moves --------------------------------------------------------

MARK = {'key': 'task-1', 'timestamp': 5, 'document_id': '', 'time_basis': 'added', 'selection_digest': 'd', 'captured_at': 6}
STORED = {name: value for name, value in MARK.items() if name != 'key'}


@pytest.mark.parametrize('run,moves', [
    ({'status': 'completed', 'success': True}, True),
    ({'status': 'skipped', 'success': True}, True),
    ({'status': 'completed_partial', 'success': True}, True),
    ({'status': 'completed', 'success': True, 'file_counts': {'delivered': 1, 'not_delivered': 0}}, True),
    ({'status': 'completed_partial', 'success': True, 'file_counts': {'not_delivered': 1}}, False),
    ({'status': 'completed', 'success': True, 'file_counts': {'not_delivered': 1}}, False),
    ({'status': 'failed', 'success': False}, False),
    ({'status': 'incomplete', 'success': False}, False),
    ({'status': 'invalid', 'success': False}, False),
    ({'status': 'cancelled', 'success': False}, False),
    ({}, False),
])
def test_marks_move_only_when_a_run_ends_well(run, moves):
    saved = selection.selection_marks_to_save(run, {'task-1': STORED})
    assert saved == ({'selection_watermarks': {'task-1': STORED}} if moves else {})


def test_marks_come_from_the_tasks_that_succeeded():
    def task(status, key):
        return {'status': status, 'workflow_result': {'document_selection': {'mark': {**MARK, 'key': key}}}}

    marks = selection.collect_selection_marks({'task_results': [
        task('succeeded', 'a'), task('failed', 'b'), {'status': 'succeeded', 'workflow_result': {}},
    ]})
    assert marks == {'a': STORED}
    assert selection.collect_selection_marks({'selection_summary': {'mark': MARK}}) == {'task-1': STORED}
    assert selection.collect_selection_marks(None) == {}


def test_the_stored_mark_is_merged_and_an_editor_neither_sets_nor_clears_it():
    container = AtomicMemoryContainer('user_id')
    container.create_item({'id': 'w', 'user_id': 'owner', 'name': 'Review', 'task_prompt': 'Read.',
                           'selection_watermarks': {'other': {'timestamp': 1}}})
    before = container.read_item(item='w', partition_key='owner')
    update_workflow_runtime_record(container, 'owner', 'w', {'selection_watermarks': {'task-1': STORED}}, 'later')
    stored = dict(container.read_item(item='w', partition_key='owner'))
    assert stored['selection_watermarks'] == {'other': {'timestamp': 1}, 'task-1': STORED}
    assert workflow_definition_revision(stored) == workflow_definition_revision(before)
    draft = {**{key: value for key, value in stored.items() if not key.startswith('_')}, 'name': 'Daily review',
             'selection_watermarks': {'task-1': {'timestamp': 99}}}
    saved = save_workflow_definition_record(container, 'owner', draft, stored)
    assert saved['name'] == 'Daily review' and saved['selection_watermarks'] == stored['selection_watermarks']


# -- whole runs -----------------------------------------------------------------


@pytest.fixture
def durable(integration, monkeypatch):  # noqa: F811 - pytest fixture
    """The real queue, worker and runner, with the selection reader answering from a list."""
    workflow, runner, services, make_store, _clock, requests = integration
    current = services['load_workflow']()
    current['tasks'][0]['document_action'] = since(on_empty='skip_run')
    current['selection_watermarks'] = {'another-task': {'timestamp': 1}}
    services['definitions'].upsert_item({key: value for key, value in current.items() if not key.startswith('_')})
    task_id = current['tasks'][0]['id']
    answers = []

    def resolve(given, _action, _settings, *, mark_key=None, run_id=None, **_arguments):
        key = mark_key or selection.selection_mark_key((given.get('active_task') or {}).get('id'))
        answers.append((key, copy.deepcopy((given.get('selection_watermarks') or {}).get(key))))
        return {'entries': [], 'count': 0, 'count_exact': True, 'cutoff_ts': 1, 'limit': 5,
                'window': {'kind': 'since_last_run', 'from_ts': 1, 'to_ts': 5, 'remaining': 0, 'more': False, 'passed_over': 0},
                'mark': {**MARK, 'key': key}}

    monkeypatch.setattr(selection, 'resolve_document_selection', resolve)
    runner.setdefault('_get_recent_workflow_document_limit', lambda *_arguments: 5)

    def go():
        run_id = runtime.queue_durable_workflow_run(services['load_workflow'](), actor_user_id='owner')['run']['id']
        runtime_worker.continue_durable_workflow_run(services['load_workflow'](), run_id)
        return services['runs'].read_item(item=run_id, partition_key='owner')

    return {'run': go, 'services': services, 'requests': requests, 'answers': answers, 'task_id': task_id,
            'runner': runner, 'store': make_store}


def test_a_run_with_nothing_new_is_skipped_and_still_moves_the_mark(durable):
    durable['runner']['_ensure_workflow_conversation'] = lambda *_arguments, **_options: pytest.fail(
        'A quiet run must not write to a conversation.')
    durable['runner']['_create_workflow_priority_alert'] = lambda *_arguments, **_options: pytest.fail(
        'A quiet run must not alert anyone.')
    record = durable['run']()
    assert record['status'] == 'skipped' and record['success'] is True
    assert record['response_preview'] == 'No new documents since the last run.'
    assert durable['requests'] == []
    workflow = durable['services']['load_workflow']()
    assert workflow['selection_watermarks'] == {'another-task': {'timestamp': 1}, durable['task_id']: STORED}
    assert workflow['active_run_id'] == ''
    # The next run starts from the mark the first one saved, frozen into its queued copy.
    durable['run']()
    assert durable['answers'] == [(durable['task_id'], None), (durable['task_id'], STORED)]


def quiet_look(monkeypatch, counts):
    """The look before a run, over the counts each task's selection would return."""
    asked = []

    def resolve(_workflow, _action, _settings, *, mark_key, **_arguments):
        asked.append(mark_key)
        return {'count': counts[mark_key], 'mark': {**MARK, 'key': mark_key}}

    def validate(workflow, task, include_document_action=False):
        saved = task.get('document_action') or (workflow['document_action'] if include_document_action else None)
        if not saved.get('document_selection'):
            raise ValueError('At least one document id is required for analysis.')
        return saved

    monkeypatch.setattr(selection, 'resolve_document_selection', resolve)
    look = extracted_runner(
        '_new_document_selection_empty', _resolve_workflow_task_document_action=validate,
        _get_document_action_config=lambda workflow: workflow['document_action'],
        DOCUMENT_ACTION_TARGET_MODE_RECENT='recent', _get_recent_workflow_document_limit=lambda *_arguments: 5,
        workflow_unit=lambda _name, operation, **_options: operation(),
        collect_selection_marks=selection.collect_selection_marks,
    )['_new_document_selection_empty']
    return look, asked


def test_the_look_before_a_run_leaves_every_other_task_alone(monkeypatch):
    look, asked = quiet_look(monkeypatch, {'new': 0})
    # A loop gives this task its document while the run is going, so it can't be validated before.
    looped_task = {'id': 'each', 'document_action': {'type': 'analyze', 'document_ids': []}}
    assert look({'definition_version': 3, 'tasks': [looped_task]}, {}, 'run-1') is None
    reporting = {'id': 'rolling', 'document_action': since()}
    assert look({'definition_version': 3, 'tasks': [looped_task, reporting]}, {}, 'run-1') is None
    assert asked == []
    skipping = {'id': 'new', 'document_action': since(on_empty='skip_run')}
    assert look({'definition_version': 3, 'tasks': [looped_task, skipping]}, {}, 'run-1') == {'new': STORED}
    assert asked == ['new']


def test_the_run_goes_ahead_when_any_task_that_can_skip_has_something_new(monkeypatch):
    look, _asked = quiet_look(monkeypatch, {'one': 0, 'two': 1, 'workflow': 0})
    tasks = [{'id': name, 'document_action': since(on_empty='skip_run')} for name in ('one', 'two')]
    assert look({'definition_version': 3, 'tasks': tasks}, {}, 'run-1') is None
    assert look({'definition_version': 3, 'tasks': tasks[:1]}, {}, 'run-1') == {'one': STORED}
    # A workflow with no task list keeps its document action, and its mark, on the workflow itself.
    assert look({'document_action': since(on_empty='skip_run')}, {}, 'run-1') == {'workflow': STORED}


def test_a_failed_run_leaves_the_mark_where_it_was(durable, monkeypatch):
    def broken(*_arguments, **_options):
        raise selection.DocumentSelectionError('document_selection_incomplete', 'Selection took too long.')

    monkeypatch.setattr(selection, 'resolve_document_selection', broken)
    record = durable['run']()
    assert record['status'] != 'skipped' and record['success'] is False
    assert durable['services']['load_workflow']()['selection_watermarks'] == {'another-task': {'timestamp': 1}}


@pytest.mark.parametrize('window,detail', [
    ({'remaining': 0, 'more': False, 'passed_over': 0}, None),
    ({'remaining': 4, 'remaining_exact': True, 'more': True}, 'New documents left for the next run: 4.'),
    ({'remaining': 4, 'remaining_exact': False, 'more': True}, 'New documents left for the next run: at least 4.'),
    ({'remaining': 0, 'more': True, 'passed_over': 1},
     "There may be more new documents for the next run. "
     "Documents passed over because their processing didn't finish: 1."),
])
def test_the_run_says_what_it_left_for_the_next_one(window, detail):
    written = []
    note = extracted_runner(
        '_note_selection_backlog',
        _add_workflow_activity_thought=lambda *_arguments, **fields: written.append(fields),
    )['_note_selection_backlog']
    note(None, {'active_task': {'id': 'task-1'}}, 'run-1', {'count': 3, 'window': window})
    assert [entry['detail'] for entry in written] == ([detail] if detail else [])
    assert all(entry['content'] == 'New documents selected: 3' for entry in written)


# -- loops ----------------------------------------------------------------------


def looped(action):
    task = {'id': 'review', 'name': 'Review', 'type': 'instructions', 'instructions': 'Review it.',
            'runner': {'type': 'inherit'}, 'inputs': [], 'document_action': action}
    return {
        'definition_version': 3, 'durable_execution': True, 'tasks': [task],
        'flow': {'id': 'root', 'nodes': [{
            'id': 'each', 'kind': 'for_each', 'inputs': [],
            'iterable': {'kind': 'documents', 'documents': [{'scope_type': 'personal', 'document_id': 'one'}]},
            'item_key': 'source_identity', 'max_items': 5,
            'body': {'id': 'body', 'nodes': [{'id': 'step', 'kind': 'task', 'task_id': 'review'}], 'outputs': []},
        }], 'outputs': []},
    }


def test_a_task_inside_a_loop_cannot_use_the_window():
    with pytest.raises(WorkflowDefinitionError, match='inside a loop'):
        compile_workflow_flow(looped(since()))
    try:
        compile_workflow_flow(looped(rolling_action()))
    except WorkflowDefinitionError as error:
        assert 'inside a loop' not in str(error)


if __name__ == '__main__':
    sys.exit(pytest.main([__file__, '-q']))
