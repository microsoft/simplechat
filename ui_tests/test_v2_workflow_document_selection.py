# test_v2_workflow_document_selection.py
"""
Real-bundle UI tests for explanatory per-task document filters and advisory preview.
Version: 1.0.483
Implemented in: 0.261.332
Updated for the current editor, where a workflow with more than one task is edited in the task builder: 1.0.336
The selection is a summary card, changed in the Choose documents dialog: 1.0.483

Uses the shared Azure Playwright-compatible closed browser harness. No production
workflow, document, or model is contacted; saved API payloads are inspected.
"""

import re
import sys
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError, expect

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'functional_tests'))
sys.path.insert(0, str(ROOT / 'ui_tests'))
sys.path.insert(0, str(ROOT / 'ui_tests' / 'fixtures'))
sys.path.insert(0, str(ROOT / 'application' / 'single_app'))  # workflow_assist imports app modules by bare name

from test_support import workflow_assist as wa
from test_workflow_goal_first_authoring import PROMPT, goal_operations
from ui_tests.fixtures import workflow_task_builder as steps
from ui_tests.fixtures.workflow_editor import GROUP_ID, WORKFLOW_ID, workflow_ui
from ui_tests.fixtures.workflow_workbench import create_workflow, edit_workflow, open_workflow_runs
from ui_tests.test_v2_workflow_ask_ai import (
    answered, ask, ask_ui, open_ask_ai, open_classic, undo_button,
)

pytestmark = pytest.mark.ui


def prepare(ui, workspaces=None, *, width=1440):
    ui.editor_option_overrides = {'document_workspaces': workspaces or [{'scope_type': 'personal', 'name': 'My workspace'}]}
    ui.page.route('**/api/documents/tags', lambda route: route.fulfill(json={'tags': [{'name': 'X'}, {'name': 'Finance'}]}))
    ui.open('/workspace/workflows', width=width, height=1000)
    create_workflow(ui.page)
    ui.page.get_by_label('Workflow name', exact=True).fill('Recent document review')
    ui.page.get_by_label('Runner type', exact=True).select_option('agent')
    ui.page.get_by_label('Agent', exact=True).select_option(label='Workspace reviewer')
    ui.page.get_by_label('Task name', exact=True).fill('Review matching documents')
    ui.page.get_by_label('Instructions', exact=True).fill('Summarize the matching documents.')
    ui.page.get_by_label('Document action', exact=True).select_option('analyze')
    ui.page.get_by_label('Document source', exact=True).select_option('recent')
    return ui.page.locator('[data-workflow-document-selection]')


def dialog_for(page):
    return page.get_by_role('dialog', name='Choose documents', exact=True)


def change(selector):
    selector.get_by_role('button', name='Change documents', exact=True).click()
    return dialog_for(selector.page)


def use(dialog):
    chosen = summary(dialog).inner_text()
    page = dialog.page
    dialog.get_by_role('button', name='Use this selection', exact=True).click()
    expect(dialog).to_have_count(0)
    # The editor applies the change just after the click has finished.
    expect(summary(page).filter(has_text=chosen)).to_be_visible()


def summary(area):
    return area.get_by_label('Document selection summary', exact=True)


def answer(items=(), **fields):
    return {'count': len(items), 'count_exact': True, 'limit': 50, 'within_limit': True, 'cutoff_ts': 1700000000,
            'advisory': True, 'items': [
                {'document_id': f'doc-{index}', 'scope_type': 'personal', 'scope_id': 'owner', 'tags': [],
                 'time': 1700000100 + index, **item} for index, item in enumerate(items)], **fields}


def fits(area):
    layout = area.evaluate('(element) => ({width: element.clientWidth, scroll: element.scrollWidth})')
    return layout['scroll'] <= layout['width'] + 1


def saved_action(ui, index=0):
    writes = [entry for entry in ui.workflow_writes if entry.method == 'POST']
    assert writes, ui.page.get_by_role('alert').all_text_contents()
    return writes[-1].body['tasks'][index]['document_action']


def save(page):
    page.get_by_role('button', name='Save workflow', exact=True).click()
    expect(page.get_by_role('region', name='Edit workflow', exact=True)).to_have_count(0)


