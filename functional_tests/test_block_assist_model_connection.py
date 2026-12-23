#!/usr/bin/env python3
# test_block_assist_model_connection.py
"""
Functional test for Ask AI on diagrams and charts using the conversation's model connection.
Version: 1.0.47
Implemented in: 1.0.47

This test ensures that a diagram or chart edit binds its model through chat's own resolver for the
reader who asks (the model their request names, or the default when it names none), that the
request's length and temperature options come from the bound model's declared reasoning
capability and never from its name, and that a provider's refusal reaches the log record with its
HTTP status, its own error code, error type and rejected parameter, and the kind of model
connection, while the reader is told only that the block could not be updated.
A connection with explicit model routing is held to its route's capabilities, and the catalog
declares reasoning for the o-series and the gpt-4.1 family only where the publisher states it.

The personal and the shared route are the production handlers, extracted from their modules and
run with the real assist module, the real revision helpers and the real ``log_event``. Only the
model binding, Cosmos and authorization are replaced, and nothing touches the network. The
provider errors are the OpenAI SDK's own exception classes, built the way the SDK builds them.
"""

import ast
import copy
import json
import logging
import sys
import types
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from unittest.mock import patch

import httpx
import openai
from flask import Flask, jsonify, request

TEST_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(TEST_ROOT))

from test_support.app_stubs import APP_ROOT  # noqa: E402
from test_support.versioning import assert_app_version_at_least  # noqa: E402

if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

import functions_appinsights as telemetry  # noqa: E402
import functions_assist_submissions as submissions  # noqa: E402
import functions_block_revision_assist as assist  # noqa: E402
import functions_model_connection_requests as connection_requests  # noqa: E402
import functions_message_block_revisions as blocks  # noqa: E402


DIAGRAM_SOURCE = 'graph TD\n  A[Start] --> B[Finish]'
UPDATED_DIAGRAM = 'graph LR\n  A[Start] --> B[Finish]'
CHART_SOURCE = json.dumps({
    'version': 1, 'kind': 'bar', 'title': 'Sales',
    'data': {'labels': ['Q1', 'Q2'], 'datasets': [{'label': 'Sales', 'data': [3, 5]}]},
}, separators=(',', ':'))

# Text that must never leave the provider's error: not in the reply, not in the log record.
PRIVATE_PROVIDER_TEXT = 'PRIVATE_PROVIDER_TEXT_7d1c'
PROVIDER_HOST = 'models.example.invalid'

# The model fields a V2 chat request carries for a group connection.
GROUP_MODEL_FIELDS = {
    'model_deployment': 'chart-editor',
    'model_id': 'model-1',
    'model_endpoint_id': 'endpoint-1',
    'model_provider': 'aoai',
    'model_scope_type': 'group',
    'model_scope_id': 'group-7',
}


# ---------------------------------------------------------------------------
# Seams
# ---------------------------------------------------------------------------

class FakeCompletions:
    """Records every request and answers with one reply or raises one error."""

    def __init__(self, reply, error=None, finish_reason='stop'):
        self.calls = []
        self.reply = reply
        self.error = error
        self.finish_reason = finish_reason

    def create(self, **kwargs):
        self.calls.append(copy.deepcopy(kwargs))
        if self.error is not None:
            raise self.error
        message = types.SimpleNamespace(content=self.reply, refusal=None)
        choice = types.SimpleNamespace(message=message, finish_reason=self.finish_reason)
        return types.SimpleNamespace(choices=[choice])


class FakeBinding:
    """The attributes of an ``OrchestrationModel`` the assist reads, and its ``close``."""

    def __init__(self, deployment, capabilities=None, *, provider='aoai', source='request',
                 reply=UPDATED_DIAGRAM, error=None, finish_reason='stop'):
        self.deployment = deployment
        self.provider = provider
        self.source = source
        self.model_metadata = {'deploymentName': deployment}
        if capabilities is not None:
            self.model_metadata['capabilities'] = capabilities
        self.completions = FakeCompletions(reply, error, finish_reason)
        self.client = types.SimpleNamespace(chat=types.SimpleNamespace(completions=self.completions))
        self.closed = 0

    def close(self):
        self.closed += 1

    @property
    def sent(self):
        assert len(self.completions.calls) == 1, self.completions.calls
        return self.completions.calls[0]


