# test_v2_workflow_document_tagging.py
"""
UI tests for a workflow task that tags documents: setting it up, trying it, and reading what a run did.
Version: 1.0.498
Implemented in: 1.0.498

These tests drive the real V2 bundle against the closed workflow API fixture. No model or document is contacted,
and the saved payloads are inspected. Build the V2 application first (npm run build in application/v2_ui).
"""

import os
import sys
from pathlib import Path

import pytest
from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'ui_tests'))
sys.path.insert(0, str(ROOT / 'ui_tests' / 'fixtures'))

from ui_tests.fixtures.workflow_editor import GROUP_ID, WORKFLOW_ID, connect_options, workflow_ui  # noqa: E402
from ui_tests.fixtures.workflow_workbench import (  # noqa: E402
    create_workflow, edit_workflow, open_workflow_runs, select_workflow, workflow_detail,
)
from ui_tests.test_v2_workflow_document_selection import answer, fits  # noqa: E402
from ui_tests.test_v2_workflow_run_view import RUNS, row, steps as run_steps  # noqa: E402

__all__ = ['connect_options', 'workflow_ui']
pytestmark = pytest.mark.ui

RULES = 'Add forensics when a document reports on physical evidence.'
TAGS = [{'name': 'forensics', 'color': '#0f766e'}, {'name': 'witness-statement', 'color': '#b45309'}, {'name': 'financial-records'}]
NAME = 'Daily tagging'
PICTURES = os.environ.get('TAGGING_PICTURES')


def picture(page, name):
    if PICTURES:
        page.screenshot(path=str(Path(PICTURES) / f'{name}.png'))
        page.evaluate("document.documentElement.classList.toggle('dark')")
        page.screenshot(path=str(Path(PICTURES) / f'{name}-dark.png'))
        page.evaluate("document.documentElement.classList.toggle('dark')")


def allow_tagging(ui, count=2, **fields):
    ui.editor_option_overrides = {
        'document_workspaces': [{'scope_type': 'personal', 'name': 'My workspace'}],
        'document_actions': {'tag': {'enabled': True, 'workflow_max_documents': 200, **fields}},
    }
    ui.page.route('**/api/documents/tags', lambda route: route.fulfill(json={'tags': TAGS}))
    ui.previews = []

    def preview(route):
        ui.previews.append(route.request.post_data_json)
        route.fulfill(json=answer([{'file_name': f'Report {index}.pdf'} for index in range(count)], limit=200))

    ui.page.route('**/workflows/document-selection/preview', preview)


def start_task(ui, *, width=1440):
    page = ui.page
    ui.open('/workspace/workflows', width=width, height=1000)
    create_workflow(page)
    page.get_by_label('Workflow name', exact=True).fill(NAME)
    page.get_by_label('Model', exact=True).select_option(label='Workspace GPT · aoai')
    page.get_by_label('Task name', exact=True).fill('Tag new documents')
    page.get_by_label('Instructions', exact=True).fill(RULES)
    page.get_by_label('Document action', exact=True).select_option('tag')
    return page.locator('[data-workflow-tagging]')


def sentence(area):
    return area.get_by_label('Tagging summary', exact=True)


def dialog_of(page):
    return page.get_by_role('dialog', name='Choose tags', exact=True)


def add_tag(dialog, name):
    dialog.get_by_role('button', name='Add a tag to Tags this task can add', exact=True).click()
    dialog.get_by_role('button', name=name, exact=True).click()


def saved_task(ui):
    return ui.workflow_writes[-1].body['tasks'][0]


def save(page):
    page.get_by_role('button', name='Save workflow', exact=True).click()
    expect(page.get_by_role('region', name='Edit workflow', exact=True)).to_have_count(0)


