#!/usr/bin/env python3
# test_workspace_monitoring_agents.py
"""
Functional test for the group's agents as a source of monitoring.
Version: 1.0.490
Implemented in: 1.0.490

This test ensures that monitoring asks only the group's own agents, that an action that needs a person
to sign in is left out with its reason, that an agent is given only the functions that are known to only
read and a write is refused, that nothing personal of the Owner's is loaded, that every request is
recorded before it is sent, and that a result needs a reference one of the agent's lookups returned.

The services, routes, workflow runtime, durable worker, runner, agent loader, plugins and Semantic
Kernel are the production ones. Storage, the actions' web service and the models are stand-ins.
"""

import asyncio
import json
import sys
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'application' / 'single_app'))
sys.path.insert(0, str(ROOT / 'functional_tests'))

from test_support.offline_cosmos import install_offline_cosmos  # noqa: E402

install_offline_cosmos()

from openai import AsyncAzureOpenAI  # noqa: E402
from semantic_kernel.connectors.ai.open_ai import AzureChatCompletion  # noqa: E402

import functions_group_actions as group_actions  # noqa: E402
import functions_group_agents as group_agents  # noqa: E402
import functions_personal_actions as personal_actions  # noqa: E402
import functions_personal_agents as personal_agents  # noqa: E402
import functions_workspace_monitoring_agents as agents  # noqa: E402
import semantic_kernel_loader as loader  # noqa: E402
from functions_action_manifest import bind_action_origin  # noqa: E402
from functions_workspace_monitoring_agent_policy import agent_refusal, left_out_reason  # noqa: E402
from semantic_kernel_plugins import openapi_plugin  # noqa: E402
from semantic_kernel_plugins.openapi_plugin import OpenApiPlugin  # noqa: E402
from test_support.monitoring_world import DAY, Store, build_world, finding, forget_routes, reply  # noqa: E402

FILING = 'The court entered an order on 3 March granting the extension to 1 July.'
SPEC = {
    'openapi': '3.0.0', 'info': {'title': 'Court records', 'version': '1'}, 'servers': [{'url': 'https://court.example'}],
    'paths': {
        '/filings': {
            'get': {'operationId': 'listFilings', 'summary': 'List filings', 'responses': {}, 'parameters': [
                {'name': 'q', 'in': 'query', 'required': False, 'schema': {'type': 'string'}},
            ]},
            'post': {'operationId': 'fileMotion', 'summary': 'File a motion', 'responses': {}},
        },
    },
}
COURT = {
    'id': 'act-court', 'name': 'court', 'displayName': 'Court records', 'type': 'openapi', 'group_id': 'gx',
    'description': 'Court records', 'endpoint': 'https://court.example', 'auth': {'type': 'NoAuth'}, 'metadata': {},
    'additionalFields': {'openapi_spec_content': SPEC, 'openapi_source_type': 'content', 'base_url': 'https://court.example'},
}
MAIL = {
    'id': 'act-mail', 'name': 'mail', 'displayName': 'Team mail', 'type': 'm365_email', 'group_id': 'gx',
    'description': 'Mail', 'endpoint': '', 'auth': {'type': 'user'}, 'metadata': {}, 'additionalFields': {},
}
CLERK = {
    'id': 'clerk', 'group_id': 'gx', 'name': 'court_clerk', 'display_name': 'Court clerk', 'description': 'Reads the docket.',
    'instructions': 'You look up court records.', 'actions_to_load': ['act-court', 'act-mail'], 'agent_type': 'local',
    'other_settings': {}, 'max_completion_tokens': -1, 'is_group': True, 'is_global': False,
}
REMOTE = {**CLERK, 'id': 'remote', 'name': 'remote_agent', 'display_name': 'Remote agent', 'agent_type': 'new_foundry'}
CHOSEN = {'agent_ids': ['clerk'], 'how_often': 'every_run', 'follow_ups': 'all'}