@contextmanager
def bound_model(binding, requests=None):
    """Replace the model binding with ``binding``, recording who asked for which model."""
    original = assist.resolve_assist_model

    def resolve(settings, *, user_id, model_selection=None):
        if requests is not None:
            requests.append({'user_id': user_id, 'model_selection': copy.deepcopy(model_selection)})
        return binding

    assist.resolve_assist_model = resolve
    try:
        yield
    finally:
        assist.resolve_assist_model = original


@contextmanager
def chat_resolver(resolve):
    """Stand in for chat's resolver module, which the assist imports when it binds a model."""
    module = types.ModuleType('functions_orchestration_models')
    module.resolve_orchestration_model = resolve
    with patch.dict(sys.modules, {'functions_orchestration_models': module}):
        yield


def provider_error(status_code, error, error_class):
    """A provider refusal as the OpenAI SDK raises it, message text included."""
    body = {'error': {'message': f'Refused. {PRIVATE_PROVIDER_TEXT}', **error}}
    response = httpx.Response(
        status_code,
        request=httpx.Request('POST', f'https://{PROVIDER_HOST}/openai/v1/chat/completions'),
        json=body,
    )
    # The SDK passes the inner error object as the body and puts the whole reply in the message.
    return error_class(f'Error code: {status_code} - {body}', response=response, body=body['error'])


@contextmanager
def captured_log_records():
    """Run the real ``log_event`` into a logger this test reads."""
    logger = logging.getLogger('test.block_assist_model_connection')
    logger.propagate = False
    logger.setLevel(logging.DEBUG)
    records = []

    class Collect(logging.Handler):
        def emit(self, record):
            records.append(record)

    handler = Collect()
    logger.addHandler(handler)
    try:
        with patch.object(telemetry, 'get_appinsights_logger', lambda: logger), \
                patch.object(telemetry, '_load_logging_settings', lambda: {}):
            yield records
    finally:
        logger.removeHandler(handler)


def record_properties(record):
    return {key: value for key, value in vars(record).items() if key.startswith('sc_')}


# ---------------------------------------------------------------------------
# Extracted route handlers
# ---------------------------------------------------------------------------

@lru_cache(maxsize=None)
def _route_tree(file_name):
    return ast.parse(APP_ROOT.joinpath(file_name).read_text(encoding='utf-8-sig'))


def load_route_function(file_name, name, namespace):
    """Execute one production function, without its decorators, in a prepared namespace."""
    matches = [
        node for node in ast.walk(_route_tree(file_name))
        if isinstance(node, ast.FunctionDef) and node.name == name
    ]
    assert len(matches) == 1, f'Expected exactly one {name} in {file_name}, found {len(matches)}'
    node = copy.deepcopy(matches[0])
    node.decorator_list = []
    module = ast.fix_missing_locations(ast.Module(body=[node], type_ignores=[]))
    exec(compile(module, str(APP_ROOT / file_name), 'exec'), namespace)
    return namespace[name]



class SavedBlockError(Exception):
    """Stands in for functions_saved_blocks. None of these blocks is saved to a workspace."""


SAVED_BLOCK_NAMES = {
    'SavedBlockError': SavedBlockError,
    '_open_saved_block': lambda *args: None,
    '_open_collaboration_saved_block': lambda *args: None,
    'note_block_changed': lambda *args: None,
    'shown_block_revisions': lambda message, *args: blocks.read_block_revisions(message),
}