@pytest.mark.parametrize('width', [375, 1440])
def test_a_tagging_task_is_set_up_tried_and_saved_exactly(workflow_ui, width):
    ui, page = workflow_ui, workflow_ui.page
    allow_tagging(ui)
    tried = []

    def attempt(route):
        body = route.request.post_data_json
        tried.append(body)
        first = body['document_id'] == 'doc-0'
        route.fulfill(json={
            'document_id': body['document_id'], 'file_name': 'Report.pdf', 'code': None, 'message': '',
            **({'state': 'updated', 'tags': ['forensics'], 'already_has': [], 'why': 'It lists items taken from the scene.'} if first
               else {'state': 'unchanged', 'tags': [], 'already_has': ['forensics'], 'why': 'It is about evidence.'})})

    page.route('**/workflows/document-tagging/try', attempt)
    card = start_task(ui, width=width)
    # The rules are written with the tags, so the task has no second place for instructions.
    expect(page.get_by_label('Instructions', exact=True)).to_have_count(0)
    expect(sentence(card)).to_have_text('Choose the tags this task can add to your documents.')
    expect(page.get_by_label('Document selection summary', exact=True)).to_have_text(
        'Documents in My workspace added since the last successful run.')
    card.get_by_role('button', name='Choose tags', exact=True).click()
    dialog = dialog_of(page)
    # What the task was told to do is where its rules start.
    expect(dialog.get_by_label('When to add each tag', exact=True)).to_have_value(RULES)
    expect(dialog.get_by_role('button', name='Use these tags', exact=True)).to_be_disabled()
    expect(dialog.get_by_role('button', name='Try it', exact=True)).to_be_disabled()
    # A tag the workspace doesn't have can't be typed in.
    dialog.get_by_role('button', name='Add a tag to Tags this task can add', exact=True).click()
    page.keyboard.type('brand-new')
    expect(dialog.get_by_role('button', name='brand-new', exact=False)).to_have_count(0)
    page.keyboard.press('Escape')
    expect(dialog).to_be_visible()
    add_tag(dialog, 'forensics')
    add_tag(dialog, 'witness-statement')
    dialog.get_by_label('Tags for each document, at most', exact=True).fill('1')
    expect(sentence(dialog)).to_have_text(
        'Adds forensics or witness-statement when a document fits your rules, with one tag for each document. '
        'Tags a document already has stay as they are.')
    dialog.get_by_role('button', name='Try it', exact=True).click()
    results = dialog.get_by_role('list', name='What the task would add', exact=True)
    expect(results.get_by_role('listitem')).to_have_count(2)
    expect(results).to_contain_text('It lists items taken from the scene.')
    expect(results).to_contain_text('No new tags')
    expect(results).to_contain_text('It already has forensics.')
    assert fits(dialog)
    picture(page, f'setup-{width}')
    setup = {'version': 1, 'rules': RULES, 'tags': ['forensics', 'witness-statement'], 'max_tags_per_document': 1, 'new_tags_per_run': 0, 'check_again': 0}
    assert sorted(body['document_id'] for body in tried) == ['doc-0', 'doc-1']
    assert tried[0]['tagging'] == setup
    assert tried[0]['model'] == {'model_endpoint_id': 'workspace-model-endpoint', 'model_id': 'workspace-model'}
    dialog.get_by_label('When to add each tag', exact=True).fill(f'{RULES} ')
    expect(dialog.get_by_text('You have changed the setup since you tried it.', exact=False)).to_be_visible()
    dialog.get_by_role('button', name='Use these tags', exact=True).click()
    expect(dialog).to_have_count(0)
    expect(sentence(card)).to_contain_text('Adds forensics or witness-statement')
    assert fits(card)
    save(page)
    task = saved_task(ui)
    assert task['instructions'] == RULES
    action = task['document_action']
    assert (action['type'], action['target_mode'], action['doc_scope'], action['tagging']) == ('tag', 'recent', 'personal', setup)
    assert action['document_selection']['scopes'] == [{'scope_type': 'personal'}]
    assert action['document_selection']['window'] == {'kind': 'since_last_run', 'first_run_minutes': 1440}
    assert action['document_selection']['time_basis'] == 'added'
    assert not {'tagging_run_as', 'tagging_blocked'} & ui.workflow_writes[-1].body.keys()


def test_the_first_run_can_start_with_every_document(workflow_ui):
    ui, page = workflow_ui, workflow_ui.page
    allow_tagging(ui)
    card = start_task(ui)
    card.get_by_role('button', name='Choose tags', exact=True).click()
    add_tag(dialog_of(page), 'forensics')
    dialog_of(page).get_by_role('button', name='Use these tags', exact=True).click()
    page.get_by_role('button', name='Change documents', exact=True).click()
    dialog = page.get_by_role('dialog', name='Choose documents', exact=True)
    # Tagging a document updates it, so only the date it was added counts.
    expect(dialog.get_by_label('Use the date each document was', exact=True)).to_have_count(0)
    first = dialog.get_by_label('On the first run, start with', exact=True)
    expect(first).to_have_value('1440')
    first.select_option('all')
    dialog.get_by_role('button', name='Use this selection', exact=True).click()
    expect(dialog).to_have_count(0)
    save(page)
    assert saved_task(ui)['document_action']['document_selection']['window'] == {'kind': 'since_last_run', 'first_run': 'all'}
    assert ui.previews[-1]['type'] == 'tag' and ui.previews[-1]['tagging']['tags'] == ['forensics']