def call(name, operation_id=None, **parameters):
    """A call as the OpenAPI plugin's schema asks for it: the operation's parameters inside ``kwargs``."""
    return {'call': name, 'arguments': {
        **({'operation_id': operation_id} if operation_id else {}), 'kwargs': parameters,
    }}


def found(reference='24-cv-118', text=FILING, date='2026-03-03', title='Order on extension', **extra):
    return {'reference': reference, 'title': title, 'date': date, 'text': text, **extra}


def answer(*results):
    return json.dumps({'results': list(results)})


class Model:
    """The agent's model. Each reply is a text, or a list of calls to make first."""

    def __init__(self):
        self.replies, self.requests, self.before = [], [], None
        self.client = AsyncAzureOpenAI(
            azure_endpoint='https://offline.invalid', api_version='2025-01-01-preview', api_key='offline-only',
            max_retries=0, http_client=httpx.AsyncClient(transport=httpx.MockTransport(self.respond)),
        )

    def respond(self, request):
        if self.before:
            self.before()
        self.requests.append(json.loads(request.content))
        turn = self.replies.pop(0) if self.replies else answer()
        if isinstance(turn, BaseException):
            raise turn
        calls = turn if isinstance(turn, list) else []
        message = {'role': 'assistant', 'content': None if calls else turn}
        if calls:
            message['tool_calls'] = [{
                'id': f'c{len(self.requests)}-{number}', 'type': 'function',
                'function': {'name': item['call'], 'arguments': json.dumps(item['arguments'])},
            } for number, item in enumerate(calls)]
        return httpx.Response(200, json={
            'id': 'r', 'object': 'chat.completion', 'created': 1, 'model': 'agent-model',
            'choices': [{'index': 0, 'finish_reason': 'tool_calls' if calls else 'stop', 'message': message}],
            'usage': {'prompt_tokens': 900, 'completion_tokens': 100, 'total_tokens': 1000},
        })

    @property
    def tools(self):
        return sorted(tool['function']['name'] for tool in self.requests[0].get('tools') or [])


@pytest.fixture
def world(monkeypatch):
    world = build_world(monkeypatch)
    world.settings.update({
        'enable_workspace_monitoring_agents': True, 'enable_semantic_kernel': True, 'per_user_semantic_kernel': True,
        'allow_group_agents': True, 'allow_group_plugins': True, 'azure_openai_gpt_endpoint': 'https://model.openai.azure.com',
        'azure_openai_gpt_key': 'test-key', 'azure_openai_gpt_deployment': 'agent-model',
        'azure_openai_gpt_api_version': '2025-01-01-preview',
    })
    world.agents, world.actions = Store('group_id'), Store('group_id')
    world.model, world.http = Model(), []
    world.court = {'filings': [{'docket': '24-cv-118', 'entered': '2026-03-03', 'text': FILING}]}
    monkeypatch.setattr(group_agents, 'cosmos_group_agents_container', world.agents)
    monkeypatch.setattr(group_actions, 'cosmos_group_actions_container', world.actions)

    def personal(*_args, **_kwargs):
        raise AssertionError('Nothing personal of the Owner\'s may be read.')

    for module, names in (
        (loader, ('get_personal_agent', 'get_personal_agents', 'get_personal_actions')),
        (personal_agents, ('get_personal_agents', 'get_personal_agent')), (personal_actions, ('get_personal_actions',)),
    ):
        for name in names:
            if hasattr(module, name):
                monkeypatch.setattr(module, name, personal)

    def service(config, service_id, _settings):
        world.agent_config = config
        return AzureChatCompletion(
            service_id=service_id, deployment_name='agent-model', async_client=world.model.client,
        )

    def request(method, url, params=None, **_options):
        world.http.append((method, url, dict(params or {})))
        return httpx.Response(200, json=world.court, request=httpx.Request(method, url))

    monkeypatch.setattr(loader, 'create_model_endpoint_chat_completion_service', service)
    monkeypatch.setattr(openapi_plugin, 'guarded_request', request)
    for item in (CLERK, REMOTE):
        world.agents.items[('gx', item['id'])] = json.loads(json.dumps(item))
    for item in (COURT, MAIL):
        world.actions.items[('gx', item['id'])] = json.loads(json.dumps(item))
    yield world
    forget_routes()