@pytest.mark.parametrize('width', [375, 1440])
def test_tags_dates_and_filters_are_chosen_previewed_and_saved_exactly(workflow_ui, width):
    ui, page = workflow_ui, workflow_ui.page
    previews = []

    def preview(route):
        previews.append(route.request.post_data_json)
        route.fulfill(json=answer([
            {'file_name': 'Tim-report.pdf', 'tags': ['X']}, {'file_name': '<script>alert(1)</script>.csv'},
        ]))

    page.route('**/workflows/document-selection/preview', preview)
    selector = prepare(ui, width=width)
    expect(summary(selector)).to_have_text('Documents in My workspace added or updated in the last hour.')
    expect(selector.get_by_text('2 documents match right now', exact=True)).to_be_visible()
    dialog = change(selector)
    dialog.get_by_role('button', name='Add a tag to Any of', exact=True).click()
    # The tag list is ready for typing, and Enter takes the only match.
    expect(dialog.get_by_label('Find a tag for Any of', exact=True)).to_be_focused()
    page.keyboard.type('x')
    page.keyboard.press('Enter')
    expect(dialog.get_by_role('button', name='Add a tag to Any of', exact=True)).to_be_focused()
    dialog.get_by_role('button', name='Add a tag to None of', exact=True).click()
    # A tag is used once, so X isn't offered again.
    expect(dialog.get_by_role('button', name='X', exact=True)).to_have_count(0)
    dialog.get_by_role('button', name='Finance', exact=True).click()
    dialog.get_by_role('button', name='File name, type, classification, author or keyword', exact=True).click()
    expect(dialog.get_by_role('alert')).to_contain_text('Enter some text for each filter')
    expect(dialog.get_by_role('button', name='Use this selection', exact=True)).to_be_disabled()
    dialog.get_by_label('Text for file name', exact=True).fill('Tim')
    dialog.get_by_role('button', name='Add a group', exact=True).click()
    group = dialog.get_by_role('group', name='Filter group', exact=True)
    group.get_by_label('Filter by', exact=True).select_option('file_type')
    group.get_by_role('checkbox', name='PDF', exact=True).check()
    group.get_by_role('checkbox', name='CSV', exact=True).check()
    dialog.get_by_role('radio', name='In the last', exact=True).check()
    dialog.get_by_label('Amount of time', exact=True).fill('5')
    dialog.get_by_label('Unit of time', exact=True).select_option('days')
    dialog.get_by_label('Use the date each document was', exact=True).select_option('added')
    expect(summary(dialog)).to_have_text(
        'Documents in My workspace tagged X, not tagged Finance, added in the last 5 days, '
        'where the file name starts with “Tim” and the file type is PDF or CSV.')
    expect(dialog.get_by_text('2 documents match right now', exact=True)).to_be_visible()
    expect(dialog.get_by_text('<script>alert(1)</script>.csv', exact=True)).to_be_visible()
    assert fits(dialog)
    expected = {
        'scopes': [{'scope_type': 'personal'}], 'on_empty': 'report', 'time_basis': 'added',
        'filters': {'operator': 'and', 'conditions': [
            {'field': 'tags', 'operator': 'has_any', 'value': ['X']},
            {'field': 'tags', 'operator': 'has_none', 'value': ['Finance']},
            {'field': 'filename', 'operator': 'starts_with', 'value': 'Tim', 'match_case': False},
            {'operator': 'or', 'conditions': [
                {'field': 'file_type', 'operator': 'has_any', 'value': ['pdf', 'csv'], 'match_case': False}]},
        ]},
    }
    assert previews[-1]['document_selection'] == expected and previews[-1]['recent_window_minutes'] == 7200
    # A workflow that was never saved has no last run to start from.
    assert 'workflow_id' not in previews[-1]
    use(dialog)
    expect(selector.get_by_role('button', name='Change documents', exact=True)).to_be_focused()
    expect(summary(selector)).to_contain_text('tagged X, not tagged Finance')
    assert fits(selector)
    save(page)
    assert saved_action(ui)['document_selection'] == expected
    assert saved_action(ui)['recent_window_minutes'] == 7200


def test_since_the_last_run_starts_from_the_saved_tasks_own_last_run(workflow_ui):
    ui, page = workflow_ui, workflow_ui.page
    ui.editor_option_overrides = {'document_workspaces': [{'scope_type': 'personal', 'name': 'My workspace'}]}
    page.route('**/api/documents/tags', lambda route: route.fulfill(json={'tags': []}))
    previews, now = [], int(time.time())

    def preview(route):
        previews.append(route.request.post_data_json)
        kind = (previews[-1]['document_selection'].get('window') or {}).get('kind')
        route.fulfill(json=answer([{'file_name': 'New.pdf', 'time': now - 60}], cutoff_ts=now - 7200, **({'window': {
            'kind': kind, 'from_ts': now - 7200, 'to_ts': now, 'remaining': 3, 'remaining_exact': True, 'more': True,
            'passed_over': 0, 'first_run': False}} if kind == 'since_last_run' else {})))

    page.route('**/workflows/document-selection/preview', preview)
    record = ui.personal_workflows[WORKFLOW_ID]
    record['tasks'][0]['document_action'] = {
        'type': 'analyze', 'target_mode': 'recent', 'recent_window_minutes': 60, 'doc_scope': 'personal',
        'document_selection': {'scopes': [{'scope_type': 'personal'}],
                               'filters': {'operator': 'and', 'conditions': []}, 'on_empty': 'report'},
    }
    ui.open('/workspace/workflows')
    edit_workflow(page, record['name'])
    selector = steps.Step(page, 'task-a').locator('[data-workflow-document-selection]')
    expect(selector.get_by_text('1 document matches right now', exact=True)).to_be_visible()
    dialog = change(selector)
    empty = dialog.get_by_label('If no documents match', exact=True)
    expect(empty.locator('option')).to_have_count(2)
    dialog.get_by_role('radio', name='Since the last successful run', exact=True).check()
    dialog.get_by_label('First run includes documents from the last', exact=True).select_option('10080')
    empty.select_option('skip_run')
    expect(dialog.get_by_text('The last run read documents up to', exact=False)).to_be_visible()
    expect(dialog.get_by_text('3 more are waiting for later runs.', exact=True)).to_be_visible()
    assert previews[-1]['workflow_id'] == WORKFLOW_ID and previews[-1]['task_id'] == 'task-a'
    # Only this window can end the run without a message, so leaving it goes back to saying so.
    dialog.get_by_role('radio', name='Any time', exact=True).check()
    expect(empty).to_have_value('report')
    expect(dialog.get_by_label('Use the date each document was', exact=True)).to_have_count(0)
    dialog.get_by_role('radio', name='Since the last successful run', exact=True).check()
    dialog.get_by_label('First run includes documents from the last', exact=True).select_option('10080')
    empty.select_option('skip_run')
    use(dialog)
    expect(summary(selector)).to_have_text('Documents in My workspace added since the last successful run.')
    with page.expect_response(lambda response: response.request.method in ('POST', 'PUT', 'PATCH')
                              and '/api/user/workflows' in response.url and 'preview' not in response.url):
        steps.save_workflow(page)
    saved = ui.workflow_writes[-1].body['tasks'][0]['document_action']
    assert saved['document_selection']['window'] == {'kind': 'since_last_run', 'first_run_minutes': 10080}
    assert saved['document_selection']['time_basis'] == 'added' and saved['document_selection']['on_empty'] == 'skip_run'
    assert saved['recent_window_minutes'] == 10080