def tagging_record(ui, record, scope, **fields):
    record.update(name=NAME, **fields)
    record['tasks'] = record['tasks'][:1]
    record['tasks'][0].update(name='Tag new documents', instructions=RULES, document_action={
        'type': 'tag', 'target_mode': 'recent', 'recent_window_minutes': 1440, 'doc_scope': scope['scope_type'], 'document_ids': [],
        'active_group_ids': [GROUP_ID] if scope['scope_type'] == 'group' else [], 'active_public_workspace_id': [],
        'document_selection': {'scopes': [scope], 'filters': {'operator': 'and', 'conditions': []}, 'on_empty': 'skip_run',
                               'time_basis': 'added', 'window': {'kind': 'since_last_run', 'first_run_minutes': 1440}},
        'tagging': {'version': 1, 'rules': RULES, 'tags': ['forensics'], 'max_tags_per_document': 3, 'check_again': 2}})
    return record


@pytest.mark.parametrize('button,check_again', [('Only new documents', 2), ('Read them again', 3)])
def test_changing_a_setup_that_has_run_asks_about_the_documents_already_read(workflow_ui, button, check_again):
    ui, page = workflow_ui, workflow_ui.page
    allow_tagging(ui)
    record = tagging_record(ui, ui.personal_workflows[WORKFLOW_ID], {'scope_type': 'personal'}, selection_watermarks={'task-a': {'timestamp': 1}})
    ui.open('/workspace/workflows')
    edit_workflow(page, record['name'])
    card = page.locator('[data-workflow-tagging]')
    card.get_by_role('button', name='Change tags', exact=True).click()
    dialog = dialog_of(page)
    add_tag(dialog, 'financial-records')
    dialog.get_by_role('button', name='Use these tags', exact=True).click()
    question = dialog.get_by_role('alertdialog', name='Check documents again', exact=True)
    expect(question).to_contain_text('Should it read them again with the new one?')
    expect(question.get_by_role('button', name='Only new documents', exact=True)).to_be_focused()
    question.get_by_role('button', name=button, exact=True).click()
    expect(dialog).to_have_count(0)
    save(page)
    assert saved_task(ui)['document_action']['tagging'] == {
        'version': 1, 'rules': RULES, 'tags': ['forensics', 'financial-records'], 'max_tags_per_document': 3, 'new_tags_per_run': 0,
        'check_again': check_again}


def test_the_keyboard_opens_leaves_and_keeps_an_unfinished_setup(workflow_ui):
    ui, page = workflow_ui, workflow_ui.page
    allow_tagging(ui, count=0)
    card = start_task(ui)
    opener = card.get_by_role('button', name='Choose tags', exact=True)
    opener.focus()
    page.keyboard.press('Enter')
    dialog = dialog_of(page)
    expect(dialog.get_by_text('No documents match right now, so there is nothing to try the rules on.', exact=False)).to_be_visible()
    page.keyboard.press('Escape')
    expect(dialog).to_have_count(0)
    expect(opener).to_be_focused()
    page.keyboard.press('Enter')
    dialog.get_by_role('button', name='Add a tag to Tags this task can add', exact=True).press('Enter')
    expect(dialog.get_by_label('Find a tag for Tags this task can add', exact=True)).to_be_focused()
    expect(dialog.get_by_role('button', name='forensics', exact=True)).to_be_visible()
    page.keyboard.type('foren')
    page.keyboard.press('Enter')
    expect(sentence(dialog)).to_contain_text('Adds forensics')
    page.keyboard.press('Escape')
    expect(dialog.get_by_text('Discard your changes to these tags?', exact=True)).to_be_visible()
    expect(dialog.get_by_role('button', name='Keep editing', exact=True)).to_be_focused()
    page.keyboard.press('Enter')
    expect(sentence(dialog)).to_contain_text('Adds forensics')
    page.keyboard.press('Escape')
    dialog.get_by_role('button', name='Discard changes', exact=True).click()
    expect(sentence(card)).to_have_text('Choose the tags this task can add to your documents.')