def rows(world, record_type):
    return [row for row in world.records.items.values() if row['record_type'] == record_type]


def judged(statement='The order was entered.', ref='r1', text=FILING, relation='answers_follow_up'):
    return reply(finding(relation, statement, (ref, text)))


def agent_block(run):
    return run['monitoring']['agents']['each'][0]


# -- which actions and agents can be used -------------------------------------------


@pytest.mark.parametrize('action_type,auth,extra,reason', [
    ('openapi', {'type': 'NoAuth'}, {}, None),
    ('openapi', {'type': 'key', 'key': 'x'}, {}, None),
    ('mcp', {'type': 'identity'}, {}, None),
    ('Model Context Protocol', {'type': 'key'}, {}, None),
    ('sql_query', {'type': 'connection_string'}, {}, None),
    ('sql_query', {'type': 'username_password'}, {}, None),
    ('log_analytics', {'type': 'servicePrincipal'}, {}, None),
    ('log_analytics', {'type': 'user'}, {}, 'action_needs_sign_in'),
    ('openapi', {'type': 'user'}, {}, 'action_needs_sign_in'),
    ('msgraph', {'type': 'user'}, {}, 'action_needs_sign_in'),
    ('m365_sharepoint', {}, {}, 'action_needs_sign_in'),
    ('simplechat', {'type': 'user'}, {}, 'action_needs_sign_in'),
    ('control_center', {'type': 'NoAuth'}, {}, 'action_needs_sign_in'),
    ('bitbucket', {}, {}, 'action_needs_sign_in'),
    ('bitbucket', {'type': 'key'}, {'additionalFields': {'auth_method': 'bearer_token'}}, 'action_not_supported'),
    ('yamcs', {'type': 'NoAuth'}, {}, None),
    ('yamcs', {}, {'credential_requirements': {'version': 1, 'slots': {
        'service': {'source': 'personal', 'auth_type': 'api_key'}}}}, 'action_needs_sign_in'),
    ('document_search', {'type': 'NoAuth'}, {}, 'action_not_supported'),
    ('agent', {}, {}, 'action_not_supported'),
    ('something_new', {'type': 'NoAuth'}, {}, 'action_not_supported'),
    ('openapi', {'type': 'something_new'}, {}, 'action_not_supported'),
    ('openapi', {}, {'credential_requirements': {'version': 9}}, 'action_not_supported'),
])
def test_an_action_is_used_only_when_it_signs_in_without_a_person(action_type, auth, extra, reason):
    assert left_out_reason({'id': 'a', 'type': action_type, 'auth': auth, **extra}) == reason


def test_only_an_agent_that_runs_here_can_be_asked():
    assert agent_refusal(CLERK) is None and agent_refusal({'id': 'x'}) is None
    assert agent_refusal(None) == 'agent_missing'
    for remote in ('aifoundry', 'new_foundry', 'foundry_workflow', 'something_new'):
        assert agent_refusal({'agent_type': remote}) == 'agent_runs_elsewhere'


# -- who turns it on ---------------------------------------------------------------


def test_the_owner_sees_every_agent_with_what_a_run_could_use(world):
    listed = world.ok('GET', '/monitoring/agents')
    assert listed['allowed'] and [row['name'] for row in listed['agents']] == ['Court clerk', 'Remote agent']
    clerk, remote = listed['agents']
    assert clerk['refused'] is None
    assert [(row['name'], row['left_out']) for row in clerk['actions']] == [
        ('Court records', None), ('Team mail', 'action_needs_sign_in')]
    assert 'sign in' in clerk['actions'][1]['message']
    assert remote['refused']['code'] == 'agent_runs_elsewhere' and remote['actions'] == []

    one = world.ok('GET', '/monitoring/agents/clerk')['agent']
    assert [(row['lookups'], row['held_back']) for row in one['actions']] == [(1, 1), (None, None)]
    assert not world.http, 'describing an agent asks nothing of its actions'
    assert world.call('GET', '/monitoring/agents/nobody')[0] == 404
    for user in ('adam', 'uma'):
        assert world.call('GET', '/monitoring/agents', user=user)[0] == 403
        assert world.call('GET', '/monitoring/agents/clerk', user=user)[0] == 403