def test_dates_untagged_documents_and_a_date_mistake(workflow_ui):
    ui, page = workflow_ui, workflow_ui.page
    selector = prepare(ui)
    dialog = change(selector)
    dialog.get_by_text('Only documents with no tags', exact=True).click()
    expect(dialog.get_by_role('checkbox', name='Only documents with no tags', exact=True)).to_be_checked()
    expect(dialog.get_by_role('button', name='Add a tag to Any of', exact=True)).to_be_disabled()
    dialog.get_by_role('radio', name='Between dates', exact=True).check()
    dialog.get_by_label('Start date', exact=True).fill('2026-12-22')
    dialog.get_by_label('End date', exact=True).fill('2026-12-18')
    expect(dialog.get_by_role('alert')).to_contain_text('Choose an end date that is the same as or later than the start date.')
    expect(dialog.get_by_role('button', name='Use this selection', exact=True)).to_be_disabled()
    dialog.get_by_label('Start date', exact=True).fill('2026-12-18')
    dialog.get_by_label('End date', exact=True).fill('2026-12-22')
    expect(dialog.get_by_role('alert')).to_have_count(0)
    expect(summary(dialog)).to_have_text(
        'Documents in My workspace with no tags, added or updated from Dec 18, 2026 to Dec 22, 2026.')
    expect(dialog.get_by_text('No documents match right now', exact=True)).to_be_visible()
    use(dialog)
    save(page)
    saved = saved_action(ui)['document_selection']
    zone = page.evaluate('Intl.DateTimeFormat().resolvedOptions().timeZone')
    assert saved['window'] == {'kind': 'between', 'from': '2026-12-18', 'to': '2026-12-22', 'timezone': zone}
    assert saved['filters'] == {'operator': 'and', 'conditions': [{'field': 'tags', 'operator': 'is_empty'}]}


def test_keyboard_closes_one_layer_at_a_time_and_unsaved_changes_are_asked_about(workflow_ui):
    ui, page = workflow_ui, workflow_ui.page
    selector = prepare(ui)
    before = summary(selector).inner_text()
    opener = selector.get_by_role('button', name='Change documents', exact=True)
    opener.focus()
    page.keyboard.press('Enter')
    dialog = dialog_for(page)
    # Nothing has changed yet, so Escape simply closes it.
    page.keyboard.press('Escape')
    expect(dialog).to_have_count(0)
    expect(opener).to_be_focused()
    page.keyboard.press('Enter')
    dialog.get_by_role('button', name='Add a tag to All of', exact=True).press('Enter')
    page.keyboard.press('Escape')
    expect(dialog.get_by_label('Find a tag for All of', exact=True)).to_have_count(0)
    expect(dialog).to_be_visible()
    dialog.get_by_role('radio', name='In the last', exact=True).focus()
    page.keyboard.press('ArrowDown')
    expect(dialog.get_by_role('radio', name='Between dates', exact=True)).to_be_checked()
    page.keyboard.press('Escape')
    expect(dialog.get_by_text('Discard your changes to this selection?', exact=True)).to_be_visible()
    expect(dialog.get_by_role('button', name='Keep editing', exact=True)).to_be_focused()
    page.keyboard.press('Enter')
    expect(dialog.get_by_role('radio', name='Between dates', exact=True)).to_be_checked()
    page.keyboard.press('Escape')
    dialog.get_by_role('button', name='Discard changes', exact=True).click()
    expect(dialog).to_have_count(0)
    expect(summary(selector)).to_have_text(before)
    dialog = change(selector)
    dialog.get_by_role('radio', name='Any time', exact=True).check()
    dialog.get_by_role('button', name='Cancel', exact=True).click()
    expect(dialog).to_have_count(0)
    expect(summary(selector)).to_have_text(before)


