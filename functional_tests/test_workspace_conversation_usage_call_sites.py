#!/usr/bin/env python3
# test_workspace_conversation_usage_call_sites.py
"""
Functional test for where workspace document use is recorded.
Version: 1.0.339
Implemented in: 1.0.339

This test ensures that every place that searches or reads documents, and every place that deletes a
conversation, was looked at for the workspace conversation usage index. A new call site fails here
until it is added below, so a new retrieval or delete path cannot silently go unrecorded.
"""

import ast
from collections import Counter
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[1] / "application" / "single_app"

# Recording is inside these functions, so their callers need only a conversation in scope:
# a Flask app context with g.conversation_id, or an open workspace_usage_scope.
RETRIEVAL_CALLERS = {
    "hybrid_search": {
        "functions_assigned_knowledge_context.py": "chat turn, in the request's app context",
        "functions_documents.py": "legacy helpers, recorded when a turn calls them",
        "functions_orchestration_adapters.py": "orchestration run scope",
        "functions_orchestration_context.py": "candidate probe, excluded with without_workspace_usage",
        "functions_prompt_variables.py": "prompt authoring, no conversation",
        "functions_search_service.py": "search service, recorded when a turn calls it",
        "functions_workflow_runner.py": "workspace monitoring, no conversation, excluded with without_workspace_usage",
        "route_backend_chats.py": "chat turn, in the request's app context",
    },
    "get_document_chunks_payload": {
        "functions_document_analysis.py": "chat, orchestration or workflow scope",
        "functions_orchestration_adapters.py": "orchestration run scope",
        "functions_search_service.py": "summaries, recorded through the same read",
        "functions_tabular_related_documents.py": "chat, orchestration or workflow scope",
        "route_backend_search.py": "search API, no conversation",
    },
    "get_document_accessibility_payload": {
        "functions_tabular_generated_outputs.py": "chat, orchestration or workflow scope",
    },
}

SCOPE_OWNERS = {
    "functions_orchestration_executor.py": 1,
    "functions_workflow_runner.py": 1,
}

# Every module that deletes a whole conversation, and how many places mark its usage items.
CONVERSATION_DELETES = {
    "functions_collaboration.py": 1,
    "functions_retention_policy.py": 1,
    "route_backend_conversations.py": 2,
}
CONVERSATION_DELETES_WITHOUT_USE = {
    "functions_simplechat_operations.py": "removes a fork that failed before anyone used it",
    "route_backend_control_center.py": "legacy group conversations, which no turn records",
}
CONVERSATION_CONTAINERS = {
    "cosmos_conversations_container", "cosmos_group_conversations_container",
}


def call_name(node):
    return getattr(node.func, "id", None) or getattr(node.func, "attr", None)


def parsed_modules():
    for path in sorted(APP.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        yield path.relative_to(APP).as_posix(), text


def calls(names):
    found = {name: Counter() for name in names}
    for module, text in parsed_modules():
        if any(name in text for name in names):
            for node in ast.walk(ast.parse(text)):
                if isinstance(node, ast.Call) and call_name(node) in found:
                    found[call_name(node)][module] += 1
    return found


@pytest.fixture(scope="module")
def found():
    return calls([*RETRIEVAL_CALLERS, "workspace_usage_scope", "mark_conversation_usage_state", "delete_item"])


@pytest.mark.parametrize("name", RETRIEVAL_CALLERS)
def test_every_retrieval_caller_was_reviewed(found, name):
    assert set(found[name]) == set(RETRIEVAL_CALLERS[name])


def test_run_scopes_are_opened(found):
    assert dict(found["workspace_usage_scope"]) == SCOPE_OWNERS


def test_every_conversation_delete_marks_its_items(found):
    assert dict(found["mark_conversation_usage_state"]) == CONVERSATION_DELETES
    deleting = set()
    for module in found["delete_item"]:
        for node in ast.walk(ast.parse((APP / module).read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Call) and call_name(node) == "delete_item"
                and isinstance(node.func, ast.Attribute)
                and getattr(node.func.value, "id", None) in CONVERSATION_CONTAINERS
            ):
                deleting.add(module)
    assert deleting <= set(CONVERSATION_DELETES) | set(CONVERSATION_DELETES_WITHOUT_USE)


def test_both_retrieval_layers_record():
    search = (APP / "functions_search.py").read_text(encoding="utf-8")
    service = (APP / "functions_search_service.py").read_text(encoding="utf-8")
    assert search.count("    note_document_use(") == 2, "fresh and cached results"
    assert service.count("    note_document_context_use(") == 2, "chunk reads and inspections"
