# test_document_action_token_usage_aggregation.py
"""
Functional test for document action token usage aggregation.
Version: 0.261.543
Implemented in: 0.241.116; updated for generated file exports in 0.250.072; updated in 0.250.073; updated for PR 1145 duplicate fixture key remediation in 0.250.115

This test ensures analysis and comparison aggregate tokens across
all internal model calls and persist the aggregate usage on assistant metadata.
"""

import ast
import os
import uuid

from pathlib import Path


sys_path = str(Path(__file__).resolve().parents[1] / 'application' / 'single_app')
if sys_path not in os.sys.path:
    os.sys.path.insert(0, sys_path)

import functions_mixed_source_orchestration as orchestration
from semantic_kernel_plugins import azure_maps_openlayers_plugin
from semantic_kernel_plugins.plugin_loader import files_from_citations


REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORKFLOW_RUNNER_PATH = os.path.join(REPO_ROOT, 'application', 'single_app', 'functions_workflow_runner.py')
CHAT_ROUTE_PATH = os.path.join(REPO_ROOT, 'application', 'single_app', 'route_backend_chats.py')


def assert_equal(actual, expected, label):
    if actual != expected:
        raise AssertionError(f'{label}: expected {expected!r}, got {actual!r}')


def assert_in(needle, haystack, label):
    if needle not in haystack:
        raise AssertionError(f'{label}: missing {needle!r}')


def load_functions(file_path, function_names, extra_globals=None):
    with open(file_path, 'r', encoding='utf-8') as handle:
        source = handle.read()

    module_ast = ast.parse(source, filename=file_path)
    selected_nodes = [
        node for node in module_ast.body
        if isinstance(node, ast.FunctionDef) and node.name in function_names
    ]
    compiled_module = ast.Module(body=selected_nodes, type_ignores=[])
    ast.fix_missing_locations(compiled_module)

    namespace = {'__builtins__': __builtins__}
    if extra_globals:
        namespace.update(extra_globals)

    exec(compile(compiled_module, file_path, 'exec'), namespace)
    return namespace


class FakeUsage:
    def __init__(self, prompt_tokens, completion_tokens, total_tokens):
        self.prompt_tokens = prompt_tokens
        self.completion_tokens = completion_tokens
        self.total_tokens = total_tokens


class FakeMessage:
    def __init__(self, content):
        self.content = content


class FakeChoice:
    def __init__(self, content):
        self.message = FakeMessage(content)


class FakeCompletion:
    def __init__(self, content, prompt_tokens, completion_tokens, total_tokens):
        self.usage = FakeUsage(prompt_tokens, completion_tokens, total_tokens)
        self.choices = [FakeChoice(content)]


class FakeChatCompletions:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = []

    def create(self, model, messages):
        self.calls.append({'model': model, 'messages': messages})
        if not self._responses:
            raise AssertionError('No fake responses left for completion create call')
        content, prompt_tokens, completion_tokens, total_tokens = self._responses.pop(0)
        return FakeCompletion(content, prompt_tokens, completion_tokens, total_tokens)


class FakeClient:
    def __init__(self, responses):
        self.chat = type('FakeChat', (), {'completions': FakeChatCompletions(responses)})()


class FakeContainer:
    def __init__(self):
        self.items = []

    def upsert_item(self, item):
        self.items.append(item)