ROUTE_NAMES = {
    **SAVED_BLOCK_NAMES,
    'request': request,
    'jsonify': jsonify,
    'logging': logging,
    'log_event': telemetry.log_event,
    'get_settings': lambda: {},
    'debug_print': lambda *args, **kwargs: None,
    'make_json_serializable': lambda value: value,
    'build_json_error_response': lambda message='An unexpected error occurred': (
        jsonify({'error': message}), 500
    ),
    'BlockAssistError': assist.BlockAssistError,
    'assist_reader_message': assist.assist_reader_message,
    'normalize_instruction': assist.normalize_instruction,
    'read_model_selection': connection_requests.read_model_selection,
    'request_block_edit': assist.request_block_edit,
    'BLOCK_MAX_CHAT_CONTENT_LENGTH': blocks.MAX_CHAT_CONTENT_LENGTH,
    'BlockRevisionError': blocks.BlockRevisionError,
    'current_block_source': blocks.current_block_source,
    'read_block_chat': blocks.read_block_chat,
    'read_block_entry': blocks.read_block_entry,
    'read_block_revisions': blocks.read_block_revisions,
    'validate_block_index': blocks.validate_block_index,
    'validate_block_kind': blocks.validate_block_kind,
    'validate_source_hash': blocks.validate_source_hash,
    'SUBMISSION_CONFLICT': submissions.SUBMISSION_CONFLICT,
    'SUBMISSION_CONFLICT_CODE': submissions.SUBMISSION_CONFLICT_CODE,
    'SUBMISSION_CONFLICT_MESSAGE': submissions.SUBMISSION_CONFLICT_MESSAGE,
    'SUBMISSION_REPLAY': submissions.SUBMISSION_REPLAY,
    'SubmissionIdError': submissions.SubmissionIdError,
    'classify_submission': submissions.classify_submission,
    'normalize_submission_id': submissions.normalize_submission_id,
}


def stored_message():
    return {
        'id': 'message-1', 'conversation_id': 'conversation-1', 'role': 'assistant',
        'content': f'```mermaid\n{DIAGRAM_SOURCE}\n```', 'metadata': {},
    }


def personal_handler():
    namespace = {
        **ROUTE_NAMES,
        'get_current_user_id': lambda: 'user-1',
        '_load_block_revision_message': lambda user_id, conversation_id, message_id: (
            stored_message(), None
        ),
        '_find_originating_user_request': lambda conversation_id, message_doc: 'chart our sales',
    }
    return load_route_function('route_backend_chats.py', 'assist_message_block_revision_api', namespace)


def shared_handler():
    namespace = {
        **ROUTE_NAMES,
        '_require_collaboration_feature_enabled': lambda: None,
        '_get_current_collaboration_user': lambda: {'user_id': 'user-2', 'display_name': 'Participant'},
        '_load_collaboration_block_revision_message': lambda user_id, conversation_id, message_id: (
            stored_message()
        ),
        '_find_collaboration_originating_request': lambda conversation_id, message_doc: '',
        'CosmosResourceNotFoundError': LookupError,
    }
    return load_route_function(
        'route_backend_collaboration.py', 'assist_collaboration_block_revision_api', namespace,
    )


def call(handler, body, *args):
    app = Flask(__name__)
    with app.test_request_context(json=body):
        result = handler(*args)
        response, status = result if isinstance(result, tuple) else (result, result.status_code)
        return status, response.get_json()


def edit_body(block_kind, source, **extra):
    return {
        'conversation_id': 'conversation-1',
        'block_kind': block_kind,
        'block_index': 0,
        'source_hash': blocks.fingerprint_source(source),
        'original_source': source,
        'instruction': 'Make it horizontal.',
        **extra,
    }


# ---------------------------------------------------------------------------
# Request options come from declared capabilities
# ---------------------------------------------------------------------------

def test_a_model_that_declares_reasoning_gets_a_completion_budget_and_no_temperature():
    """Declared reasoning chooses the options, even under a name a name rule would misread."""
    print('Testing a declared reasoning model...')
    binding = FakeBinding('gpt-4o', {'reasoning': True})
    with bound_model(binding):
        result = assist.request_block_edit({}, DIAGRAM_SOURCE, 'Make it horizontal.', user_id='user-1')

    sent = binding.sent
    assert sent['model'] == 'gpt-4o'
    assert sent['max_completion_tokens'] == assist.ASSIST_REASONING_COMPLETION_BUDGET
    assert 'max_tokens' not in sent, 'a reasoning model rejects max_tokens'
    assert 'temperature' not in sent, 'a reasoning model accepts only its default temperature'
    assert 'reasoning_effort' not in sent, 'the model keeps its own default effort'
    assert result['source'] == UPDATED_DIAGRAM
    assert binding.closed == 1
    print('Declared reasoning test passed!')