def test_tagging_is_offered_only_while_it_is_allowed(workflow_ui):
    ui, page = workflow_ui, workflow_ui.page
    record = tagging_record(ui, ui.personal_workflows[WORKFLOW_ID], {'scope_type': 'personal'})
    ui.open('/workspace/workflows')
    edit_workflow(page, record['name'])
    # A task that already tags says why it can't be saved. No other task offers it.
    card = page.locator('[data-workflow-tagging]')
    expect(card.get_by_role('alert')).to_contain_text('Your administrator doesn’t currently allow workflows to tag documents')
    expect(card.get_by_role('button', name='Change tags', exact=True)).to_be_disabled()
    page.get_by_role('button', name='Save workflow', exact=True).click()
    assert not ui.workflow_writes
    action = page.get_by_label('Document action', exact=True)
    action.select_option('none')
    expect(action.locator('option[value="tag"]')).to_have_count(0)


def group_workflow(ui, **run_as):
    ui.page.route('**/api/group_documents/tags?group_id=*', lambda route: route.fulfill(json={'tags': TAGS}))
    record = ui.group_workflows[GROUP_ID]['group-workflow']
    return tagging_record(ui, record, {'scope_type': 'group', 'scope_id': GROUP_ID}, tagging_run_as={
        'name': 'Dora Reyes', 'is_you': False, 'blocked': None, 'message': '', 'can_take_over': True, **run_as})


@pytest.mark.parametrize('width', [375, 1440])
def test_a_blocked_group_workflow_says_why_and_can_be_run_as_the_reader(workflow_ui, width):
    ui, page = workflow_ui, workflow_ui.page
    record = group_workflow(ui, blocked='tagging_permission_lost',
                            message='The person this workflow runs as can no longer tag documents in this workspace.')
    asked = []

    def run_as_me(route):
        asked.append(route.request.url)
        record['tagging_run_as'] = {'name': 'Workflow owner', 'is_you': True, 'blocked': None, 'message': '', 'can_take_over': False}
        route.fulfill(json={'success': True, 'workflow': record})

    page.route('**/api/group/workflows/*/run-as-me?group_id=*', run_as_me)
    ui.open('/groups', width=1440, height=1000)
    ui.select_group(GROUP_ID)
    page.set_viewport_size({'width': width, 'height': 1000})
    select_workflow(page, NAME)
    notice = workflow_detail(page, NAME).locator('[data-workflow-tagging-run-as]')
    expect(notice.get_by_role('alert')).to_contain_text('can no longer tag documents in this workspace. It runs as Dora Reyes.')
    assert fits(notice)
    picture(page, f'run-as-{width}')
    notice.get_by_role('button', name='Run as me', exact=True).click()
    question = notice.get_by_role('group', name='Run this workflow as me', exact=True)
    expect(question).to_contain_text('Its next runs will use your access to this group.')
    assert not asked
    question.get_by_role('button', name='Run as me', exact=True).click()
    expect(notice).to_contain_text('It runs as you.')
    expect(notice.get_by_role('button', name='Run as me', exact=True)).to_have_count(0)
    assert len(asked) == 1 and f'group_id={GROUP_ID}' in asked[0]


NUMBERS = {
    'matched': 14, 'updated': 10, 'unchanged': 1, 'skipped': 1, 'failed': 2, 'given_up': 1, 'runs_per_document': 3,
    'waiting': 12, 'waiting_exact': True, 'stopped_by': 'time',
}


def tagged_items():
    def item(index, state, **fields):
        outcome = {'document_id': f'd{index}', 'file_name': f'Report {index}.pdf', 'state': state, 'tags': [], 'why': '', 'code': None, 'tried': [0, 0]}
        shown = {name: fields.pop(name) for name in ('error', 'output_summary') if name in fields}
        return {'id': f'item-{index}', 'item_type': 'document', 'task_id': 'task-a', 'file_name': outcome['file_name'], **shown,
                'status': 'failed' if state == 'failed' else 'succeeded', 'tagging': {**outcome, **fields}}
    return [
        *(item(index, 'updated', tags=['forensics'], why=f'It reports on exhibit {index}.') for index in range(10)),
        item(10, 'unchanged', why='Nothing in the rules fits it.'),
        item(11, 'skipped', code='still_processing', output_summary='It is still being processed.'),
        item(12, 'failed', tried=[1, 0], error='The model’s answer couldn’t be used.'),
        item(13, 'failed', tried=[3, 0], error='The model’s answer couldn’t be used.'),
    ]