def test_document_analysis_token_aggregation():
    print('Testing analysis token aggregation...')

    fake_client = FakeClient([
        ('window one', 110, 25, 135),
        ('window two', 90, 15, 105),
    ])

    namespace = load_functions(
        WORKFLOW_RUNNER_PATH,
        {
            '_coerce_token_count',
            '_extract_token_usage',
            '_create_token_usage_aggregate',
            '_accumulate_token_usage',
            '_finalize_token_usage',
            '_execute_document_analysis_workflow',
            '_prepare_workflow_xsd_generation',
            '_finalize_workflow_xsd_analysis_output',
        },
        extra_globals={
            'DOCUMENT_ACTION_TYPE_ANALYZE': 'analyze',
            # The task asks for no structured file, so no XSD contract is bound.
            'get_requested_structured_artifact_format': lambda prompt: None,
            'DOCUMENT_ACTION_CONTEXT_WORKFLOW': 'workflow',
            'raise_if_mixed_source_cancelled': orchestration.raise_if_mixed_source_cancelled,
            'get_document_action_max_documents': lambda *args, **kwargs: 10,
            '_is_per_document_analysis_mode': lambda *args, **kwargs: False,
            '_raise_legacy_mixed_source_analyze_limitation': lambda *args, **kwargs: None,
            '_chain_activity_callbacks': lambda *callbacks: None,
            '_build_document_action_activity_callback': lambda *args, **kwargs: None,
            '_maybe_execute_tabular_document_action': lambda *args, **kwargs: None,
            '_maybe_create_document_analysis_generated_artifacts': lambda *args, **kwargs: {'artifacts': [], 'assistant_reply': None},
            '_reauthorize_mixed_source_workflow_result': lambda *args, **kwargs: None,
            '_execute_mixed_source_analyze_workflow': lambda workflow, action_config, settings, invoke_prompt, **kwargs: (
                invoke_prompt('analysis window 1', stage='window_analysis'),
                invoke_prompt('analysis window 2', stage='reduction'),
                {
                    'reply': 'Aggregated analysis answer',
                    'coverage': {
                        'processed_windows': 2,
                        'failed_windows': 0,
                    },
                }
            )[-1],
            '_resolve_model_workflow_client': lambda *args, **kwargs: (fake_client, 'gpt-5.4', 'aoai'),
            # The shipping wrapper adds deadline and cancellation polling around this one call.
            '_invoke_document_action_model_completion': lambda client, deployment_name, messages, **kwargs: (
                client.chat.completions.create(model=deployment_name, messages=messages)
            ),
            '_build_workflow_chat_messages': lambda prompt_text, **kwargs: [
                {'role': 'user', 'content': prompt_text},
            ],
            'run_document_analysis': lambda **kwargs: (
                kwargs['invoke_prompt']('analysis window 1', stage='window_analysis'),
                kwargs['invoke_prompt']('analysis window 2', stage='reduction'),
                {
                    'reply': 'Aggregated analysis answer',
                    'coverage': {
                        'processed_windows': 2,
                        'failed_windows': 0,
                    },
                }
            )[-1],
            '_resolve_document_action_reply': lambda result: result.get('reply', ''),
            '_extract_message_text': lambda content: content,
            'debug_print': lambda *args, **kwargs: None,
        },
    )

    result = namespace['_execute_document_analysis_workflow'](
        {
            'id': 'workflow-analysis-1',
            'user_id': 'user-1',
            'runner_type': 'model',
            'task_prompt': 'Analyze the selected documents',
        },
        settings={},
        conversation_id='conversation-1',
        run_id='run-analysis-1',
        action_config={
            'type': 'analyze',
            'document_ids': ['doc-1', 'doc-2'],
        },
    )

    assert_equal(
        result.get('token_usage'),
        {
            'prompt_tokens': 200,
            'completion_tokens': 40,
            'total_tokens': 240,
            'request_count': 2,
        },
        'analysis token aggregation',
    )
    print('Document analysis token aggregation passed.')
    return True


