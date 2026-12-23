# test_v2_orchestration_plan_editor_backend.py
"""
Browser-to-Flask regression for editing and running an orchestration plan.
Version: 1.0.257
Implemented in: 0.261.102
Focus flow reviewed submission updated in: 0.261.411
Selected model continuity through editing and execution: 0.261.103
Retrying a failed ask resends the same request under its submission id: 0.261.200
Brought back in step with the application in: 1.0.257 (background polls answered by the
shared stub, the run detail read, one question per reason in a turn, the reasoning
notice read in the Review drawer, and the web search bound to the answer that reads it)
The saved messages the chat re-reads once a run ends answered from the backend's store: 1.0.336

The browser's real HTTP requests are forwarded to the actual Flask route test client.
Unlike the frontend-only suite, no orchestration response is fabricated by the browser
fixture. Model, source lookup, and Cosmos service boundaries remain deterministic.
The backend app registers only the orchestration routes, so the conversation's saved
messages, which the chat reads again once a run ends, are answered from the same message
store those routes write to, filtered the way `/api/get_messages` filters them.
The shared browser fixture supports local Chromium and configured Azure Playwright.
"""

import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

import pytest
from playwright.sync_api import expect

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / 'functional_tests'))

# Reuse the versioned HTTP fixture and the real-component browser harness.
import test_orchestration_plan_revision_routes as backend_tests  # noqa: E402
import test_v2_orchestration_plan_editor as editor_tests  # noqa: E402
from test_model_reasoning_capability_resolution import sdk_error  # noqa: E402
from test_v2_orchestration_plan_editor import (  # noqa: E402, F401
    connect_options,
    editor_assets,
    editor_browser,
)
from v2_pending_action_stubs import answer_background_poll, unanswered_requests_message  # noqa: E402


pytestmark = pytest.mark.ui


def saved_messages(backend, conversation_id):
    """The conversation's messages as `/api/get_messages` returns them, from the backend's store.

    Same order and filters as `api_get_messages` in route_backend_conversations.py: by
    timestamp, without soft-deleted messages, hidden generated artifacts, or inactive threads.
    """
    rows = sorted(
        (row for row in backend.messages.items.values() if row.get('conversation_id') == conversation_id),
        key=lambda row: (str(row.get('timestamp') or ''), str(row.get('id') or '')),
    )
    shown = []
    for row in rows:
        metadata = row.get('metadata') or {}
        if metadata.get('is_deleted') is True or metadata.get('is_generated_chat_artifact'):
            continue
        if (metadata.get('thread_info') or {}).get('active_thread') in (True, None):
            shown.append(row)
    return shown