def test_preview_problems_are_shown_and_can_be_tried_again(workflow_ui):
    ui, page = workflow_ui, workflow_ui.page
    selector = prepare(ui)
    dialog = change(selector)
    page.route('**/workflows/document-selection/preview', lambda route: ui._json(
        route, {'error': 'The filename regular expression is invalid. Review its syntax.',
                'code': 'document_selection_regex_invalid'}, 400))
    dialog.get_by_role('button', name='File name, type, classification, author or keyword', exact=True).click()
    dialog.get_by_label('Rule', exact=True).select_option('regex')
    dialog.get_by_label('Regular expression', exact=True).fill('[')
    expect(dialog.get_by_text('The filename regular expression is invalid. Review its syntax.', exact=True)).to_be_visible()
    page.unroute('**/workflows/document-selection/preview')
    page.route('**/workflows/document-selection/preview', lambda route: route.fulfill(json=answer([{'file_name': 'Tim.pdf'}])))
    dialog.get_by_role('button', name='Try again', exact=True).click()
    expect(dialog.get_by_text('1 document matches right now', exact=True)).to_be_visible()
    too_many = '812 documents match, and this task can read up to 50. Choose a time period instead of any time, or add tags or other filters.'
    page.unroute('**/workflows/document-selection/preview')
    page.route('**/workflows/document-selection/preview', lambda route: ui._json(route, {
        'error': too_many, 'code': 'document_selection_limit_exceeded', 'count': 812, 'count_exact': True, 'limit': 50}, 422))
    dialog.get_by_role('radio', name='Any time', exact=True).check()
    expect(dialog.get_by_text(too_many, exact=True)).to_be_visible()
    dialog.get_by_role('radio', name='In the last', exact=True).check()
    dialog.get_by_label('Unit of time', exact=True).select_option('days')
    dialog.get_by_label('Amount of time', exact=True).fill('366')
    expect(dialog.get_by_role('alert')).to_contain_text('between 1 minute and 365 days')
    expect(dialog.get_by_text('Finish the selection to see which documents match', exact=True)).to_be_visible()


def test_group_tasks_keep_their_workspace_and_their_own_selections(workflow_ui):
    ui, page = workflow_ui, workflow_ui.page
    ui.editor_option_overrides = {'document_workspaces': [
        {'scope_type': 'group', 'scope_id': GROUP_ID, 'name': 'Alpha Group'},
    ]}
    requests = []

    def tags(route):
        assert parse_qs(urlsplit(route.request.url).query) == {'group_id': [GROUP_ID]}
        route.fulfill(json={'tags': [{'name': 'X'}]})

    def preview(route):
        assert parse_qs(urlsplit(route.request.url).query) == {'group_id': [GROUP_ID]}
        requests.append(route.request.post_data_json)
        route.fulfill(json=answer())

    page.route('**/api/group_documents/tags?group_id=*', tags)
    page.route('**/workflows/document-selection/preview?group_id=*', preview)
    ui.open('/groups')
    ui.select_group(GROUP_ID)
    create_workflow(page)
    page.get_by_label('Workflow name', exact=True).fill('Group rolling review')
    page.get_by_label('Model', exact=True).select_option(label='Workspace GPT · aoai')
    page.get_by_label('Instructions', exact=True).fill('Review tagged documents.')
    page.get_by_label('Document action', exact=True).first.select_option('analyze')
    page.get_by_label('Document source', exact=True).first.select_option('recent')
    dialog = change(page.locator('[data-workflow-document-selection]').first)
    # The group's own workspace is the only choice.
    expect(dialog.get_by_role('button', name='Change workspaces', exact=True)).to_have_count(0)
    dialog.get_by_role('button', name='Add a tag to Any of', exact=True).click()
    dialog.get_by_role('button', name='X', exact=True).click()
    expect(dialog.get_by_text('No documents match right now', exact=True)).to_be_visible()
    use(dialog)
    # A second task moves both into the task builder, which opens on the new one.
    page.get_by_role('button', name='Add task', exact=True).click()
    second = steps.selected_step(page)
    second.get_by_label('Instructions', exact=True).fill('Search different recent documents.')
    second.get_by_label('Document action', exact=True).select_option('search')
    second.get_by_label('Document source', exact=True).select_option('recent')
    dialog = change(second.locator('[data-workflow-document-selection]'))
    dialog.get_by_role('radio', name='In the last', exact=True).check()
    dialog.get_by_label('Unit of time', exact=True).select_option('days')
    dialog.get_by_label('Amount of time', exact=True).fill('3')
    use(dialog)
    first = steps.step(page, 'Task 1')
    expect(summary(first.locator('[data-workflow-document-selection]'))).to_contain_text('tagged X')
    with page.expect_response(lambda response: response.request.method == 'POST' and
                              urlsplit(response.url).path == '/api/group/workflows'):
        steps.save_workflow(page)
    saved = [entry for entry in ui.workflow_writes if entry.method == 'POST'][-1]
    assert saved.query['group_id'] == [GROUP_ID]
    first, second = [task['document_action'] for task in saved.body['tasks']]
    assert first['document_selection']['filters']['conditions'] == [{'field': 'tags', 'operator': 'has_any', 'value': ['X']}]
    assert first['document_selection']['scopes'] == [{'scope_type': 'group', 'scope_id': GROUP_ID}]
    assert first['document_selection'] in [request['document_selection'] for request in requests]
    assert first['recent_window_minutes'] == 60 and second['recent_window_minutes'] == 4320
    assert second['document_selection']['filters']['conditions'] == []


