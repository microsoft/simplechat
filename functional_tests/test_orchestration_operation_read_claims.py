# test_orchestration_operation_read_claims.py
#!/usr/bin/env python3
"""
Functional test for what a continued or retried operation step may call after calls that only read.
Version: 1.0.269
Implemented in: 1.0.269

This test ensures that each claimed call keeps whether it can write, from its own arguments; that a
step continued after calls that only read may make its write once; that nothing new is called after
one that can write, or after a claim saved before the field existed; and that the rule is the same
when the step stopped for a person's credentials. The Semantic Kernel loop, its filters and the
journal are real. The model, the plugins and the storage are local doubles.
"""

import asyncio
import importlib
import json
import sys
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest
from semantic_kernel.functions import FunctionResult, KernelArguments, kernel_function
from semantic_kernel.functions.kernel_function_from_method import KernelFunctionFromMethod

sys.path.append(str(Path(__file__).resolve().parent))

from test_action_credentials_sk_continuation import continuation_services  # noqa: E402,F401
from test_action_personal_credentials import CredentialContainer, module  # noqa: E402
from test_orchestration_action_runtime import execute, runtime, tool_message  # noqa: E402,F401
from test_support.m365 import CosmosContainer  # noqa: E402


@pytest.fixture
def journals(runtime):  # noqa: F811
    """Each call gives the journal a new claim on the same step, as a continuation or a retry does."""
    operations = importlib.import_module('functions_orchestration_operations')
    container = CosmosContainer('run_id')

    def journal():
        return operations.OperationJournal(
            container, 'root', 'step', 'actor', 'conversation',
            fingerprint='c' * 64, authorize=lambda: None, sanitize=deepcopy,
        )

    return SimpleNamespace(operations=operations, container=container, journal=journal)


def saved_calls(journals):
    return next(iter(journals.container.items.values()))['calls']


# The claim -------------------------------------------------------------------------------


def test_a_step_that_had_only_read_may_still_make_its_write_once(journals):
    first = journals.journal()
    key, _cached = first.begin('tickets.lookup', {'id': '1'}, can_write=False)
    first.finish(key, {'status': 'open'})

    continued = journals.journal()
    key, cached = continued.begin('tickets.create', {'title': 'One'}, can_write=True)
    assert cached is journals.operations._NO_RECEIPT
    continued.finish(key, {'id': 'made'})

    again = journals.journal()
    _key, cached = again.begin('tickets.create', {'title': 'One'}, can_write=True)
    assert cached == {'id': 'made'}, 'the write is answered from its receipt, not made again'


def test_nothing_new_is_called_after_a_call_that_can_write(journals):
    first = journals.journal()
    key, _cached = first.begin('tickets.create', {'title': 'One'}, can_write=True)
    first.finish(key, {'id': 'made'})
    for name, can_write in (('tickets.create', True), ('tickets.lookup', False)):
        with pytest.raises(journals.operations.OperationRecoveryError):
            journals.journal().begin(name, {'title': 'Two'}, can_write=can_write)


@pytest.mark.parametrize('can_write, called_again', [(False, True), (True, False)])
def test_only_an_unfinished_read_is_called_again(journals, can_write, called_again):
    journals.journal().begin('tickets.any', {'id': '1'}, can_write=can_write)
    continued = journals.journal()
    if called_again:
        _key, cached = continued.begin('tickets.any', {'id': '1'}, can_write=can_write)
        assert cached is journals.operations._NO_RECEIPT
    else:
        with pytest.raises(journals.operations.OperationRecoveryError):
            continued.begin('tickets.any', {'id': '1'}, can_write=can_write)


def test_one_claim_never_calls_its_own_unfinished_read_twice(journals):
    journal = journals.journal()
    journal.begin('tickets.lookup', {'id': '1'}, can_write=False)
    with pytest.raises(journals.operations.OperationRecoveryError):
        journal.begin('tickets.lookup', {'id': '1'}, can_write=False)


def test_a_claim_saved_before_the_field_existed_counts_as_a_write(journals):
    first = journals.journal()
    key, _cached = first.begin('tickets.lookup', {'id': '1'}, can_write=False)
    first.finish(key, {'status': 'open'})
    stored = next(iter(journals.container.items.values()))
    del stored['calls'][key]['can_write']
    with pytest.raises(journals.operations.OperationRecoveryError):
        journals.journal().begin('tickets.create', {'title': 'One'}, can_write=True)