@pytest.fixture(params=['legacy', 'terra'])
def integrated_editor(request, editor_browser, editor_assets):
    backend = backend_tests.PlanRevisionRouteTests()
    backend.setUp()
    selection = backend.use_modern_models() if request.param != 'legacy' else {}
    if request.param == 'luna-stale':
        selection.update(model_id='luna-model', model_deployment='gpt-5.6-luna')
        backend.settings['enable_web_search'] = True
        backend.provider_attempts = []
        backend.web_queries = []
        complete = backend.model.chat.completions.create

        def reject_unsupported_effort(**kwargs):
            backend.provider_attempts.append(kwargs)
            if kwargs.get('reasoning_effort') == 'minimal':
                raise sdk_error()
            return complete(**kwargs)

        def web_search(**kwargs):
            backend.web_queries.append(kwargs['web_search_query_text'])
            kwargs['system_messages_for_augmentation'].append({
                'role': 'system', 'content': 'Web evidence: opening hours from the winery website.',
            })
            return True

        backend.model.chat.completions.create = reject_unsupported_effort
        boundary = backend_tests.context_routes.fake_module(
            'functions_chat_web_search', perform_web_search=web_search,
        )
        patcher = patch.dict(sys.modules, {'functions_chat_web_search': boundary})
        patcher.start()
        backend.addCleanup(patcher.stop)
    context = editor_browser.new_context(viewport={'width': 1440, 'height': 900})
    page = context.new_page()
    errors = []
    requests = []
    unanswered = []

    def forward(route):
        request = route.request
        url = urlsplit(request.url)
        if f'{url.scheme}://{url.netloc}' != editor_tests.ORIGIN:
            errors.append(f'Unexpected browser origin: {request.url}')
            route.abort()
            return
        if request.method == 'GET' and url.path in editor_assets:
            route.fulfill(path=str(editor_assets[url.path]))
            return
        if url.path == '/favicon.ico':
            route.fulfill(status=204)
            return
        if request.method == 'GET' and url.path == '/api/get_messages':
            # Once a run has saved its answer, the chat reads the conversation's messages again.
            # Only the conversation the suite opened is answered; any other is a stray read.
            conversation_id = parse_qs(url.query).get('conversation_id', [''])[0]
            if conversation_id != 'conv1':
                unanswered.append(f'{request.method} {url.path}?{url.query}')
                route.abort()
                return
            requests.append({'path': url.path, 'status': 200, 'body': None})
            route.fulfill(json={'messages': saved_messages(backend, conversation_id)})
            return
        if not url.path.startswith('/api/v2/orchestration/'):
            # Orchestration requests go to the real routes below. Of the rest, only the chat's
            # background polls are answered, by the one stub every closed-API suite shares.
            if not answer_background_poll(route):
                unanswered.append(f'{request.method} {url.path}')
                route.abort()
            return
        response = backend.client.open(
            url.path + (f'?{url.query}' if url.query else ''),
            method=request.method, data=request.post_data,
            content_type=request.headers.get('content-type'), buffered=True,
        )
        requests.append({
            'path': url.path, 'status': response.status_code,
            'body': request.post_data_json if request.post_data else None,
        })
        if response.status_code >= 400:
            errors.append(f'Flask rejected {url.path}: {response.get_data(as_text=True)}')
        route.fulfill(
            status=response.status_code, content_type=response.content_type,
            body=response.get_data(),
        )

    page.route('**/*', forward)
    page.on('pageerror', lambda error: errors.append(str(error)))
    try:
        plan = backend.planned(
            approval_mode='manual' if request.param == 'luna-stale' else 'timed',
            reasoning_effort='minimal' if request.param == 'luna-stale' else '',
            **selection,
        )
        seeded = SimpleNamespace(assets=editor_assets, editors={'conv1': {'plan': plan}})
        editor_tests.mount(page, seeded, 'conv1', 'turn1')
        record = backend.runs.read_item(plan['run_id'], 'conv1')
        page.evaluate(
            """(record) => {
                const H = window.OrchHarness;
                H.stores.chat.useChatStore.setState({
                    messages: [{
                        id: record.user_message_id, role: 'user', content: record.user_message,
                        metadata: { orchestration_turn_id: record.turn_id },
                    }],
                });
                H.stores.bootstrap.useBootstrapStore.setState(state => ({
                    data: { ...state.data, user: { id: 'user1', display_name: 'Plan Tester' } },
                }));
            }""",
            {key: record[key] for key in ('user_message_id', 'user_message', 'turn_id')},
        )
        yield page, backend, requests, plan
    finally:
        context.close()
        backend.doCleanups()
        assert not unanswered, unanswered_requests_message(unanswered)
        assert not errors, errors