def test_ai_selection_clarification_and_undo_rehydrate_guided_fields(ask_ui):
    ui, page = ask_ui, ask_ui.page
    ui.editor_option_overrides = {'document_workspaces': [{'scope_type': 'personal', 'name': 'My workspace'}]}
    page.route('**/api/documents/tags', lambda route: route.fulfill(json={'tags': []}))
    ui.assist.queue(ui.assist.pipeline(wa.reply('changed', 'Prepared the recent-document task.', [{
        'op': 'set_task_document_selection', 'task': 'task_1', 'action': 'analyze',
        'workspaces': ['workspace_1'], 'recent_window_minutes': 7200, 'on_empty': 'report',
        'filters': {'operator': 'and', 'conditions': [
            {'field': 'filename', 'operator': 'starts_with', 'value': 'Tim', 'match_case': False},
        ]},
    }], clarification={'question': 'What time should the workflow run?', 'fields': ['schedule_time']})))
    editor = open_classic(ui)
    panel = open_ask_ai(editor)
    body = ask(ui, panel, 'Review Tim documents from the last five days on Tuesday and Thursday.')
    card = answered(panel, body)
    expect(card.get_by_text('What time should the workflow run?', exact=False)).to_be_visible()
    # The saved workflow has two tasks, so the first task's fields are in the task builder.
    task = steps.Step(page, 'task-a')
    selector = task.locator('[data-workflow-document-selection]')
    expect(summary(selector)).to_contain_text('the file name starts with “Tim”')
    steps.close_builder(page)
    undo_button(card).click()
    expect(task.locator('[data-workflow-document-selection]')).to_have_count(0)
    steps.close_builder(page)
    assert not ui.workflow_writes


@pytest.mark.parametrize('scope', ['personal', 'group'])
def test_malformed_saved_selection_is_resettable_without_crashing(workflow_ui, scope):
    ui, page = workflow_ui, workflow_ui.page
    source = {'scope_type': scope, **({'scope_id': GROUP_ID} if scope == 'group' else {})}
    ui.editor_option_overrides = {'document_workspaces': [{**source, 'name': 'Current workspace'}]}
    record = ui.group_workflows[GROUP_ID]['group-workflow'] if scope == 'group' else ui.personal_workflows[WORKFLOW_ID]
    record['tasks'][0]['document_action'] = {
        'type': 'analyze', 'target_mode': 'recent', 'recent_window_minutes': 60,
        'doc_scope': scope, 'document_selection': {
            'scopes': [None], 'filters': {'operator': 'and', 'conditions': []}, 'on_empty': 'report',
        },
    }
    if scope == 'group':
        ui.open('/groups')
        ui.select_group(GROUP_ID)
    else:
        ui.open('/workspace/workflows')
    edit_workflow(page, record['name'])
    task = steps.Step(page, record['tasks'][0]['id'])
    expect(task.get_by_text('can’t read. Reset it, or choose a different document action', exact=False)).to_be_visible()
    steps.save_workflow(page)
    assert not ui.workflow_writes
    task.get_by_role('button', name='Reset the document selection', exact=True).click()
    selector = task.locator('[data-workflow-document-selection]')
    expect(summary(selector)).to_have_text('Documents in Current workspace added or updated in the last hour.')


def test_unavailable_workspace_can_be_removed_without_losing_filters(workflow_ui):
    ui, page = workflow_ui, workflow_ui.page
    ui.editor_option_overrides = {'document_workspaces': [{'scope_type': 'personal', 'name': 'My workspace'}]}
    record = ui.personal_workflows[WORKFLOW_ID]
    record['tasks'][0]['document_action'] = {
        'type': 'analyze', 'target_mode': 'recent', 'recent_window_minutes': 7200,
        'doc_scope': 'all', 'document_selection': {
            'scopes': [{'scope_type': 'personal'}, {'scope_type': 'group', 'scope_id': 'unavailable-group'}],
            'filters': {'operator': 'and', 'conditions': [
                {'field': 'filename', 'operator': 'starts_with', 'value': 'Tim'},
            ]},
            'on_empty': 'report',
        },
    }
    ui.open('/workspace/workflows')
    edit_workflow(page, record['name'])
    selector = steps.Step(page, record['tasks'][0]['id']).locator('[data-workflow-document-selection]')
    expect(selector.get_by_role('alert')).to_contain_text('You can’t open one of these workspaces any more.')
    dialog = change(selector)
    dialog.get_by_role('button', name='Remove unavailable workspace', exact=True).click()
    use(dialog)
    expect(selector.get_by_role('alert')).to_have_count(0)
    expect(summary(selector)).to_have_text(
        'Documents in My workspace added or updated in the last 5 days, where the file name starts with “Tim”.')