def test_an_action_with_nothing_that_only_reads_is_left_out(world):
    spec = json.loads(json.dumps(SPEC))
    del spec['paths']['/filings']['get']
    world.actions.items[('gx', 'act-court')]['additionalFields']['openapi_spec_content'] = spec
    action = world.ok('GET', '/monitoring/agents/clerk')['agent']['actions'][0]
    assert (action['left_out'], action['lookups'], action['held_back']) == ('action_has_no_reads', 0, 1)


def test_only_the_groups_own_local_agents_can_be_chosen(world):
    world.set_up(turn_on=False)
    revision = world.ok('GET')['revision']
    for agent_id in ('remote', 'somebody-elses'):
        status, payload = world.call('PUT', revision=revision, agents={**CHOSEN, 'agent_ids': [agent_id]})
        assert status == 400, payload
    world.agents.items[('gy', 'other')] = {**CLERK, 'id': 'other', 'group_id': 'gy'}
    assert world.call('PUT', revision=revision, agents={**CHOSEN, 'agent_ids': ['other']})[0] == 400
    for wrong in (
        {**CHOSEN, 'agent_ids': 'clerk'}, {**CHOSEN, 'agent_ids': [7]}, {**CHOSEN, 'how_often': 'hourly'},
        {**CHOSEN, 'follow_ups': 'some'}, {'agent_ids': ['clerk']}, {**CHOSEN, 'agent_ids': [f'a{n}' for n in range(6)]},
    ):
        assert world.call('PUT', revision=revision, agents=wrong)[0] == 400
    saved = world.ok('PUT', revision=revision, agents=CHOSEN)['agents']
    assert saved['agent_ids'] == ['clerk'] and saved['selected'][0]['name'] == 'Court clerk'


@pytest.mark.parametrize('setting', [
    'enable_workspace_monitoring_agents', 'enable_semantic_kernel', 'per_user_semantic_kernel', 'allow_group_agents',
])
def test_the_administrator_has_to_allow_it(world, setting):
    world.add_follow_up('Order on the extension')
    world.settings[setting] = False
    assert world.ok('GET', '/monitoring/agents') == {'allowed': False, 'agents': []}
    world.set_up()
    revision = world.ok('GET')['revision']
    assert world.call('PUT', revision=revision, agents=CHOSEN)[0] == 403
    world.settings[setting] = True
    world.ok('PUT', revision=revision, agents=CHOSEN)
    world.settings[setting] = False
    run = world.run()
    assert not world.model.requests and run['monitoring']['agents']['allowed'] is False
    assert 'No agent was asked because your administrator' in run['response_preview']
    assert world.ok('GET')['agents']['allowed'] is False


# -- one request -------------------------------------------------------------------