def test_a_model_that_declares_no_reasoning_gets_a_reply_budget_and_a_low_temperature():
    """A declared non-reasoning model keeps the long-standing options, whatever it is called."""
    print('Testing a declared non-reasoning model...')
    binding = FakeBinding('gpt-5-mini', {'reasoning': False})
    with bound_model(binding):
        assist.request_block_edit({}, DIAGRAM_SOURCE, 'Make it horizontal.', user_id='user-1')

    sent = binding.sent
    assert sent['max_tokens'] == assist.ASSIST_MAX_TOKENS
    assert sent['temperature'] == assist.ASSIST_TEMPERATURE
    assert 'max_completion_tokens' not in sent
    print('Declared non-reasoning test passed!')


def test_a_model_that_declares_neither_is_sent_neither():
    """No declaration, or one that is not a yes or no, sends no length or sampling option."""
    print('Testing a model with no reasoning declaration...')
    for capabilities in (None, {}, {'reasoning': 'yes'}, {'reasoning': 1}, ['reasoning']):
        binding = FakeBinding('o3', capabilities)
        with bound_model(binding):
            assist.request_block_edit({}, DIAGRAM_SOURCE, 'Make it horizontal.', user_id='user-1')
        assert set(binding.sent) == {'model', 'messages'}, (capabilities, binding.sent)
        assert binding.closed == 1

    # The choice reads the declaration and nothing else.
    assert assist.assist_completion_parameters({'reasoning': True}) == {
        'max_completion_tokens': assist.ASSIST_REASONING_COMPLETION_BUDGET,
    }
    assert assist.assist_completion_parameters({'reasoning': False}) == {
        'max_tokens': assist.ASSIST_MAX_TOKENS, 'temperature': assist.ASSIST_TEMPERATURE,
    }
    assert assist.assist_completion_parameters(None) == {}
    print('Undeclared model test passed!')


def test_a_reply_cut_short_is_reported_rather_than_stored():
    """A reply that hit its length limit is a typed failure, not a broken block."""
    print('Testing a truncated reply...')
    binding = FakeBinding('o3', {}, reply='graph LR\n  A[Start] -->', finish_reason='length')
    with bound_model(binding):
        try:
            assist.request_block_edit({}, DIAGRAM_SOURCE, 'Make it horizontal.', user_id='user-1')
            raise AssertionError('a truncated reply was returned as an edit')
        except assist.BlockAssistError as exc:
            assert exc.code == assist.ASSIST_ERROR_REPLY_TRUNCATED
            assert exc.http_status == 502
            assert exc.details['response_finish_reason'] == 'length'
            assert exc.details['model_provider'] == 'aoai'
    assert binding.closed == 1
    print('Truncated reply test passed!')


# ---------------------------------------------------------------------------
# The model is chat's, bound for the reader
# ---------------------------------------------------------------------------

def test_the_request_names_the_model_and_chats_resolver_binds_it_for_the_reader():
    """The selection reaches chat's resolver with the reader's id; a group model gets its group."""
    print('Testing model resolution...')
    calls = []

    def resolve(settings, *, user_id, seeds=None, planner=False, identity_context=None):
        calls.append({'settings': settings, 'user_id': user_id, 'seeds': copy.deepcopy(seeds),
                      'planner': planner})
        return 'bound-model'

    request_data = {
        **{key: f'  {value}  ' for key, value in GROUP_MODEL_FIELDS.items()},
        'instruction': 'not a model field',
        'agent_info': {'name': 'not a model field'},
    }
    with chat_resolver(resolve):
        selection = connection_requests.read_model_selection(request_data)
        bound = assist.resolve_assist_model(
            {'enable_multi_model_endpoints': True}, user_id='user-1', model_selection=selection,
        )
        assist.resolve_assist_model({}, user_id='user-1', model_selection={})

    assert bound == 'bound-model'
    named, default = calls
    assert named['user_id'] == 'user-1'
    assert named['planner'] is False
    assert named['seeds']['model'] == GROUP_MODEL_FIELDS
    assert named['seeds']['active_group_ids'] == ['group-7'], 'a group model is looked up in its group'
    assert named['seeds']['reasoning_effort'] == ''
    # Naming no model is asking for the default, as a chat request naming none does.
    assert default['seeds']['model'] is None
    assert 'active_group_ids' not in default['seeds']

    # Only text values are read.
    assert connection_requests.read_model_selection({'model_id': 42, 'model_endpoint_id': ['x']}) == {}
    assert connection_requests.read_model_selection(None) == {}
    print('Model resolution test passed!')


