#!/usr/bin/env python3
"""
Functional test for the medium-severity code scanning fixes.
Version: 1.0.105
Implemented in: 1.0.105

This test ensures that routes no longer send an unexpected exception's text to the
browser, that the bulk document endpoints report fixed per-document messages, that the
chat fetch URLs encode the conversation ID, that the V2 draft rebase refuses prototype
path segments, and that every flagged workflow sets its token permissions.
"""

import ast
import os
import sys
import types
from unittest import mock

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
APP_ROOT = os.path.join(REPO_ROOT, 'application', 'single_app')

FIXED_FILES = [
    'functions_documents.py',
    'route_backend_control_center.py',
    'route_backend_conversation_export.py',
    'route_backend_documents.py',
    'route_backend_feedback.py',
    'route_backend_group_documents.py',
    'route_backend_groups.py',
    'route_backend_public_documents.py',
    'route_backend_public_workspaces.py',
    'route_backend_retention_policy.py',
    'route_backend_safety.py',
    'route_backend_settings.py',
    'route_backend_user_agreement.py',
    'route_backend_v2.py',
    'route_enhanced_citations.py',
    'route_external_public_documents.py',
    'route_frontend_chats.py',
]

# Admin connection tests report the service's own error so an administrator can see why
# a connection failed. They are the only handlers in these files allowed to return it.
ADMIN_CONNECTION_TESTS = {
    '_test_enhanced_citations_storage_connection',
    '_test_multimodal_vision_connection',
    '_test_gpt_connection',
    '_test_redis_connection',
    '_test_safety_connection',
    '_test_azure_ai_search_connection',
    '_test_content_understanding_connection',
    'run_admin_settings_connection_test',
}

WORKFLOWS = [
    'xss-sink-check.yml',
    'swagger-route-check.yml',
    'release-notes-check.yml',
    'python-syntax-check.yml',
    'enforce-branch-flow.yml',
    'docker_image_publish.yml',
    'docker_image_publish_nadoyle.yml',
    'broken-access-control-full-scan.yml',
    'broken-access-control-check.yml',
]


def read(*parts):
    with open(os.path.join(REPO_ROOT, *parts), encoding='utf-8') as handle:
        return handle.read()


def is_broad_handler(handler):
    handler_type = handler.type
    if handler_type is None:
        return True
    names = handler_type.elts if isinstance(handler_type, ast.Tuple) else [handler_type]
    return any(isinstance(name, ast.Name) and name.id in ('Exception', 'BaseException') for name in names)


def uses_name(node, name):
    return any(isinstance(child, ast.Name) and child.id == name for child in ast.walk(node))


def exception_text_responses(source):
    """Return (function, line) for each jsonify(...) in a broad handler that uses the exception."""
    tree = ast.parse(source)
    functions = [node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]
    found = []
    for handler in ast.walk(tree):
        if not isinstance(handler, ast.ExceptHandler) or not handler.name or not is_broad_handler(handler):
            continue
        enclosing = [fn for fn in functions if fn.lineno <= handler.lineno <= fn.end_lineno]
        function_name = max(enclosing, key=lambda fn: fn.lineno).name if enclosing else '<module>'
        for statement in handler.body:
            for node in ast.walk(statement):
                if (
                    isinstance(node, ast.Call)
                    and getattr(node.func, 'id', '') == 'jsonify'
                    and uses_name(node, handler.name)
                ):
                    found.append((function_name, node.lineno))
    return found


def test_routes_do_not_return_unexpected_exception_text():
    """No broad except handler in the fixed files returns its exception in a response."""
    print("Testing route exception responses...")
    leaks = []
    for file_name in FIXED_FILES:
        source = read('application', 'single_app', file_name)
        for function_name, line in exception_text_responses(source):
            if function_name not in ADMIN_CONNECTION_TESTS:
                leaks.append(f'{file_name}:{line} ({function_name})')
    assert not leaks, f'Exception text still reaches a response: {leaks}'

    # The handler fixed by hand in the workspace identities routes.
    identities = read('application', 'single_app', 'route_backend_workspace_identities.py')
    assert 'return _error(str(error), 500)' not in identities
    assert "log_route_exception('workspace_identities', error)" in identities
    print("Test passed!")
    return True