def test_a_call_that_states_nothing_is_claimed_as_able_to_write(journals):
    journals.journal().begin('tickets.any', {'id': '1'})
    assert [item['can_write'] for item in saved_calls(journals).values()] == [True]


# What each call states -------------------------------------------------------------------


def openapi_plugin():
    factory = importlib.import_module('semantic_kernel_plugins.openapi_plugin_factory')
    return factory.OpenApiPluginFactory.create_from_config({
        'name': 'reports', 'type': 'openapi', 'endpoint': 'https://reports.example.test', 'auth': {'type': 'none'},
        'additionalFields': {
            'openapi_source_type': 'content',
            'openapi_spec_content': {
                'openapi': '3.0.0', 'info': {'title': 't', 'version': '1'},
                'servers': [{'url': 'https://reports.example.test'}],
                'paths': {'/a': {
                    'get': {'operationId': 'getReport', 'responses': {}},
                    'delete': {'operationId': 'removeReport', 'responses': {}},
                }},
            },
        },
    })


def mcp_plugin():
    plugins = importlib.import_module('semantic_kernel_plugins.mcp_plugin')
    schema = {'type': 'object', 'properties': {'text': {'type': 'string'}}}
    return plugins.McpPlugin({
        'id': 'mcp-action', 'name': 'notes', 'type': 'mcp', 'endpoint': 'https://mcp.example.test/mcp',
        'auth': {'type': 'none'},
        'additionalFields': {
            'transport': 'streamable_http', 'auth_method': 'none', 'load_tools': True, 'retry_count': 0,
            'mcp_tools': [
                {'original_name': 'read-note', 'function_name': 'read_note', 'input_schema': schema,
                 'annotations': {'readOnlyHint': True}},
                {'original_name': 'add-note', 'function_name': 'add_note', 'input_schema': schema},
            ],
        },
    })


def claim_through_filter(journals, plugin, function_name, arguments):
    """Claim one real plugin function through the journal's filter; the service is never reached."""
    from semantic_kernel import Kernel

    kernel = Kernel()
    registered = kernel.add_plugin(
        plugin.get_kernel_plugin('connected') if hasattr(plugin, 'get_kernel_plugin') else plugin,
        plugin_name='connected',
    )
    function = registered.functions[function_name]
    invocation = SimpleNamespace(function=function, arguments=KernelArguments(**arguments), result=None)

    async def answer(value):
        value.result = FunctionResult(function=function.metadata, value={'ok': True})

    asyncio.run(journals.journal().function_filter(invocation, answer))


@pytest.mark.parametrize('build, function_name, arguments, can_write', [
    (openapi_plugin, 'call_operation', {'operation_id': 'getReport'}, False),
    (openapi_plugin, 'call_operation', {'operation_id': 'removeReport'}, True),
    (openapi_plugin, 'getReport', {'kwargs': {}}, False),
    (openapi_plugin, 'removeReport', {'kwargs': {}}, True),
    (mcp_plugin, 'call_tool', {'tool_name': 'read-note', 'arguments': {'text': 'a'}}, False),
    (mcp_plugin, 'call_tool', {'tool_name': 'add-note', 'arguments': {'text': 'a'}}, True),
    (mcp_plugin, 'read_note', {'kwargs': {'text': 'a'}}, False),
    (mcp_plugin, 'add_note', {'kwargs': {'text': 'a'}}, True),
])
def test_each_claim_takes_can_write_from_its_own_arguments(journals, build, function_name, arguments, can_write):
    claim_through_filter(journals, build(), function_name, arguments)
    claims = list(saved_calls(journals).values())
    assert [(claim['state'], claim['can_write']) for claim in claims] == [('completed', can_write)]


def test_two_calls_of_one_function_each_keep_their_own(journals):
    """``call_operation`` runs a read and then a delete: the second never takes the first one's answer."""
    plugin = openapi_plugin()
    claim_through_filter(journals, plugin, 'call_operation', {'operation_id': 'getReport'})
    claim_through_filter(journals, plugin, 'call_operation', {'operation_id': 'removeReport'})
    assert [claim['can_write'] for claim in saved_calls(journals).values()] == [False, True]
    with pytest.raises(journals.operations.OperationRecoveryError):
        claim_through_filter(journals, plugin, 'call_operation', {'operation_id': 'getReport', 'fields': 'all'})


def test_a_plain_function_of_no_known_plugin_can_write(journals):
    @kernel_function(name='anything')
    def anything():
        return None

    function = KernelFunctionFromMethod(anything, plugin_name='loose')
    assert journals.operations.call_can_write(function, {}) is True