def test_a_model_that_cannot_be_bound_is_model_unavailable():
    """Every failure to bind is one closed code, with chat's words for it."""
    print('Testing an unavailable model...')
    for error in (ValueError('PRIVATE detail'), PermissionError('PRIVATE detail'), RuntimeError('x')):
        def resolve(settings, *, user_id, seeds=None, planner=False, identity_context=None):
            raise error

        with chat_resolver(resolve):
            try:
                assist.resolve_assist_model({}, user_id='user-1', model_selection=GROUP_MODEL_FIELDS)
                raise AssertionError('an unbindable model was accepted')
            except assist.BlockAssistError as exc:
                assert exc.code == assist.ASSIST_ERROR_MODEL_UNAVAILABLE
                assert exc.http_status == 400, 'the reader can fix it by choosing another model'
                assert str(exc) == assist.MODEL_UNAVAILABLE_MESSAGE
                assert exc.details == {
                    'exception_type': type(error).__name__, 'model_requested': True,
                }
    print('Unavailable model test passed!')


# ---------------------------------------------------------------------------
# The provider's codes reach the log record through both routes
# ---------------------------------------------------------------------------

def assert_record_is_private(record):
    properties = json.dumps(record_properties(record), default=str)
    for private in (PRIVATE_PROVIDER_TEXT, PROVIDER_HOST, 'user-1', 'user-2', 'conversation-1'):
        assert private not in properties, f'{private} reached the log record'


def test_a_provider_refusal_reaches_the_log_record_on_the_personal_route():
    """The status, code, type and parameter are logged; the reader sees a generic message."""
    print('Testing the personal route log record...')
    refusal = provider_error(400, {
        'type': 'invalid_request_error', 'param': 'max_tokens', 'code': 'unsupported_parameter',
    }, openai.BadRequestError)
    binding = FakeBinding('chart-editor', {'reasoning': False}, error=refusal)
    requests = []
    with bound_model(binding, requests), captured_log_records() as records:
        status, payload = call(
            personal_handler(),
            edit_body('simplechart', CHART_SOURCE, **GROUP_MODEL_FIELDS, unrelated='ignored'),
            'message-1',
        )

    assert status == 502, payload
    assert payload == {'error': 'The chart could not be updated', 'code': 'provider_failed'}
    assert PRIVATE_PROVIDER_TEXT not in json.dumps(payload)
    assert requests == [{'user_id': 'user-1', 'model_selection': GROUP_MODEL_FIELDS}]
    assert binding.closed == 1

    failures = [r for r in records if r.sc_message == '[BLOCK_REVISION] Ask AI could not update the chart.']
    assert len(failures) == 1, [r.sc_message for r in records]
    record = failures[0]
    assert record.levelno == logging.WARNING
    assert record.sc_failure_code == 'provider_failed'
    assert record.sc_provider_status == 400
    assert record.sc_provider_code == 'unsupported_parameter'
    assert record.sc_provider_error_type == 'invalid_request_error'
    assert record.sc_provider_param == 'max_tokens'
    assert record.sc_exception_type == 'BadRequestError'
    assert record.sc_model_provider == 'aoai'
    assert record.sc_model_source == 'request'
    assert record.sc_model_reasoning is False
    assert len(record.sc_user_id_hash) == 64
    assert_record_is_private(record)
    print('Personal route log record test passed!')