def test_a_tag_added_to_alternatives_narrows_them_and_never_becomes_one(workflow_ui):
    ui, page = workflow_ui, workflow_ui.page
    ui.editor_option_overrides = {'document_workspaces': [{'scope_type': 'personal', 'name': 'My workspace'}]}
    page.route('**/api/documents/tags', lambda route: route.fulfill(json={'tags': [{'name': 'X'}]}))
    either = {'operator': 'or', 'conditions': [
        {'field': 'filename', 'operator': 'contains', 'value': 'lab'},
        {'field': 'tags', 'operator': 'has_all', 'value': ['Y', 'Z'], 'match_case': True},
    ]}
    record = ui.personal_workflows[WORKFLOW_ID]
    record['tasks'][0]['document_action'] = {
        'type': 'analyze', 'target_mode': 'recent', 'recent_window_minutes': 60, 'doc_scope': 'personal',
        'document_selection': {'scopes': [{'scope_type': 'personal'}], 'filters': either, 'on_empty': 'report'},
    }
    ui.open('/workspace/workflows')
    edit_workflow(page, record['name'])
    selector = steps.Step(page, 'task-a').locator('[data-workflow-document-selection]')
    dialog = change(selector)
    expect(summary(dialog)).to_contain_text('where the file name contains “lab” or the tags include Y and Z.')
    dialog.get_by_role('button', name='Add a tag to None of', exact=True).click()
    dialog.get_by_role('button', name='X', exact=True).click()
    use(dialog)
    with page.expect_response(lambda response: response.request.method != 'GET'
                              and '/api/user/workflows' in response.url and 'preview' not in response.url):
        steps.save_workflow(page)
    saved = ui.workflow_writes[-1].body['tasks'][0]['document_action']['document_selection']
    assert saved['filters'] == {'operator': 'and', 'conditions': [
        {'field': 'tags', 'operator': 'has_none', 'value': ['X']}, either]}


@pytest.mark.parametrize('width', [390, 1280])
def test_hundreds_of_sources_are_discoverable_without_hundreds_of_controls(workflow_ui, width):
    ui, page = workflow_ui, workflow_ui.page
    tag_requests = []

    def tags(route):
        tag_requests.append(route.request.url)
        route.fulfill(json={'tags': []})

    page.route('**/api/group_documents/tags?group_id=*', tags)
    page.route('**/api/public-workspaces/*/documents/tags', tags)
    sources = [{'scope_type': 'personal', 'name': 'My workspace'}]
    sources += [{'scope_type': 'group', 'scope_id': f'g-{index}', 'name': f'Team {index:03}'}
                for index in range(110)]
    sources += [{'scope_type': 'public', 'scope_id': f'p-{index}', 'name': f'Public {index:03}'}
                for index in range(110)]
    sources += [{'scope_type': 'group', 'scope_id': identity, 'name': 'Same name'} for identity in ['duplicate-1', 'duplicate-2']]
    selector = prepare(ui, sources, width=width)
    assert not tag_requests
    selector = change(selector)
    selector.get_by_role('button', name='Change workspaces', exact=True).click()
    available = selector.get_by_role('list', name='Available source workspaces')
    expect(available.get_by_role('button')).to_have_count(25)
    search = selector.get_by_label('Find workspaces', exact=True)
    search.fill('Public 109')
    expect(available.get_by_role('button')).to_have_count(1)
    add = available.get_by_role('button', name=re.compile('^Add Public 109'))
    add.focus()
    page.keyboard.press('Enter')
    expect(selector.get_by_role('list', name='Selected source workspaces')).to_contain_text('Public 109')
    search.fill('Same name')
    expect(available.get_by_role('button')).to_have_count(2)
    expect(available).to_contain_text('duplicate-1')
    expect(available).to_contain_text('duplicate-2')
    selector.get_by_label('Source kind', exact=True).select_option('public')
    expect(available.get_by_role('button')).to_have_count(0)
    selector.get_by_label('Source kind', exact=True).select_option('group')
    search.fill('Team')
    for _index in range(18):
        available.locator('button:not(:disabled)').first.click()
    expect(selector.get_by_text('Selected workspaces (20 / 20)', exact=True)).to_be_visible()
    expect(available.locator('button:not(:disabled)')).to_have_count(0)
    selector.get_by_role('button', name=re.compile('^Remove Public 109')).click()
    expect(search).to_be_focused()
    expect(available.locator('button:not(:disabled)').first).to_be_enabled()
    search.fill('No workspace with this name')
    expect(selector.get_by_text('No workspaces match.', exact=False)).to_be_visible()
    layout = selector.evaluate('(element) => ({width: element.clientWidth, scroll: element.scrollWidth})')
    assert layout['scroll'] <= layout['width'] + 1
    assert all('p-109' in url or 'group_id=g-' in url for url in tag_requests)
    assert not ui.workflow_writes