def test_real_editor_add_remove_question_restore_and_run(integrated_editor):
    page, backend, requests, original = integrated_editor
    initial_message_count = len(backend.messages.items)
    initial_chat_count = sum(
        message.get('role') in {'user', 'assistant'} for message in backend.messages.items.values()
    )
    dialog = editor_tests.open_editor(page)
    expect(dialog.get_by_role('button', name='Run saved revision')).to_be_enabled()
    held = backend.runs.read_item(original['run_id'], 'conv1')
    assert held['approval']['mode'] == 'manual'
    assert held['started_at'] is None
    expect(page.get_by_role('timer')).to_have_count(0)

    backend.edit_responses.append(backend_tests.revised_plan(searches=2))
    editor_tests.ask(page, 'Add another document search focused on winery prices.')
    editor_tests.wait_revision(page, 1, 'conv1', 'turn1')
    assert len(editor_tests.state(page, 'conv1', 'turn1')['plan']['steps']) == 3

    backend.edit_responses.append(backend_tests.revised_plan('Summarize the available comparison.', searches=0))
    editor_tests.ask(page, 'Remove the searches and summarize the available comparison.')
    editor_tests.wait_revision(page, 2, 'conv1', 'turn1')
    assert len(editor_tests.state(page, 'conv1', 'turn1')['plan']['steps']) == 1

    question = backend_tests.question()
    question['requested_schema']['properties']['day']['enum'] = ['Friday', 'Saturday']
    backend.edit_responses.append(question)
    editor_tests.ask(page, 'Compare winery prices on a different weekday.')
    questions = dialog.get_by_role('region', name='Planner edit questions')
    expect(questions).to_be_visible()
    expect(dialog.get_by_role('button', name='Run saved revision')).to_be_disabled()
    questions.get_by_role('radio', name='Friday', exact=True).check()
    backend.edit_responses.append(backend_tests.revised_plan('Compare winery prices on Friday.', searches=1))
    questions.get_by_role('button', name='Review answers', exact=True).click()
    questions.get_by_role('button', name='Use these answers', exact=True).click()
    editor_tests.wait_revision(page, 3, 'conv1', 'turn1')
    expect(questions).to_have_count(0)
    answer = next(entry['body'] for entry in requests if entry['body'] and entry['body'].get('action') == 'answer')
    assert answer['elicitation_response']['content']['day'] == 'Friday'

    dialog.get_by_role('tab', name='History', exact=True).click()
    dialog.get_by_role('button', name='Preview revision 0', exact=True).click()
    expect(dialog.get_by_role('button', name='Run saved revision')).to_be_disabled()
    dialog.get_by_role('button', name='Restore revision 0', exact=True).click()
    editor_tests.wait_revision(page, 4, 'conv1', 'turn1')

    task = 'Compare only Friday prices for the wineries near Grants Pass.'
    backend.edit_responses.append(backend_tests.revised_plan(task, searches=1))
    editor_tests.ask(page, task)
    editor_tests.wait_revision(page, 5, 'conv1', 'turn1')
    current = editor_tests.state(page, 'conv1', 'turn1')
    assert len(current['messages']) == 1
    assert not current['mainQuestions'] and not current['thoughts']
    assert len(backend.messages.items) == initial_message_count

    backend.search_queries.clear()
    dialog.get_by_role('button', name='Run saved revision').click()
    expect(dialog).to_have_count(0)
    page.wait_for_function(
        "() => window.OrchHarness.stores.chat.useChatStore.getState().messages.length === 2",
    )
    executions = [entry for entry in requests if entry['path'] == '/api/v2/orchestration/run']
    assert len(executions) == 1
    assert executions[0]['body']['run_id'] == current['plan']['run_id']
    assert executions[0]['body']['expected_version'] == current['plan']['edit_version']
    assert backend.search_queries == [task]
    assert task in json.dumps(backend.model.calls[-1]['messages'])
    saved = backend.runs.read_item(current['plan']['run_id'], 'conv1')
    assert saved['status'] == 'completed'
    # Saved payload sections share this container but are not extra conversation messages.
    assert sum(
        message.get('role') in {'user', 'assistant'} for message in backend.messages.items.values()
    ) == initial_chat_count + 1
    if hasattr(backend, 'model_clients'):
        assert saved['seeds']['model'] == backend_tests.TERRA_SELECTION
        assert all(call['model'] == 'gpt-5.6-terra' for call in backend.edit_calls)
        assert backend.model.calls[-1]['model'] == 'gpt-5.6-terra'
        for client in backend.model_clients:
            client.close.assert_called_once_with()