def test_document_comparison_token_aggregation():
    print('Testing document comparison token aggregation...')

    fake_client = FakeClient([
        ('summary one', 70, 10, 80),
        ('summary two', 60, 10, 70),
        ('comparison', 90, 20, 110),
    ])

    namespace = load_functions(
        WORKFLOW_RUNNER_PATH,
        {
            '_coerce_token_count',
            '_extract_token_usage',
            '_create_token_usage_aggregate',
            '_accumulate_token_usage',
            '_finalize_token_usage',
            '_execute_document_comparison_workflow',
        },
        extra_globals={
            'DOCUMENT_ACTION_TYPE_COMPARISON': 'comparison',
            'raise_if_mixed_source_cancelled': orchestration.raise_if_mixed_source_cancelled,
            'deduplicate_mixed_source_references': orchestration.deduplicate_mixed_source_references,
            'is_cross_format_compare_enabled': lambda settings: False,
            '_raise_legacy_cross_format_compare_limitation': lambda *args, **kwargs: None,
            '_chain_activity_callbacks': lambda *callbacks: None,
            '_build_document_action_activity_callback': lambda *args, **kwargs: None,
            '_maybe_execute_tabular_document_action': lambda *args, **kwargs: None,
            '_maybe_create_comparison_generated_artifacts': lambda *args, **kwargs: {'artifacts': [], 'assistant_reply': None},
            '_reauthorize_mixed_source_workflow_result': lambda *args, **kwargs: None,
            '_resolve_model_workflow_client': lambda *args, **kwargs: (fake_client, 'gpt-5.4', 'aoai'),
            # The shipping wrapper adds deadline and cancellation polling around this one call.
            '_invoke_document_action_model_completion': lambda client, deployment_name, messages, **kwargs: (
                client.chat.completions.create(model=deployment_name, messages=messages)
            ),
            '_build_workflow_chat_messages': lambda prompt_text, **kwargs: [
                {'role': 'user', 'content': prompt_text},
            ],
            'run_document_comparison': lambda **kwargs: (
                kwargs['invoke_prompt']('summary left', stage='summary'),
                kwargs['invoke_prompt']('summary right', stage='summary'),
                kwargs['invoke_prompt']('compare', stage='comparison'),
                {
                    'reply': 'Aggregated comparison answer',
                    'coverage': {
                        'processed_windows': 3,
                        'failed_windows': 0,
                    },
                }
            )[-1],
            '_resolve_document_action_reply': lambda result: result.get('reply', ''),
            '_extract_message_text': lambda content: content,
            'debug_print': lambda *args, **kwargs: None,
        },
    )

    result = namespace['_execute_document_comparison_workflow'](
        {
            'id': 'workflow-compare-1',
            'user_id': 'user-1',
            'runner_type': 'model',
            'task_prompt': 'Compare the selected documents',
        },
        settings={},
        conversation_id='conversation-1',
        run_id='run-compare-1',
        action_config={
            'type': 'comparison',
            'left_document_id': 'doc-left',
            'right_document_ids': ['doc-right'],
        },
    )

    assert_equal(
        result.get('token_usage'),
        {
            'prompt_tokens': 220,
            'completion_tokens': 40,
            'total_tokens': 260,
            'request_count': 3,
        },
        'document comparison token aggregation',
    )
    print('Document comparison token aggregation passed.')
    return True