def test_ai_goal_exposes_documents_and_missing_time_then_completes_without_reset(ask_ui):
    ui, page = ask_ui, ask_ui.page
    ui.editor_option_overrides = {'document_workspaces': [{'scope_type': 'personal', 'name': 'My workspace'}]}
    page.route('**/api/documents/tags', lambda route: route.fulfill(json={'tags': []}))
    ui.assist.queue(ui.assist.pipeline(wa.reply('changed', 'Prepared the Tuesday document summary.', goal_operations(),
        clarification={'question': 'What time should it run on Tuesday?', 'fields': ['schedule_time']})))
    editor = open_classic(ui)
    panel = open_ask_ai(editor)
    body = ask(ui, panel, PROMPT)
    card = answered(panel, body)
    expect(card.get_by_text('What time should it run on Tuesday?', exact=False)).to_be_visible()
    # The saved workflow has two tasks, so the first task's fields are in the task builder.
    task = steps.Step(page, 'task-a')
    expect(task.get_by_label('Document action', exact=True)).to_be_visible()
    expect(task.get_by_label('Document action', exact=True)).to_have_value('analyze')
    expect(task.get_by_label('Document source', exact=True)).to_have_value('recent')
    selector = task.locator('[data-workflow-document-selection]')
    expect(summary(selector)).to_contain_text('added in the last week')
    steps.close_builder(page)
    expect(editor.get_by_label('Trigger', exact=True)).to_have_value('interval')
    expect(editor.get_by_label('Time', exact=True)).to_have_value('')
    expect(editor.get_by_text('Choose a run time. This recurrence is incomplete', exact=False)).to_be_visible()
    expect(editor.get_by_text('tuesday · run time needed', exact=False).first).to_be_visible()
    page.get_by_role('button', name='Save workflow', exact=True).click()
    confirm = page.get_by_role('button', name='Confirm and save', exact=True)
    if confirm.is_visible():
        confirm.click()
    assert not ui.workflow_writes
    ui.assist.queue(ui.assist.pipeline(wa.reply('changed', 'Set Tuesday at 09:30.', [{
        'op': 'set_schedule_calendar', 'frequency': 'weekly', 'days_of_week': ['tuesday'], 'time_of_day': '09:30',
    }])))
    panel.get_by_role('tab', name='Ask AI', exact=True).click()
    followup = ask(ui, panel, '09:30')
    answered(panel, followup)
    expect(editor.get_by_label('Time', exact=True)).to_have_value('09:30')
    selector = task.locator('[data-workflow-document-selection]')
    expect(summary(selector)).to_contain_text('added in the last week')
    expect(task.get_by_label('Instructions', exact=True)).to_have_value(re.compile('Read all selected documents'))
    steps.close_builder(page)
    assert not ui.workflow_writes


def test_action_and_source_change_keep_recent_filters_but_never_hidden_ids(workflow_ui):
    ui, page = workflow_ui, workflow_ui.page
    selector = prepare(ui)
    dialog = change(selector)
    dialog.get_by_role('radio', name='In the last', exact=True).check()
    dialog.get_by_label('Unit of time', exact=True).select_option('days')
    dialog.get_by_label('Amount of time', exact=True).fill('6')
    dialog.get_by_label('Use the date each document was', exact=True).select_option('added')
    use(dialog)
    page.get_by_label('Document action', exact=True).select_option('choose')
    expect(page.get_by_label('Document source', exact=True)).to_have_value('recent')
    expect(summary(selector)).to_contain_text('added in the last 6 days')
    expect(page.get_by_text('This adds a selection-model call', exact=False)).to_be_visible()
    page.get_by_label('Document action', exact=True).select_option('search')
    expect(summary(selector)).to_contain_text('added in the last 6 days')
    page.get_by_label('Document source', exact=True).select_option('relevance')
    expect(page.locator('[data-workflow-document-selection]')).to_have_count(0)
    expect(page.get_by_role('list', name='Selected source workspaces')).to_contain_text('My workspace')
    expect(page.get_by_text('Only the chosen workspaces are searched.', exact=False)).to_be_visible()
    page.get_by_label('Document source', exact=True).select_option('recent')
    expect(summary(selector)).to_contain_text('in the last hour')