def test_bulk_and_helper_messages_are_fixed():
    """Per-document and helper error messages no longer carry exception text."""
    print("Testing bulk endpoint and helper messages...")
    checks = {
        'route_backend_documents.py': ["'message': str(delete_error)", "'error': str(e)})", 'temporary file for {original_filename}: {e}'],
        'route_backend_group_documents.py': ["'error': str(e)})", "'error': str(doc_error)", 'temporary file for {original_filename}: {e}'],
        'route_backend_public_documents.py': ["'error': str(e)})", "'error': str(doc_error)", "Failed save tmp for {orig}: {e}"],
        'route_external_public_documents.py': ['temporary file for {original_filename}: {e}'],
        'route_backend_control_center.py': ["'error': str(e)\n", ": {str(e)}'}", ": {str(del_e)}'}"],
        'route_backend_agents.py': ["'error': str(exc),"],
        'functions_documents.py': ["'error': str(delete_error)"],
        'functions_retention_policy.py': ["results['errors'].append(str(e))"],
        'functions_authentication.py': ['during token validation: {e}'],
    }
    for file_name, unsafe_snippets in checks.items():
        source = read('application', 'single_app', file_name)
        for snippet in unsafe_snippets:
            assert snippet not in source, f'{file_name} still contains {snippet!r}'
    print("Test passed!")
    return True


def test_log_route_exception_logs_traceback():
    """log_route_exception records the exception and its type at error level."""
    print("Testing log_route_exception...")
    captured = {}

    def fake_log_event(message, extra=None, level=None, exceptionTraceback=None, **_kwargs):
        captured.update(message=message, extra=extra, level=level, traceback=exceptionTraceback)

    stub = types.ModuleType('functions_appinsights')
    stub.log_event = fake_log_event
    sys.path.insert(0, APP_ROOT)
    sys.modules.pop('functions_route_errors', None)
    try:
        with mock.patch.dict(sys.modules, {'functions_appinsights': stub}):
            import functions_route_errors
            try:
                raise KeyError('cosmos-secret-detail')
            except KeyError as exc:
                functions_route_errors.log_route_exception('api_example', exc, extra={'document_id': 'doc-1'})
    finally:
        sys.modules.pop('functions_route_errors', None)
        sys.path.remove(APP_ROOT)

    import logging
    assert captured['message'].startswith('[ROUTE_ERROR] api_example: ')
    assert 'cosmos-secret-detail' in captured['message']
    assert captured['extra'] == {'document_id': 'doc-1', 'exception_type': 'KeyError'}
    assert captured['level'] == logging.ERROR
    assert captured['traceback'] is True
    print("Test passed!")
    return True


def test_front_end_and_workflow_fixes():
    """Chat fetch URLs encode IDs, setPath refuses prototype keys, and workflows set permissions."""
    print("Testing front-end and workflow fixes...")
    for file_name in ('chat-conversations.js', 'chat-collaboration.js'):
        source = read('application', 'single_app', 'static', 'js', 'chat', file_name)
        assert 'conversations/${conversationId}' not in source, file_name
        assert 'conversations/${encodeURIComponent(conversationId)}' in source

    rebase = read('application', 'v2_ui', 'src', 'lib', 'rebaseDraft.ts')
    assert "const UNSAFE_PATH_KEYS = new Set(['__proto__', 'constructor', 'prototype']);" in rebase
    assert 'keys.some((key) => UNSAFE_PATH_KEYS.has(key))' in rebase

    for workflow in WORKFLOWS:
        source = read('.github', 'workflows', workflow)
        assert '\npermissions:\n  contents: read\n' in source, workflow
    assert 'pull-requests: write' in read('.github', 'workflows', 'release-notes-check.yml')
    print("Test passed!")
    return True


if __name__ == "__main__":
    results = [
        test_routes_do_not_return_unexpected_exception_text(),
        test_bulk_and_helper_messages_are_fixed(),
        test_log_route_exception_logs_traceback(),
        test_front_end_and_workflow_fixes(),
    ]
    sys.exit(0 if all(results) else 1)