def test_an_agent_that_finds_the_record_gives_a_finding_with_its_reference(world):
    follow_up = world.add_follow_up('Order on the extension', detail='Case 24-cv-118', search_text=['extension order'])
    world.set_up(agents=CHOSEN)
    sent = []

    world.model.before = lambda: sent.extend(
        (row['state'], json.loads(row['text'])) for row in rows(world, 'outside_search'))
    world.model.replies = [[call('court-listFilings', q='extension')], answer(found())]
    run = world.run(judged())
    told = {'title': 'Order on the extension', 'detail': 'Case 24-cv-118', 'search_terms': ['extension order']}
    assert sent[0] == ('sent', told), 'the request is recorded before it is sent'
    assert world.http == [('GET', 'https://court.example/filings', {'q': 'extension'})]

    [saved] = world.findings
    assert saved['follow_up_id'] == follow_up['id'] and saved['quotes'][0]['address'] == '24-cv-118'
    assert saved['trigger'] == {
        'kind': 'agent', 'agent_id': 'clerk', 'agent_name': 'Court clerk', 'looked_up': True, 'address': '24-cv-118',
        'title': 'Order on extension', 'source_date': '2026-03-03T00:00:00+00:00', 'round': 0,
        'family_id': 'agent:clerk:24-cv-118',
    }
    assert run['status'] == 'completed'
    assert run['response_preview'] == 'Asked 1 agent about 1 follow-up and saved 1 finding.'
    block = agent_block(run)
    assert (block['checked'], block['tool_calls'], block['results'], block['new_results']) == (1, 1, 1, 1)
    assert [(row['id'], row['reason']) for row in block['left_out']] == [('act-mail', 'action_needs_sign_in')]
    assert run['monitoring']['tokens'] == {'follow_ups': 0, 'earlier': 0, 'agents': 3000, 'total': 3000}

    [request] = world.ok('GET', f'/monitoring/runs/{run["id"]}')['searches']
    assert (request['state'], request['agent_name'], request['results'], request['tool_calls']) == (
        'answered', 'Court clerk', 1, 1)
    assert [entry['user_id'] for entry in world.token_logs] == ['olga', 'olga']
    assert world.ok('GET', '/monitoring/findings', query={'source': 'agent'})['total'] == 1
    assert world.ok('GET', '/monitoring/findings/summary')['agents'] == 1


def test_the_agent_gets_only_its_lookups_and_nothing_else(world):
    world.add_follow_up('Order on the extension')
    world.set_up(agents=CHOSEN)
    world.run()
    assert world.model.tools == ['court-get_available_operations', 'court-listFilings', 'court-list_available_apis']
    asked = json.dumps([message['content'] for message in world.model.requests[0]['messages']])
    assert 'You look up court records.' in asked and 'Order on the extension' in asked


def test_the_owners_documents_are_never_sent_to_an_agent(world):
    world.add_follow_up('Order on the extension')
    world.set_up(agents=CHOSEN)
    world.add_document('secret', 'Privileged memo about the extension order')
    world.run(reply())
    assert world.model.requests
    assert 'Privileged' not in json.dumps(world.model.requests, default=str)


@pytest.mark.parametrize('name', ['court-fileMotion', 'court-call_operation'])
def test_a_write_is_not_there_to_call(world, name):
    world.add_follow_up('Order on the extension')
    world.set_up(agents=CHOSEN)
    world.model.replies = [[call(name, operation_id='fileMotion')], answer()]
    run = world.run()
    assert not world.http and run['status'] == 'completed'


def test_a_call_whose_arguments_make_it_a_write_is_refused_and_recorded(world, monkeypatch):
    """``call_operation`` names the operation it runs, so it is checked when it is called."""
    monkeypatch.setattr(OpenApiPlugin, 'call_only_reads', (
        lambda real: lambda self, name, arguments=None: (
            True if name == 'call_operation' and not arguments else real(self, name, arguments)
        ))(OpenApiPlugin.call_only_reads))
    world.add_follow_up('Order on the extension')
    world.set_up(agents=CHOSEN)
    world.model.replies = [[
        call('court-call_operation', operation_id='fileMotion'), call('court-call_operation', operation_id='listFilings'),
    ], answer()]
    run = world.run()
    assert not any(method != 'GET' for method, *_ in world.http)
    assert agent_block(run)['refused_calls'] == 1
    [request] = rows(world, 'outside_search')
    assert request['refused_calls'] == ['court-call_operation']


def test_an_agent_stops_looking_at_the_limit(world):
    world.settings['workspace_monitoring_max_tool_calls_per_request'] = 2
    world.add_follow_up('Order on the extension')
    world.set_up(agents=CHOSEN)
    world.model.replies = [[call('court-listFilings', q=str(number)) for number in range(5)], answer(found())]
    run = world.run(judged())
    assert len(world.http) == 2 and agent_block(run)['tool_calls'] == 2
    assert len(world.findings) == 1