@pytest.mark.parametrize('width', [375, 1440])
def test_a_run_shows_its_counts_and_the_documents_behind_each(workflow_ui, width):
    ui, page = workflow_ui, workflow_ui.page
    record = tagging_record(ui, ui.personal_workflows[WORKFLOW_ID], {'scope_type': 'personal'})
    run = {**RUNS[1], 'workflow_id': WORKFLOW_ID}
    ui.workflow_runs[WORKFLOW_ID] = [run]
    ui.run_steps = {run['id']: run_steps(run, [row('task-a', task_id='task-a', tagging=NUMBERS)])}
    retried = []
    page.route('**/api/documents/tags', lambda route: route.fulfill(json={'tags': TAGS}))
    page.route(f'**/runs/{run["id"]}/items*', lambda route: route.fulfill(json={'items': tagged_items()}))
    page.route('**/tasks/task-a/tagging/retry', lambda route: (retried.append(route.request.method), route.fulfill(json={'success': True, 'count': 1})))
    ui.open('/workspace/workflows', width=width, height=1200)
    runs = open_workflow_runs(page, record['name'])
    result = runs.get_by_role('region', name='Tagging result', exact=True)
    expect(result).to_contain_text('This run read 14 documents.')
    expect(result).to_contain_text('The run reached its time limit. 12 more documents are waiting. The next run will continue from here.')
    counts = result.get_by_role('group', name='Show documents by result', exact=True)
    # Failures come first, because they are what a person may have to act on.
    expect(counts.get_by_role('button', name='Failed 2', exact=False)).to_have_attribute('aria-pressed', 'true')
    expect(result.get_by_text('The next run will try it again.', exact=False)).to_be_visible()
    expect(result.get_by_text('It failed in 3 runs, so later runs leave it out.', exact=False)).to_be_visible()
    result.scroll_into_view_if_needed()
    picture(page, f'result-failed-{width}')
    result.get_by_role('button', name='Try it again', exact=True).click()
    expect(result.get_by_text('The next run will try it again.', exact=True)).to_be_visible()
    assert retried == ['POST']
    tagged = counts.get_by_role('button', name='Tagged 10', exact=False)
    tagged.focus()
    page.keyboard.press('Enter')
    expect(result.get_by_role('heading', name='10 documents were tagged', exact=True)).to_be_visible()
    shown = result.get_by_role('list', name='Documents: Tagged', exact=True)
    expect(shown.get_by_role('listitem')).to_have_count(8)
    expect(shown).to_contain_text('It reports on exhibit 0.')
    picture(page, f'result-tagged-{width}')
    result.get_by_role('button', name='Show 2 more', exact=True).click()
    expect(shown.get_by_role('listitem')).to_have_count(10)
    counts.get_by_role('button', name='Skipped 1', exact=False).click()
    expect(result.get_by_text('It is still being processed. The next run will look at it again.', exact=True)).to_be_visible()
    assert fits(result)


def test_a_run_with_nothing_new_says_so_and_loads_no_documents(workflow_ui):
    ui, page = workflow_ui, workflow_ui.page
    record = tagging_record(ui, ui.personal_workflows[WORKFLOW_ID], {'scope_type': 'personal'})
    run = {**RUNS[1], 'workflow_id': WORKFLOW_ID}
    ui.workflow_runs[WORKFLOW_ID] = [run]
    empty = {**NUMBERS, **dict.fromkeys(('matched', 'updated', 'unchanged', 'skipped', 'failed', 'given_up', 'waiting'), 0), 'stopped_by': None}
    ui.run_steps = {run['id']: run_steps(run, [row('task-a', task_id='task-a', tagging=empty)])}
    ui.open('/workspace/workflows')
    result = open_workflow_runs(page, record['name']).get_by_role('region', name='Tagging result', exact=True)
    expect(result).to_have_text('There were no new documents to tag.')
    assert not [entry for entry in ui.requests if entry.path.endswith('/items')]


# -- tags a task creates --------------------------------------------------------------