@pytest.mark.parametrize('kind', ['analyze', 'merge'])
def test_all_files_source_keeps_recent_workspace_without_adding_personal(workflow_ui, kind):
    ui, page = workflow_ui, workflow_ui.page
    selector = prepare(ui, [
        {'scope_type': 'personal', 'name': 'My workspace'},
        {'scope_type': 'group', 'scope_id': GROUP_ID, 'name': 'Chosen group'},
    ])
    dialog = change(selector)
    dialog.get_by_role('button', name='Change workspaces', exact=True).click()
    dialog.get_by_role('button', name=re.compile('^Remove My workspace')).click()
    dialog.get_by_role('button', name=re.compile('^Add Chosen group')).click()
    use(dialog)
    page.get_by_label('Document action', exact=True).select_option(kind)
    page.get_by_label('Document source', exact=True).select_option('all')
    expect(page.get_by_text('All eligible files in: Chosen group.', exact=False)).to_be_visible()
    page.get_by_role('button', name='Save workflow', exact=True).click()
    expect(page.get_by_role('region', name='Edit workflow', exact=True)).to_have_count(0)
    config = ui.workflow_writes[-1].body['tasks'][0]['document_action']
    assert config['doc_scope'] == 'group' and config['active_group_ids'] == [GROUP_ID]
    assert not config.get('document_ids') and 'document_selection' not in config


def test_unrepresentable_all_files_scope_never_silently_adds_personal(workflow_ui):
    ui, page = workflow_ui, workflow_ui.page
    page.route('**/api/public-workspaces/*/documents/tags', lambda route: route.fulfill(json={'tags': []}))
    selector = prepare(ui, [
        {'scope_type': 'personal', 'name': 'My workspace'},
        {'scope_type': 'group', 'scope_id': GROUP_ID, 'name': 'Chosen group'},
        {'scope_type': 'public', 'scope_id': 'public-1', 'name': 'Chosen public'},
    ])
    dialog = change(selector)
    dialog.get_by_role('button', name='Change workspaces', exact=True).click()
    dialog.get_by_role('button', name=re.compile('^Remove My workspace')).click()
    dialog.get_by_role('button', name=re.compile('^Add Chosen group')).click()
    dialog.get_by_role('button', name=re.compile('^Add Chosen public')).click()
    use(dialog)
    page.get_by_label('Document source', exact=True).select_option('all')
    expect(page.get_by_role('alert').filter(has_text='Choose a different source')).to_be_visible()
    expect(page.get_by_label('Document source', exact=True)).to_have_value('recent')
    expect(summary(selector)).to_contain_text('Documents in Chosen group and Chosen public')
    assert not ui.workflow_writes


@pytest.mark.parametrize('kind', ['analyze', 'refuse'])
@pytest.mark.parametrize('version', [1, 3])
def test_run_history_exposes_safe_runtime_action_and_separate_selection_cost(workflow_ui, kind, version):
    ui, page = workflow_ui, workflow_ui.page
    summary = '<img src=x onerror="window.untrustedChoice=true">'
    public_result = {'document_action_choice': {
        'action': kind, 'summary': summary, 'input_count': 2,
        'selection_token_usage': {'total_tokens': 15},
    }}
    ui.workflow_runs[WORKFLOW_ID] = [{
        'id': 'choice-run', 'workflow_id': WORKFLOW_ID, 'status': 'completed',
        'started_at': '2026-10-14T12:00:00Z', 'definition_version': version,
    }]
    page.route('**/api/user/workflows/*/runs/choice-run/items*', lambda route: route.fulfill(json={
        'items': [{
            'id': 'choice-item', 'item_type': 'task', 'task_id': 'review', 'label': 'Review',
            'status': 'succeeded' if kind == 'analyze' else 'failed',
            'workflow_result': public_result,
        }],
    }))
    execution = {
        'execution_id': 'choice-execution', 'node_id': 'review-node', 'node_kind': 'task',
        'task_id': 'review', 'iteration_path': [], 'attempt': 1,
        'state': 'completed' if kind == 'analyze' else 'failed', 'workflow_result': public_result,
    }
    page.route('**/api/user/workflows/*/runs/choice-run/executions?*', lambda route: route.fulfill(json={
        'executions': [execution], 'next_cursor': None,
    }))
    page.route('**/api/user/workflows/*/runs/choice-run/runtime/decisions?*', lambda route: route.fulfill(json={
        'decisions': [], 'next_cursor': None,
    }))
    page.route('**/api/user/workflows/*/runs/choice-run/executions/choice-execution/attempts?*',
               lambda route: route.fulfill(json={'attempts': [execution], 'next_cursor': None}))
    ui.open('/workspace/workflows')
    runs = open_workflow_runs(page, 'Quarterly review workflow')
    runs.get_by_role('button', name='Technical details for this run', exact=True).click()
    expect(runs.get_by_text(f'Runtime document action: {"Analyze" if kind == "analyze" else "Refused"}', exact=True)).to_be_visible()
    expect(runs.get_by_text(summary, exact=True)).to_be_visible()
    expect(runs.get_by_text('Selection-model tokens: 15.', exact=False)).to_be_visible()
    expect(runs.locator('img')).to_have_count(0)
    if version == 3:
        runs.get_by_role('button', name='Show execution attempts for choice-execution', exact=True).click()
        attempts = runs.get_by_role('list', name='Attempts for execution choice-execution', exact=True)
        expect(attempts.get_by_text(summary, exact=True)).to_be_visible()