def test_stale_cancel_does_not_discard_another_tabs_new_question(integrated_editor):
    page, backend, requests, _original = integrated_editor
    dialog = editor_tests.open_editor(page)
    backend.edit_responses.append(backend_tests.question())
    editor_tests.ask(page, 'Compare on another weekday.')
    expect(dialog.get_by_role('region', name='Planner edit questions')).to_be_visible()
    shown = editor_tests.state(page, 'conv1', 'turn1')['editor']['state']
    old_question = shown['pending']

    updated, _body = backend.revise(
        shown, backend_tests.revised_plan('Compare prices on Friday.', searches=1),
        action='answer', elicitation_id=old_question['elicitation_id'],
        elicitation_revision=old_question['revision'],
        elicitation_response={'action': 'accept', 'content': {'day': 'Friday'}},
    )
    # A question of a reason the person already answered in this turn is not asked again
    # (from 1.0.224), so the newer request asks about something else.
    question = backend_tests.question()
    question['message'] = 'Which weekday should the newer request cover?'
    question['clarification_context']['reason'] = 'user_intent'
    newest, _body = backend.revise(updated, question, instruction='Plan another comparison.')

    dialog.get_by_role('button', name='Cancel change', exact=True).click()
    expect(dialog.get_by_role('alert')).to_contain_text('Review the current change')
    assert not [
        entry for entry in requests
        if entry['body'] and entry['body'].get('action') == 'discard'
    ]
    saved = backend.editor(newest['plan']['run_id'])
    assert saved['pending']['elicitation_id'] == newest['pending']['elicitation_id']

    dialog.get_by_role('button', name='Cancel change', exact=True).click()
    expect(dialog.get_by_role('button', name='Run saved revision')).to_be_enabled()
    discard = next(
        entry['body'] for entry in requests
        if entry['body'] and entry['body'].get('action') == 'discard'
    )
    assert discard['expected_version'] == newest['version']
    assert discard['elicitation_id'] == newest['pending']['elicitation_id']
    assert discard['elicitation_id'] != old_question['elicitation_id']
    assert backend.editor(newest['plan']['run_id'])['pending'] is None


def test_retrying_a_failed_ask_resends_the_same_request_under_its_id(integrated_editor):
    """The server records a submission id before the planner answers. Retrying the same request,
    even after closing and reopening the editor, must reuse that id so the server can tell a retry
    from a new request, and the stored chat must then hold the exchange once."""
    page, backend, requests, _original = integrated_editor
    dialog = editor_tests.open_editor(page)
    # An unusable reply fails the ask after the server has recorded its submission id.
    backend.edit_responses.append({'kind': 'plan', 'steps': []})
    instruction = 'Add another document search focused on winery prices.'
    editor_tests.ask(page, instruction)
    expect(editor_tests.thread_exchanges(dialog)).to_have_attribute('data-status', 'failed')

    dialog.get_by_role('button', name='Close the plan editor').click()
    dialog = editor_tests.open_editor(page)
    failed = editor_tests.thread_exchanges(dialog)
    expect(failed).to_have_attribute('data-status', 'failed')

    backend.edit_responses.append(backend_tests.revised_plan(searches=2))
    failed.get_by_role('button', name='Retry', exact=True).click()
    editor_tests.wait_revision(page, 1, 'conv1', 'turn1')

    asks = [entry for entry in requests if entry['path'].endswith('/revisions')]
    assert [entry['status'] for entry in asks] == [200, 200], asks
    first, retry = (entry['body'] for entry in asks)
    assert first == retry
    assert first['instruction'] == instruction
    expect(editor_tests.thread_exchanges(dialog)).to_have_count(0)
    expect(editor_tests.planner_log(dialog).locator('li')).to_have_count(2)
    chat = editor_tests.state(page, 'conv1', 'turn1')['editor']['state']['chat']
    assert [turn.get('submission_id') for turn in chat] == [first['submission_id']] * 2, chat
    expect(dialog.get_by_role('alert')).to_have_count(0)