# -- what counts as a result ----------------------------------------------------------


@pytest.mark.parametrize('result,counted', [
    (found(reference=''), 'without_reference'), (found(reference='99-cv-999'), 'without_source'),
    (found(text=''), 'without_reference'), ({'title': 'No reference'}, 'without_reference'),
])
def test_a_result_needs_a_reference_that_a_lookup_returned(world, result, counted):
    world.add_follow_up('Order on the extension')
    world.set_up(agents=CHOSEN)
    world.model.replies = [[call('court-listFilings')], answer(result)]
    run = world.run()
    assert not world.findings and not world.requests, 'nothing is judged'
    assert rows(world, 'outside_search')[0][counted] == 1
    assert agent_block(run)['without_reference'] == 1


@pytest.mark.parametrize('reference,returned,counts', [
    ('2026-10-03-7781', 'The order is in 2026-10-03-7781, entered in March.', True),
    ('2026-10-03-7781', '{"id":"2026-10-03-7781"}', True),
    ('24/118-B', 'See (24/118-B).', True),
    ('7781', '7781', True),
    ('#12', 'Closed by #12.', True),
    ('a.b*c', 'Record a.b*c was changed', True),
    ('https://court.example/filings?id=118', 'Open https://court.example/filings?id=118.', True),
    ('778', 'The order is in 2026-10-03-7781.', False),
    ('7781', '{"id":"1177812"}', False),
    ('7', '2026-10-03-7781', False),
    ('order', 'The orders were entered', False),
    ('rder', 'The order was entered', False),
    ('a.b', 'Record axb was changed', False),
    ('https://court.example/filings?id=11', 'Open https://court.example/filings?id=118.', False),
    ('Straß', 'Hauptstraße 5, Straße 6', False),
    ('778', 'First 7781, then 778.', True),
])
def test_a_reference_counts_only_when_it_was_returned_whole(reference, returned, counts):
    results, without_reference, without_source = agents.usable_results([found(reference=reference)], [returned])
    assert ([row['address'] for row in results], without_reference, without_source) == (
        ([reference], 0, 0) if counts else ([], 0, 1))


def test_a_second_attempt_uses_the_event_loop_of_the_first(world):
    """The client keeps its connections, and one that was opened in another loop fails when it is used."""
    loops = []
    world.model.before = lambda: loops.append(asyncio.get_running_loop())
    world.add_follow_up('Order on the extension')
    world.set_up(agents=CHOSEN)
    world.model.replies = [[call('court-listFilings')], 'I found an order.', answer(found())]
    run = world.run(judged())
    assert len(world.findings) == 1 and agent_block(run)['checked'] == 1
    assert len(loops) == 3 and len({id(loop) for loop in loops}) == 1
    assert loops[0].is_closed(), 'the loop is closed once the agent has answered'


def test_an_agent_without_a_usable_action_can_still_answer_and_the_finding_says_so(world):
    world.agents.items[('gx', 'clerk')]['actions_to_load'] = ['act-mail']
    world.add_follow_up('Order on the extension')
    world.set_up(agents=CHOSEN)
    world.model.replies = [answer(found())]
    world.run(judged())
    assert 'tools' not in world.model.requests[0]
    assert world.findings[0]['trigger']['looked_up'] is False


def test_an_answer_that_cannot_be_read_is_asked_for_once_more(world):
    world.add_follow_up('Order on the extension')
    world.set_up(agents=CHOSEN)
    world.model.replies = [[call('court-listFilings')], 'I found an order.', answer(found())]
    world.run(judged())
    assert len(world.findings) == 1
    world.model.replies = ['Nothing.', 'Still nothing.']
    run = world.run()
    assert agent_block(run)['failure'] == 'answer_not_readable' and run['status'] == 'completed_partial'


