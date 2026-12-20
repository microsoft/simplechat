#!/usr/bin/env python3
# test_table_step_conversation_history.py
"""
Functional test for the chat table step reading the conversation.
Version: 1.0.307
Implemented in: 1.0.307

This test ensures that the chat's table step, which runs before the answer, is given the
conversation's earlier user and assistant messages before the current question, on every chat
path that runs it, and that its evidence says what it was computed for. In run 26 (NASA-02
turn 3) it was asked "put the exceptions in a CSV" with no conversation and returned a
contact-register row instead of the battery exceptions the conversation was about.
"""

import ast
import sys
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TESTS_DIR.parent
APP_DIR = REPO_ROOT / 'application' / 'single_app'
ROUTE_FILE = APP_DIR / 'route_backend_chats.py'
SK_FILE = APP_DIR / 'functions_tabular_sk_analysis.py'
sys.path.insert(0, str(APP_DIR))
sys.path.insert(0, str(TESTS_DIR))

from test_support.versioning import assert_app_version_at_least  # noqa: E402
from test_mixed_source_chat_search_consistency import (  # noqa: E402
    _lifted_bounded_earlier_turns,
    _load_shared_tabular_executor,
    _source,
)

import functions_mixed_source_orchestration as orchestration  # noqa: E402

bounded_earlier_turns = _lifted_bounded_earlier_turns()
ORIGINAL_ASSERT_EVIDENCE_AVAILABLE = orchestration.assert_evidence_available


def setup_module(module=None):
    # The content-screening gate reads Cosmos; it has its own tests.
    orchestration.assert_evidence_available = lambda evidence, user_id=None, **kwargs: None


def teardown_module(module=None):
    orchestration.assert_evidence_available = ORIGINAL_ASSERT_EVIDENCE_AVAILABLE

# The shape of the saved NASA-02 conversation before turn 3 (scrubbed: invented wording).
EARLIER_TURNS = [
    {'role': 'user', 'content': "Is the spacecraft's battery warning a real trend, or a few bad samples?"},
    {'role': 'assistant', 'content': 'A real episode: five consecutive voltage samples were below the warning limit.'},
    {'role': 'user', 'content': 'Show me the last three contact periods.'},
    {'role': 'assistant', 'content': 'The last three contact periods are CONTACT-01, CONTACT-02 and CONTACT-03.'},
]
CURRENT = {'role': 'user', 'content': 'Put the exceptions in a CSV so the engineer can review them.'}


def _route_function(name):
    tree = ast.parse(ROUTE_FILE.read_text(encoding='utf-8'))
    node = next(item for item in tree.body if isinstance(item, ast.FunctionDef) and item.name == name)
    namespace = {}
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(ROUTE_FILE), 'exec'), namespace)
    return namespace[name]


def test_version():
    assert_app_version_at_least('1.0.307')


def test_bound_keeps_recent_user_and_assistant_messages():
    messages = [{'role': 'system', 'content': 'policy'}] + [
        {'role': 'user' if index % 2 == 0 else 'assistant', 'content': f'message {index}'} for index in range(12)
    ] + [{'role': 'assistant', 'content': ''}, {'role': 'user', 'content': 'x' * 7000}]
    bounded = bounded_earlier_turns(messages)
    assert len(bounded) <= 8
    assert all(message['role'] in ('user', 'assistant') and message['content'] for message in bounded)
    assert bounded[-1]['content'].endswith('... [truncated]')
    assert len(bounded[-1]['content']) == 6000 + len('... [truncated]')
    assert bounded_earlier_turns(None) == []


def test_segments_give_earlier_turns_without_the_current_message():
    earlier_turns_from_history_segments = _route_function('earlier_turns_from_history_segments')
    segments = {'history_messages': [{'role': 'system', 'content': 'image note'}, *EARLIER_TURNS, CURRENT]}
    assert earlier_turns_from_history_segments(segments) == EARLIER_TURNS
    assert earlier_turns_from_history_segments({'history_messages': [CURRENT]}) == []
    assert earlier_turns_from_history_segments(None) == []


def test_mixed_source_step_reads_the_conversation_and_says_so():
    execute_tabular, runner_calls = _load_shared_tabular_executor()
    result = execute_tabular(
        tabular_sources=[_source('register-csv', 'contact-register.csv', 'tabular')],
        selection_mode='history',
        has_narrative_sources=True,
        user_question=CURRENT['content'],
        user_id='user-1',
        conversation_id='conversation-1',
        gpt_model='model',
        settings={},
        earlier_turns=EARLIER_TURNS,
    )
    assert runner_calls[0]['earlier_turns'] == EARLIER_TURNS
    envelope = result['evidence_envelopes'][0]
    assert envelope['coverage']['computed_for'] == {'question': 'current_message', 'earlier_turns_included': 4}

    first_turn, runner_calls = _load_shared_tabular_executor()
    result = first_turn(
        tabular_sources=[_source('register-csv', 'contact-register.csv', 'tabular')],
        selection_mode='selected', has_narrative_sources=False, user_question='How many contacts?',
        user_id='user-1', conversation_id='conversation-1', gpt_model='model', settings={},
    )
    assert runner_calls[0]['earlier_turns'] == []
    assert result['evidence_envelopes'][0]['coverage']['computed_for']['earlier_turns_included'] == 0


def test_the_analysis_puts_earlier_turns_before_the_question():
    tree = ast.parse(SK_FILE.read_text(encoding='utf-8'))
    analysis = next(
        node for node in tree.body
        if isinstance(node, ast.AsyncFunctionDef) and node.name == 'run_tabular_sk_analysis'
    )
    source = ast.get_source_segment(SK_FILE.read_text(encoding='utf-8'), analysis)
    earlier = source.index('for earlier_message in bounded_earlier_turns(earlier_turns):')
    question = source.index('f"Analyze the tabular data to answer: {user_question}')
    assert earlier < question
    for wrapper in ('run_tabular_analysis_with_multi_file_support', 'run_tabular_analysis_with_thought_tracking'):
        node = next(item for item in tree.body if isinstance(item, ast.AsyncFunctionDef) and item.name == wrapper)
        assert 'earlier_turns' in [arg.arg for arg in node.args.args]
        assert 'earlier_turns=earlier_turns' in ast.get_source_segment(SK_FILE.read_text(encoding='utf-8'), node)


def test_every_chat_table_step_call_passes_earlier_turns():
    tree = ast.parse(ROUTE_FILE.read_text(encoding='utf-8'))
    names = ('_execute_mixed_source_tabular_evidence', 'run_tabular_analysis_with_thought_tracking')
    calls = [
        node for node in ast.walk(tree)
        if isinstance(node, ast.Call) and getattr(node.func, 'id', None) in names
    ]
    assert len(calls) == 6, len(calls)
    for call in calls:
        assert 'earlier_turns' in [keyword.arg for keyword in call.keywords], ast.dump(call.func)


if __name__ == '__main__':
    import pytest
    sys.exit(pytest.main([__file__, '-q']))