def test_a_provider_refusal_reaches_the_log_record_on_the_shared_route():
    """The shared route binds the asking participant's model and logs the same facts."""
    print('Testing the shared route log record...')
    refusal = provider_error(404, {
        'type': 'invalid_request_error', 'code': 'DeploymentNotFound',
    }, openai.NotFoundError)
    binding = FakeBinding('diagram-editor', {'reasoning': True}, provider='custom', source='default',
                          error=refusal)
    requests = []
    with bound_model(binding, requests), captured_log_records() as records:
        status, payload = call(
            shared_handler(), edit_body('mermaid', DIAGRAM_SOURCE), 'conversation-1', 'message-1',
        )

    assert status == 502, payload
    assert payload == {'error': 'The diagram could not be updated', 'code': 'provider_failed'}
    # The asking participant's own model: their id, and the default since they named none.
    assert requests == [{'user_id': 'user-2', 'model_selection': {}}]

    failures = [
        r for r in records
        if r.sc_message == '[COLLABORATION_BLOCK_REVISION] Ask AI could not update the diagram.'
    ]
    assert len(failures) == 1, [r.sc_message for r in records]
    record = failures[0]
    assert record.sc_failure_code == 'provider_failed'
    assert record.sc_provider_status == 404
    # A provider's own code in another case is recorded lowercased, never dropped.
    assert record.sc_provider_code == 'deploymentnotfound'
    assert record.sc_provider_error_type == 'invalid_request_error'
    assert not hasattr(record, 'sc_provider_param')
    assert record.sc_exception_type == 'NotFoundError'
    assert record.sc_model_provider == 'custom'
    assert record.sc_model_source == 'default'
    assert record.sc_model_reasoning is True
    assert_record_is_private(record)
    print('Shared route log record test passed!')


def test_an_unavailable_model_is_a_400_with_its_code_on_both_routes():
    """A model the reader cannot use is theirs to change, and the log says why it failed."""
    print('Testing an unavailable model through the routes...')

    def resolve(settings, *, user_id, seeds=None, planner=False, identity_context=None):
        raise PermissionError('PRIVATE group detail')

    for handler, args, message in (
        (personal_handler(), ('message-1',), '[BLOCK_REVISION] Ask AI could not update the diagram.'),
        (shared_handler(), ('conversation-1', 'message-1'),
         '[COLLABORATION_BLOCK_REVISION] Ask AI could not update the diagram.'),
    ):
        with chat_resolver(resolve), captured_log_records() as records:
            status, payload = call(handler, edit_body('mermaid', DIAGRAM_SOURCE, **GROUP_MODEL_FIELDS), *args)
        assert status == 400, payload
        assert payload == {'error': assist.MODEL_UNAVAILABLE_MESSAGE, 'code': 'model_unavailable'}
        failures = [r for r in records if r.sc_message == message]
        assert len(failures) == 1, [r.sc_message for r in records]
        assert failures[0].sc_failure_code == 'model_unavailable'
        assert failures[0].sc_exception_type == 'PermissionError'
        assert failures[0].sc_model_requested is True
        assert 'PRIVATE' not in json.dumps(record_properties(failures[0]), default=str)
    print('Unavailable model route test passed!')


def test_the_assist_no_longer_reads_the_classic_chat_settings():
    """One path: block edits do not keep the single-deployment client beside the resolver."""
    print('Testing that the classic client is gone from block edits...')
    source = (APP_ROOT / 'functions_block_revision_assist.py').read_text(encoding='utf-8-sig')
    assert not hasattr(assist, 'resolve_assist_client')
    for classic in ('gpt_model', 'azure_openai_gpt', 'enable_gpt_apim', 'AzureOpenAI'):
        assert classic not in source, f'block edits still read {classic}'
    # Block edits and the image rendering-options reader bind through one shared binder,
    # which is chat's own resolver (1.0.47).
    assert 'bind_user_chat_model(' in source
    shared = (APP_ROOT / 'functions_model_connection_requests.py').read_text(encoding='utf-8-sig')
    assert 'from functions_orchestration_models import resolve_orchestration_model' in shared
    image_reader = (APP_ROOT / 'functions_image_instruction_options.py').read_text(encoding='utf-8-sig')
    assert 'bind_user_chat_model(' in image_reader
    print('Classic client removal test passed!')