# A step that stopped for credentials -----------------------------------------------------


@pytest.fixture
def connected(runtime, continuation_services, monkeypatch):  # noqa: F811
    """An action with a read and a write, each of which may stop for the person's credentials."""
    contracts = importlib.import_module('action_credential_contracts')
    state = importlib.import_module('functions_action_credential_state')
    monkeypatch.setattr(state, '_container', CredentialContainer('user_id'))
    world = SimpleNamespace(made=[], stops_at=set(), contracts=contracts)

    class Tickets:
        def call_only_reads(self, function_name, arguments=None):
            return function_name == 'lookup'

        def run(self, kind, ticket):
            if (kind, ticket) in world.stops_at:
                raise contracts.ActionCredentialsRequired({
                    'id': 'request', 'status': 'pending', 'conversation_id': 'conversation',
                    'requirements': [{'slot': 'service', 'auth_type': 'api_key'}],
                })
            frame = runtime.contexts.current_agent_execution()
            value = {'ticket': ticket, 'kind': kind}
            world.made.append((kind, ticket))
            frame.budget.record_tool_invocation(SimpleNamespace(
                plugin_name='tickets', function_name=kind, parameters={'ticket': ticket}, result=value,
                user_id=frame.identity.user_id, success=True, provenance={'root_id': frame.budget.root_id},
            ))
            return json.dumps(value)

        @kernel_function(description='Look up a ticket.')
        async def lookup(self, ticket: str) -> str:
            return self.run('lookup', ticket)

        @kernel_function(description='Open a ticket.')
        async def create(self, ticket: str) -> str:
            return self.run('create', ticket)

        def close(self):
            return None

    class Loader:
        def __init__(self, kernel):
            self.kernel, self.plugin_instances = kernel, []

        def load_plugin_from_manifest(self, manifest, user_id):
            instance = Tickets()
            self.plugin_instances.append(instance)
            self.kernel.add_plugin(instance, plugin_name='tickets')
            return True

    monkeypatch.setitem(sys.modules, 'semantic_kernel_plugins.logged_plugin_loader', module(
        'semantic_kernel_plugins.logged_plugin_loader', create_logged_plugin_loader=Loader,
    ))
    return world


def run_connected(runtime, journals, descriptor):  # noqa: F811
    credentials = importlib.import_module('functions_action_credentials')
    with credentials.credential_continuation(descriptor), journals.operations.operation_journal_scope(
        journals.journal(),
    ):
        return asyncio.run(execute(runtime, execution_intent='operate'))


def test_a_step_that_stopped_for_credentials_after_a_read_makes_its_write_once(runtime, journals, connected):  # noqa: F811
    descriptor = {'mode': 'orchestration', 'checkpoint_id': 'checkpoint', 'run_id': 'run', 'step_id': 'step'}
    connected.stops_at = {('lookup', '2')}
    runtime.replies = [tool_message('1'), tool_message('2')]
    with pytest.raises(connected.contracts.ActionCredentialsRequired):
        run_connected(runtime, journals, descriptor)
    assert connected.made == [('lookup', '1')]

    connected.stops_at = set()
    descriptor['resume'] = True
    runtime.replies = [tool_message('3', function='tickets-create')]
    result = run_connected(runtime, journals, descriptor)
    assert connected.made == [('lookup', '1'), ('lookup', '2'), ('create', '3')]
    assert [receipt['function_name'] for receipt in result['operation_receipts']] == [
        'tickets.lookup', 'tickets.create',
    ]


def test_a_step_that_stopped_for_credentials_after_a_write_makes_no_new_call(runtime, journals, connected):  # noqa: F811
    descriptor = {'mode': 'orchestration', 'checkpoint_id': 'checkpoint', 'run_id': 'run', 'step_id': 'step'}
    connected.stops_at = {('lookup', '2')}
    runtime.replies = [tool_message('1', function='tickets-create'), tool_message('2')]
    with pytest.raises(connected.contracts.ActionCredentialsRequired):
        run_connected(runtime, journals, descriptor)

    connected.stops_at = set()
    descriptor['resume'] = True
    runtime.replies = [tool_message('3', function='tickets-create')]
    with pytest.raises(journals.operations.OperationRecoveryError):
        run_connected(runtime, journals, descriptor)
    assert ('create', '3') not in connected.made
    assert connected.made.count(('create', '1')) == 1


if __name__ == '__main__':
    sys.exit(pytest.main([__file__, '-q']))
