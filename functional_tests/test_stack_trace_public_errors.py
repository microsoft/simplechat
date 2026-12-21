#!/usr/bin/env python3
# test_stack_trace_public_errors.py
"""
Functional test for the stack-trace exposure fix (public error messages).
Version: 1.0.312
Implemented in: 1.0.312

This test ensures that:
- a public error keeps its message for the person and is still caught as the built-in type;
- any other error gets the handler's fixed sentence, and its detail goes to log_event;
- every handler CodeQL flagged, and every collaboration route handler for the built-in
  types, returns public_error_message instead of the exception text;
- the domain modules raise only the public classes of ValueError, PermissionError and
  LookupError;
- the document reprocess check no longer puts the storage error text in its message;
- the test helper that supplies these names loads first in a fresh process, with no path set up.
"""

import ast
import os
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
sys.path.insert(0, str(APP))

import public_errors  # noqa: E402

GENERIC = {"ValueError", "LookupError", "PermissionError"}
DOMAIN_MODULES = [
    "collaboration_models", "functions_artifact_publication", "functions_collaboration",
    "functions_collaboration_participation", "functions_group", "functions_simplechat_operations",
    "route_backend_collaboration", "route_backend_feedback", "route_backend_workflows",
    "route_frontend_chats",
]
# The handlers CodeQL flagged outside the collaboration route, by the route function they sit in.
FLAGGED = {
    "route_backend_feedback": ["feedback_review_export"],
    "route_backend_group_documents": [
        "api_approve_group_generated_artifact", "api_deny_group_generated_artifact",
        "api_cancel_group_generated_artifact",
    ],
    "route_backend_public_documents": [
        "api_approve_public_generated_artifact", "api_deny_public_generated_artifact",
        "api_cancel_public_generated_artifact",
    ],
    "route_backend_groups": ["api_create_group"],
    "route_backend_workflows": ["resume_failed_user_workflow_items", "resume_failed_group_workflow_items"],
    "route_frontend_chats": ["upload_file"],
}


def _tree(name):
    return ast.parse((APP / f"{name}.py").read_text(encoding="utf-8"))


def _handler_types(handler):
    nodes = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    return {ast.unparse(node) for node in nodes}


def _returns_exception_text(handler):
    for node in ast.walk(handler):
        if isinstance(node, ast.Return) and node.value is not None:
            for call in ast.walk(node.value):
                if (isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id == "str"
                        and call.args and isinstance(call.args[0], ast.Name) and call.args[0].id == handler.name):
                    return True
    return False


@pytest.mark.parametrize("error_class, builtin", [
    (public_errors.PublicValueError, ValueError),
    (public_errors.PublicLookupError, LookupError),
    (public_errors.PublicPermissionError, PermissionError),
])
def test_a_public_error_keeps_its_message_and_its_builtin_type(error_class, builtin, monkeypatch):
    logged = []
    monkeypatch.setattr(public_errors, "log_event", lambda *args, **kwargs: logged.append(args))
    error = error_class("Only group owners can do this.")
    if not isinstance(error, builtin):
        raise AssertionError(f"{error_class.__name__} is not caught as {builtin.__name__}")
    if public_errors.public_error_message(error, "Fixed.") != "Only group owners can do this.":
        raise AssertionError("A public error lost its message")
    if logged:
        raise AssertionError("A public error was logged as hidden")


def test_any_other_error_gets_the_fixed_sentence_and_is_logged(monkeypatch):
    logged = []
    monkeypatch.setattr(public_errors, "log_event", lambda message, extra=None, **kwargs: logged.append(extra))
    error = ValueError("Traceback: connection string AccountKey=secret")
    message = public_errors.public_error_message(error, "This request could not be completed.", context="route")
    if message != "This request could not be completed.":
        raise AssertionError(f"A library error reached the person: {message}")
    if not logged or logged[0]["error"] != str(error) or logged[0]["context"] != "route":
        raise AssertionError(f"The hidden error was not logged with its detail: {logged}")


def test_review_request_errors_are_public():
    source = (APP / "functions_review_center.py").read_text(encoding="utf-8")
    if "class ReviewRequestError(PublicError, ValueError):" not in source:
        raise AssertionError("ReviewRequestError is not a public error")


def test_collaboration_route_handlers_never_return_exception_text():
    leaks = [
        handler.lineno for handler in ast.walk(_tree("route_backend_collaboration"))
        if isinstance(handler, ast.ExceptHandler) and handler.name and handler.type is not None
        and _handler_types(handler) <= GENERIC and _returns_exception_text(handler)
    ]
    if leaks:
        raise AssertionError(f"Collaboration handlers still return exception text at lines {leaks}")


@pytest.mark.parametrize("module, function_name", [
    (module, name) for module, names in FLAGGED.items() for name in names
])
def test_flagged_handlers_return_the_public_message(module, function_name):
    tree = _tree(module)
    function = next(
        node for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == function_name
    )
    handlers = [
        node for node in ast.walk(function)
        if isinstance(node, ast.ExceptHandler) and node.name and node.type is not None
        and _handler_types(node) <= GENERIC
    ]
    if not handlers:
        raise AssertionError(f"{function_name} has no handler for the built-in types")
    for handler in handlers:
        if _returns_exception_text(handler):
            raise AssertionError(f"{function_name} returns exception text at line {handler.lineno}")
    if "public_error_message(" not in ast.unparse(function):
        raise AssertionError(f"{function_name} does not use public_error_message")


@pytest.mark.parametrize("module", DOMAIN_MODULES)
def test_domain_modules_raise_only_public_builtin_errors(module):
    raised = [
        node.lineno for node in ast.walk(_tree(module))
        if isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call)
        and isinstance(node.exc.func, ast.Name) and node.exc.func.id in GENERIC
    ]
    if raised:
        raise AssertionError(f"{module} raises built-in errors at lines {raised}")


def test_reprocess_check_does_not_return_the_storage_error():
    source = (APP / "functions_documents.py").read_text(encoding="utf-8")
    if 'f"Unable to validate stored source file: {str(e)}"' in source:
        raise AssertionError("The reprocess check returns the storage error text")


@pytest.mark.parametrize("optimized", [False, True], ids=["normal", "optimized"])
@pytest.mark.parametrize("module", ["public_error_names", "agent_delegation", "app_source"])
def test_the_name_helper_loads_first_in_a_fresh_process(module, optimized):
    """A probe can import these before anything has put the application on the path."""
    probe = (
        "import sys\n"
        "if any('single_app' in entry for entry in sys.path):\n"
        "    raise SystemExit('the probe started with the application on its path')\n"
        f"import test_support.{module}\n"
        "from test_support.public_error_names import add_public_error_names\n"
        "if 'PublicValueError' not in add_public_error_names({}):\n"
        "    raise SystemExit('the names were not added')\n"
    )
    environment = {key: value for key, value in os.environ.items() if key not in {"PYTHONPATH", "PYTHONOPTIMIZE"}}
    result = subprocess.run(
        [sys.executable, *(["-O"] if optimized else []), "-c", probe],
        cwd=ROOT / "functional_tests", env=environment, capture_output=True, text=True, timeout=120,
    )
    if result.returncode != 0:
        raise AssertionError(result.stdout + result.stderr)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