def test_workflow_assistant_persists_token_usage():
    print('Testing workflow assistant token usage persistence...')

    logged_usage = []
    message_container = FakeContainer()
    conversation_container = FakeContainer()

    namespace = load_functions(
        WORKFLOW_RUNNER_PATH,
        {'_create_assistant_message'},
        extra_globals={
            '_utc_now_iso': lambda: '2025-01-01T00:00:00+00:00',
            '_get_document_action_config': lambda workflow: workflow.get('document_action', {}),
            '_get_workflow_scope': lambda workflow: 'personal',
            '_get_workflow_group_id': lambda workflow: '',
            '_maybe_create_workflow_generated_file_output': lambda **kwargs: None,
            'get_generated_file_export_content': lambda result: result.get('reply', ''),
            '_persist_agent_citation_artifacts': lambda **kwargs: [],
            'cosmos_messages_container': message_container,
            'cosmos_conversations_container': conversation_container,
            'log_token_usage': lambda **kwargs: logged_usage.append(kwargs),
            'debug_print': lambda *args, **kwargs: None,
            'uuid': uuid,
            'files_from_citations': files_from_citations,
            # Not inside a durable run, and the result has no saved analysis, export rows,
            # XSD contract, citations or Microsoft 365 items: each helper has nothing to add.
            'assert_workflow_execution_owned': lambda: None,
            'workflow_saved_analysis_descriptor': lambda summary, workflow, **kwargs: None,
            'saved_analysis_context': lambda descriptor: {},
            'get_analysis_export_rows': lambda result: None,
            'has_generated_file_output': lambda outputs, output_format: False,
            '_maybe_create_workflow_xsd_generated_output': lambda *args: None,
            'apply_agent_document_citations': lambda *args, **kwargs: None,
            'build_cited_source_subsets': lambda *args, **kwargs: {
                'cited_hybrid_citations': [], 'cited_web_search_citations': [],
            },
            'initialize_conversation_used_document_tracking': lambda *args, **kwargs: None,
            'merge_cited_documents_and_record_usage': lambda *args, **kwargs: None,
            '_attach_workflow_m365_citations': lambda assistant_doc, *args: assistant_doc,
            '_merge_workflow_m365_items': lambda *args: None,
            'attach_m365_message_provenance': lambda assistant_doc: assistant_doc,
        },
    )

    # A file the agent's action saved (1.0.478), as its call's own result records it.
    saved_file = {
        'capability': 'action_file', 'artifact_message_id': 'file-1', 'conversation_id': 'conversation-1',
        'storage_scope': 'chat', 'file_name': 'sites.geojson', 'output_format': 'geojson', 'summary': '1 feature',
    }
    export_call = {
        'plugin_name': azure_maps_openlayers_plugin.AzureMapsOpenLayersPlugin.__name__,
        'function_name': 'export_map', 'function_result': {'generated_file': saved_file},
    }

    assistant_doc = namespace['_create_assistant_message'](
        conversation={'id': 'conversation-1', 'title': 'Workflow conversation'},
        workflow={
            'id': 'workflow-1',
            'user_id': 'user-1',
            'name': 'Document workflow',
            'runner_type': 'model',
            'selected_agent': {},
            'model_binding_summary': {},
            'analyze': {},
            'document_action': {'type': 'analyze'},
        },
        result={
            'reply': 'Done',
            'model_deployment_name': 'gpt-5.4',
            'token_usage': {
                'prompt_tokens': 200,
                'completion_tokens': 40,
                'total_tokens': 240,
                'request_count': 2,
            },
            'analysis_coverage': {'processed_windows': 2},
            'agent_citations': [export_call, export_call],
        },
        trigger_source='manual',
        run_id='run-1',
        user_message_doc={
            'metadata': {
                'thread_info': {
                    'thread_id': 'thread-1',
                },
            },
        },
        assistant_message_id='assistant-1',
    )

    assert_equal(assistant_doc['metadata']['token_usage']['total_tokens'], 240, 'workflow assistant token total')
    assert_equal(
        assistant_doc['metadata']['generated_analysis_artifacts'], [saved_file], 'files the workflow agent saved',
    )
    assert_equal(len(message_container.items), 1, 'workflow assistant message upsert count')
    assert_equal(len(logged_usage), 1, 'workflow token usage log count')
    assert_equal(logged_usage[0]['total_tokens'], 240, 'workflow logged token total')
    print('Workflow assistant token usage persistence passed.')
    return True


def test_chat_document_action_persists_token_usage():
    print('Testing chat document action token usage persistence markers...')

    with open(CHAT_ROUTE_PATH, 'r', encoding='utf-8') as handle:
        content = handle.read()

    assert_in("'token_usage': execution_result.get('token_usage')", content, 'chat assistant token usage persistence')
    assert_in("'document_action_type': normalized_action.get('type')", content, 'chat token usage log context')
    assert_in('log_token_usage(', content, 'chat token usage activity logging')
    print('Chat document action token usage persistence markers passed.')
    return True


def test_version_update():
    print('Testing version update...')

    # This file's Cosmos doubles are recorded, so it takes no new import statement.
    versioning = __import__('test_support.versioning', fromlist=['assert_app_version_at_least'])
    versioning.assert_app_version_at_least('0.250.115')
    print('Version update passed.')
    return True


def run_tests():
    print('Running document action token usage aggregation tests...')
    print('=' * 72)

    tests = [
        test_document_analysis_token_aggregation,
        test_document_comparison_token_aggregation,
        test_workflow_assistant_persists_token_usage,
        test_chat_document_action_persists_token_usage,
        test_version_update,
    ]

    results = []
    for test in tests:
        print(f'\n{test.__name__}:')
        try:
            results.append(test())
        except Exception as exc:
            print(f'FAILED: {exc}')
            results.append(False)

    passed = sum(bool(result) for result in results)
    print(f'\nResults: {passed}/{len(results)} tests passed')
    return passed == len(results)


if __name__ == '__main__':
    raise SystemExit(0 if run_tests() else 1)