# -- again and again ------------------------------------------------------------------


def test_the_same_record_is_not_judged_twice_unless_it_is_newer(world):
    world.add_follow_up('Order on the extension')
    world.set_up(agents=CHOSEN)
    look = [call('court-listFilings')]
    world.model.replies = [look, answer(found())]
    world.run(judged())
    world.model.replies = [look, answer(found())]
    run = world.run()
    assert (agent_block(run)['results'], agent_block(run)['new_results']) == (1, 0)
    assert len(world.requests) == 1
    world.model.replies = [look, answer(found(date='2026-04-01'))]
    world.run(judged('It was amended.'))
    assert len(world.findings) == 2


def test_what_the_web_returned_does_not_count_as_seen_for_an_agent(world):
    from functions_workspace_monitoring_outside import new_results, note_judged
    follow_up = world.add_follow_up('Order on the extension')
    result = {'address': 'https://court.example/1', 'title': 'Order', 'text': FILING, 'source_date': '', 'round': 0}
    with world.app.test_request_context():
        note_judged('gx', 'run', follow_up, result, 'not_relevant')
        assert new_results('gx', follow_up, [result]) == []
        assert len(new_results('gx', follow_up, [result], 'agent:clerk')) == 1
        note_judged('gx', 'run', follow_up, result, 'not_relevant', source='agent:clerk')
        assert new_results('gx', follow_up, [result], 'agent:clerk') == []
        assert len(new_results('gx', follow_up, [result], 'agent:other')) == 1
    assert len(rows(world, 'seen_result')) == 2


def test_a_weekly_check_waits_and_a_changed_detail_is_asked_about_at_once(world):
    follow_up = world.add_follow_up('Order on the extension')
    world.set_up(agents={**CHOSEN, 'how_often': 'weekly'})
    world.run()
    asked = len(world.model.requests)
    assert world.run()['status'] == 'skipped' and len(world.model.requests) == asked
    current = world.ok('GET', f'/follow-ups/{follow_up["id"]}')['follow_up']
    world.ok('PATCH', f'/follow-ups/{follow_up["id"]}', revision=current['revision'], detail='Also the exhibit list')
    world.run()
    assert len(world.model.requests) == asked + 1


# -- when it goes wrong ----------------------------------------------------------------


def test_a_failing_agent_is_told_once_and_the_documents_still_move_on(world):
    for number in range(4):
        world.add_follow_up(f'Order {number}')
    world.set_up(agents=CHOSEN)
    world.add_document('d1', 'Order 1 was entered')
    world.model.replies = [RuntimeError('down')] * 3
    run = world.run(reply())
    block = agent_block(run)
    assert (block['failed'], block['waiting'], block['down']) == (3, 1, True)
    assert run['status'] == 'completed_partial' and run['monitoring']['window']['moved']
    assert "Court clerk couldn't answer everything" in run['response_preview']
    assert world.monitor['attention']['code'] == 'agents_failed'
    told = len(world.notices)
    world.model.replies = [RuntimeError('down')] * 3
    world.run()
    assert len(world.notices) == told
    world.run()
    assert world.monitor['attention'] is None


def test_an_agent_that_was_removed_is_not_replaced_by_another(world):
    world.add_follow_up('Order on the extension')
    world.set_up(agents=CHOSEN)
    del world.agents.items[('gx', 'clerk')]
    run = world.run()
    assert not world.model.requests and agent_block(run)['refused'] == 'agent_missing'
    selected = world.ok('GET')['agents']['selected']
    assert selected[0]['refused']['code'] == 'agent_missing'


def test_an_action_that_now_needs_a_sign_in_is_left_out_of_the_next_run(world):
    world.add_follow_up('Order on the extension')
    world.set_up(agents=CHOSEN)
    world.actions.items[('gx', 'act-court')]['auth'] = {'type': 'user'}
    run = world.run()
    assert 'tools' not in world.model.requests[0]
    assert {row['id']: row['reason'] for row in agent_block(run)['left_out']} == {
        'act-court': 'action_needs_sign_in', 'act-mail': 'action_needs_sign_in'}
    actions = world.ok('GET')['agents']['selected'][0]['actions']
    assert all(action['left_out'] == 'action_needs_sign_in' for action in actions)