@pytest.mark.parametrize('integrated_editor', ['luna-stale'], indirect=True)
def test_stale_minimal_is_visibly_adjusted_before_editing_and_running_web_search(integrated_editor):
    page, backend, requests, original = integrated_editor
    notice = re.compile(r'Minimal.*Low', re.IGNORECASE | re.DOTALL)
    # The plan card in the thread is kept small; the Review drawer carries the adjustment.
    page.get_by_role('button', name='Review the plan in the drawer').click()
    expect(page.get_by_role('complementary', name='Review drawer').get_by_text(notice).first).to_be_visible()
    assert original['reasoning_adjustments'][0]['effective_effort'] == 'low'
    assert backend.runs.read_item(original['run_id'], 'conv1')['seeds']['reasoning_effort'] == 'minimal'

    dialog = editor_tests.open_editor(page)
    task = 'Add a web search for the latest winery opening hours.'
    revised = backend_tests.revised_plan(task, searches=0)
    revised['steps'].insert(0, {
        'step_id': 'web', 'capability_id': 'web_search', 'title': 'Search current opening hours',
        'arguments': {'query': task},
    })
    # A gather step's results are bound to the step that reads them (a plan whose gathered
    # results nothing reads is refused), and the answer is then written from those sources.
    revised['steps'][-1]['inputs'] = {'findings': {
        'binding': {
            'version': 'orchestration-input-binding-v1',
            'step_id': 'web', 'output_name': 'prepared', 'existing_result': None,
        },
        'allow_partial': False,
    }}
    revised['steps'][-1]['arguments']['knowledge_basis'] = 'sources'
    backend.edit_responses.append(revised)
    editor_tests.ask(page, task)
    editor_tests.wait_revision(page, 1, 'conv1', 'turn1')
    current = editor_tests.state(page, 'conv1', 'turn1')
    assert current['plan']['inputs']['required_capabilities'] == []
    assert current['plan']['inputs']['web'] is True
    expect(dialog.get_by_text(notice).first).to_be_visible()

    # Once the run has saved its answer, the chat reads the conversation's messages again.
    with page.expect_response(lambda response: urlsplit(response.url).path == '/api/get_messages'):
        dialog.get_by_role('button', name='Run saved revision').click()
        expect(dialog).to_have_count(0)
    saved = backend.runs.read_item(current['plan']['run_id'], 'conv1')
    # The thread now shows what was read: the conversation's saved messages, this turn included.
    shown = [row['id'] for row in saved_messages(backend, 'conv1')]
    assert {saved['user_message_id'], saved['assistant_message_id']} <= set(shown), shown
    page.wait_for_function(
        """(ids) => window.OrchHarness.stores.chat.useChatStore.getState().messages
            .map((message) => message.id).join() === ids.join()""",
        arg=shown,
    )
    assert saved['status'] == 'completed'
    assert backend.web_queries == [task]
    assert all(call['model'] == 'gpt-5.6-luna' for call in backend.provider_attempts)
    assert all(call['reasoning_effort'] == 'low' for call in backend.provider_attempts)
    assert 'Web evidence: opening hours' in json.dumps(backend.model.calls[-1]['messages'])
    assistant = next(row for row in backend.messages.items.values() if row['id'] == saved['assistant_message_id'])
    assert assistant['metadata']['reasoning_effort'] == 'low'
    assert assistant['metadata']['requested_reasoning_effort'] == 'minimal'
    assert {item['stage'] for item in assistant['metadata']['reasoning_adjustments']} == {'planner', 'answer'}
    assert len([entry for entry in requests if entry['path'] == '/api/v2/orchestration/run']) == 1