@pytest.mark.parametrize('width', [375, 1440])
def test_a_task_can_be_allowed_to_create_tags_with_the_keyboard(workflow_ui, width):
    ui, page = workflow_ui, workflow_ui.page
    allow_tagging(ui, count=1, new_tags={'refused': None, 'most': 25})
    page.route('**/workflows/document-tagging/try', lambda route: route.fulfill(json={
        'document_id': 'doc-0', 'file_name': 'Report.pdf', 'code': None, 'message': '', 'state': 'updated', 'tags': ['forensics'],
        'already_has': [], 'why': 'It follows an exhibit.', 'new_tags': [{'name': 'chain-of-custody', 'why': 'No other tag fits.'}]}))
    card = start_task(ui, width=width)
    card.get_by_role('button', name='Choose tags', exact=True).click()
    dialog = dialog_of(page)
    switch = dialog.get_by_role('checkbox', name='Let this task create new tags', exact=False)
    expect(switch).not_to_be_checked()
    expect(dialog.get_by_label('New tags for each run, at most', exact=True)).to_have_count(0)
    switch.focus()
    page.keyboard.press('Space')
    limit = dialog.get_by_label('New tags for each run, at most', exact=True)
    expect(limit).to_have_value('5')
    expect(sentence(dialog)).to_have_text('Creates tags that follow your rules, up to 5 new tags in each run. Tags a document already has stay as they are.')
    # Clearing the number leaves the switch on and says what is missing.
    limit.fill('')
    expect(switch).to_be_checked()
    expect(dialog.get_by_text('Allow from 1 to 25 new tags for each run.', exact=True)).to_be_visible()
    expect(dialog.get_by_role('button', name='Use these tags', exact=True)).to_be_disabled()
    limit.fill('2')
    add_tag(dialog, 'forensics')
    dialog.get_by_role('button', name='Try it', exact=True).click()
    results = dialog.get_by_role('list', name='What the task would add', exact=True)
    expect(results).to_contain_text('chain-of-custody')
    expect(results.get_by_text('New tag', exact=True)).to_be_visible()
    assert fits(dialog)
    picture(page, f'new-tags-setup-{width}')
    dialog.get_by_role('button', name='Use these tags', exact=True).click()
    save(page)
    assert saved_task(ui)['document_action']['tagging']['new_tags_per_run'] == 2


@pytest.mark.parametrize('refused,words', [
    ('administrator', 'Your administrator doesn’t currently allow workflows to create tags.'),
    ('workspace', 'You can change that on its Tags page.'),
])
def test_a_task_says_who_can_turn_new_tags_on(workflow_ui, refused, words):
    ui, page = workflow_ui, workflow_ui.page
    allow_tagging(ui, new_tags={'refused': refused, 'most': 25})
    card = start_task(ui)
    card.get_by_role('button', name='Choose tags', exact=True).click()
    dialog = dialog_of(page)
    expect(dialog.get_by_role('checkbox', name='Let this task create new tags', exact=False)).to_be_disabled()
    expect(dialog.get_by_text(words, exact=False)).to_be_visible()


@pytest.mark.parametrize('width', [375, 1440])
def test_a_run_lists_the_tags_it_created(workflow_ui, width):
    ui, page = workflow_ui, workflow_ui.page
    record = tagging_record(ui, ui.personal_workflows[WORKFLOW_ID], {'scope_type': 'personal'})
    run = {**RUNS[1], 'workflow_id': WORKFLOW_ID}
    ui.workflow_runs[WORKFLOW_ID] = [run]
    numbers = {**NUMBERS, 'new_tags': {'limit': 2, 'refused': None, 'created': [
        {'name': 'chain-of-custody', 'why': 'It follows an exhibit from hand to hand.', 'documents': 3},
        {'name': 'lab-request', 'why': '', 'documents': 1}]}}
    ui.run_steps = {run['id']: run_steps(run, [row('task-a', task_id='task-a', tagging=numbers)])}
    page.route('**/api/documents/tags', lambda route: route.fulfill(json={'tags': TAGS}))
    page.route(f'**/runs/{run["id"]}/items*', lambda route: route.fulfill(json={'items': tagged_items()}))
    ui.open('/workspace/workflows', width=width, height=1200)
    result = open_workflow_runs(page, record['name']).get_by_role('region', name='Tagging result', exact=True)
    expect(result.get_by_role('heading', name='This run created 2 new tags', exact=True)).to_be_visible()
    created = result.get_by_role('list', name='New tags', exact=True)
    expect(created.get_by_role('listitem')).to_have_text([
        'chain-of-custodyAdded to 3 documents. It follows an exhibit from hand to hand.', 'lab-requestAdded to 1 document.'])
    expect(result.get_by_text('This run created as many tags as the task allows (2)', exact=False)).to_be_visible()
    assert fits(result)
    result.scroll_into_view_if_needed()
    picture(page, f'new-tags-result-{width}')