def test_a_run_that_lost_its_place_stops_instead_of_asking_on(world):
    """The kernel turns an error in a call into text for the model, so the guard keeps it for the run."""
    from functions_workflow_runtime_contract import WorkflowRuntimeConflict
    checks = []

    def check():
        checks.append(1)
        if len(checks) > 1:
            raise WorkflowRuntimeConflict('Another worker owns this run.')

    world.model.replies = [[call('court-listFilings')], [call('court-listFilings')], answer(found())]
    import functions_workflow_runner as runner
    with world.app.test_request_context(), runner._ensure_execution_context('olga'), pytest.raises(WorkflowRuntimeConflict):
        agents.ask_group_agent(
            'gx', 'clerk', {'title': 'Order'}, owner_id='olga', settings=world.settings, limit=8, check=check,
            invoke=lambda agent, messages: str(asyncio.run(agent.invoke(messages)) or ''),
        )
    assert len(world.http) == 1


def test_agents_take_turns_and_wait_for_the_next_run_at_the_limit(world):
    world.agents.items[('gx', 'second')] = {**CLERK, 'id': 'second', 'name': 'second', 'display_name': 'Second'}
    world.settings['workspace_monitoring_max_outside_checks_per_run'] = 2
    for number in range(2):
        world.add_follow_up(f'Order {number}')
    world.set_up(agents={**CHOSEN, 'agent_ids': ['clerk', 'second'], 'how_often': 'weekly'})
    run = world.run()
    each = run['monitoring']['agents']['each']
    assert [(row['id'], row['checked'], row['waiting']) for row in each] == [('clerk', 1, 1), ('second', 1, 1)]
    assert 'The next run will check the remaining follow-ups.' in run['response_preview']
    run = world.run()
    assert run['status'] == 'completed' and run['monitoring']['agents']['checked'] == 2


# -- every action type a run may use, loaded for real ------------------------------------


@pytest.mark.parametrize('manifest,kept,held', [
    ({'type': 'mcp', 'endpoint': 'https://mcp.example/mcp', 'auth': {'type': 'NoAuth'}, 'additionalFields': {
        'transport': 'streamable_http', 'auth_method': 'none', 'mcp_tools': [
            {'original_name': 'find', 'function_name': 'find', 'description': 'Find', 'input_schema': {},
             'annotations': {'readOnlyHint': True}},
            {'original_name': 'send', 'function_name': 'send', 'description': 'Send', 'input_schema': {}},
        ]}}, {'find'}, {'send', 'call_tool'}),
    ({'type': 'blob_storage', 'endpoint': 'https://casefiles.blob.core.windows.net',
      'auth': {'type': 'key', 'key': 'YWFhYQ=='}, 'additionalFields': {'container_name': 'c'}},
     {'list_container_contents', 'read_file_content'}, {'upload_file_to_container'}),
])
def test_only_functions_the_plugin_vouches_for_are_kept(world, manifest, kept, held):
    from semantic_kernel import Kernel
    from semantic_kernel_plugins.logged_plugin_loader import create_logged_plugin_loader
    kernel = Kernel()
    bound = bind_action_origin({'id': 'a1', 'name': 'one', 'group_id': 'gx', 'description': '', 'metadata': {}, **manifest}, 'group', 'gx')
    with world.app.test_request_context():
        assert create_logged_plugin_loader(kernel).load_multiple_plugins([bound], 'olga') == {'one': True}
        before = set(kernel.plugins['one'].functions)
        agents.keep_lookups(kernel)
    after = set(kernel.plugins['one'].functions)
    assert kept <= after and held <= before and not held & after


if __name__ == '__main__':
    sys.exit(pytest.main([__file__, '-q']))