def test_a_routed_connection_is_held_to_its_routes_capabilities():
    """The capabilities a request is held to: the route's on a routed client, else the profile."""
    profile = {'capabilities': {'reasoning': True, 'structuredOutput': True}}
    routed = types.SimpleNamespace(
        client=types.SimpleNamespace(_simplechat_route_policy={'capabilities': {'reasoning': False}}),
        model_metadata=profile,
    )
    plain = types.SimpleNamespace(client=types.SimpleNamespace(), model_metadata=profile)
    assert connection_requests.bound_model_capabilities(routed) == {'reasoning': False}
    assert connection_requests.bound_model_capabilities(plain) == profile['capabilities']
    assert connection_requests.bound_model_capabilities(types.SimpleNamespace()) == {}
    assert assist.assist_completion_parameters(connection_requests.bound_model_capabilities(routed)) == {
        'max_tokens': 4000, 'temperature': 0.2,
    }


def test_the_catalog_declares_reasoning_only_where_the_publisher_states_it():
    """o-series models reason, the gpt-4.1 family does not, and gpt-4o stays undeclared."""
    catalog = json.loads((APP_ROOT / 'static' / 'json' / 'model_capabilities.json').read_text(encoding='utf-8'))
    records = {record['id']: record for record in catalog['models']}
    for model_id, expected in (
        ('o1', True), ('o3', True), ('o3-mini', True), ('o4-mini', True),
        ('gpt-4.1', False), ('gpt-4.1-mini', False), ('gpt-4.1-nano', False),
    ):
        assert records[model_id]['capabilities']['reasoning'] is expected, model_id
    for model_id in ('gpt-4o', 'gpt-4o-mini'):
        assert 'reasoning' not in records[model_id].get('capabilities', {}), model_id


def test_the_reader_is_answered_with_fixed_words_per_code():
    """A route answers with words chosen by code, never the exception's own text."""
    expected = {
        'invalid_request': 'The chart cannot be edited with this request',
        'model_unavailable': 'The selected model is unavailable. Choose an enabled model you can access.',
        'provider_failed': 'The chart could not be updated',
        'reply_truncated': "The model's reply ended before the chart was complete",
        'reply_unusable': 'The model did not return a usable chart',
    }
    assert set(expected) == set(assist.ASSIST_ERROR_CODES)
    for code, words in expected.items():
        assert assist.assist_reader_message(code, 'simplechart') == words
    assert assist.assist_reader_message('reply_unusable', 'mermaid') == 'The model did not return a usable diagram'
    for route in ('route_backend_chats.py', 'route_backend_collaboration.py'):
        source = (APP_ROOT / route).read_text(encoding='utf-8-sig')
        assert "'error': str(ex), 'code'" not in source and "'error': str(exc), 'code'" not in source


def test_version_is_at_least_the_implementing_release():
    assert_app_version_at_least('1.0.47')


TESTS = (
    test_the_reader_is_answered_with_fixed_words_per_code,
    test_a_routed_connection_is_held_to_its_routes_capabilities,
    test_the_catalog_declares_reasoning_only_where_the_publisher_states_it,
    test_a_model_that_declares_reasoning_gets_a_completion_budget_and_no_temperature,
    test_a_model_that_declares_no_reasoning_gets_a_reply_budget_and_a_low_temperature,
    test_a_model_that_declares_neither_is_sent_neither,
    test_a_reply_cut_short_is_reported_rather_than_stored,
    test_the_request_names_the_model_and_chats_resolver_binds_it_for_the_reader,
    test_a_model_that_cannot_be_bound_is_model_unavailable,
    test_a_provider_refusal_reaches_the_log_record_on_the_personal_route,
    test_a_provider_refusal_reaches_the_log_record_on_the_shared_route,
    test_an_unavailable_model_is_a_400_with_its_code_on_both_routes,
    test_the_assist_no_longer_reads_the_classic_chat_settings,
    test_version_is_at_least_the_implementing_release,
)


def run_all():
    """Run every test for the __main__ runner, returning whether all passed."""
    results = []
    for test in TESTS:
        try:
            test()
            results.append(True)
        except Exception as exc:
            print(f'Test failed: {test.__name__}: {exc}')
            import traceback
            traceback.print_exc()
            results.append(False)
    print(f'\nResults: {sum(results)}/{len(results)} tests passed')
    return all(results)


if __name__ == '__main__':
    sys.exit(0 if run_all() else 1)
