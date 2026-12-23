#!/usr/bin/env python3
# test_orchestration_failure_vocabulary_leaf.py
"""
Functional test for the failure vocabulary and execution-check scope leaf modules.
Version: 1.0.425
Implemented in: 1.0.181

This test ensures that the provider-condition policy, the model-failure helpers and the
orchestration results module stay out of the application's large import cycle (CodeQL
py/cyclic-import on the Development to Staging PR): the failure vocabulary lives in
functions_orchestration_failures and the shared execution checks in
functions_execution_check_scope, neither of which imports orchestration modules, and the
schema module still binds the very same failure names for its readers.
"""

import ast
import importlib
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
sys.path.insert(0, str(APP))

FAILURE_NAMES = (
    "LEGACY_PLAN_MESSAGE", "LEGACY_PLAN_CODE", "FAILURE_CONTRACT_VERSION", "ANSWER_STATES_GAP_CODE",
    "FAILURE_MESSAGES", "M365_STEP_FAILURE_CODES", "EXCEPTION_FAILURE_CODES", "INTEGRATION_CAPABILITIES",
    "CALCULATION_CAUSES", "build_failure", "safe_failure", "TRANSIENT_FAILURE_CODES",
    "RATE_LIMIT_FAILURE_CODES", "RATE_LIMIT_RETRY_WAIT_SECONDS", "TRANSIENT_PROVIDER_STATUSES",
    "MAX_PROVIDER_RETRY_AFTER_SECONDS", "failure_is_transient", "transient_retry_wait_seconds",
)


def _imported_modules(file_name):
    """Every module a file imports, at module level or inside a function."""
    tree = ast.parse((APP / file_name).read_text(encoding="utf-8"))
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


def test_leaf_modules_import_no_orchestration_module():
    """The two leaves import only the standard library and modules outside the cycle."""
    print("Testing the leaf modules' imports...")
    # The standard library's hashlib, json and re hold a failure's subject digest (from 1.0.189).
    # functions_call_outcomes holds the call outcome names (from 1.0.316) and what a request came to
    # (from 1.0.425); it imports the standard library only.
    assert _imported_modules("functions_orchestration_failures.py") == {
        "blob_container_readiness", "functions_call_outcomes", "functions_m365_operations",
        "hashlib", "json", "re",
    }
    assert _imported_modules("functions_call_outcomes.py") == {"datetime", "hashlib", "json", "re"}
    assert _imported_modules("functions_execution_check_scope.py") == {
        "contextlib", "contextvars", "threading",
    }
    print("Test passed!")


def test_policy_and_results_modules_do_not_import_the_schema_or_store():
    """The imports that closed the cycles are gone."""
    print("Testing the provider and results modules' imports...")
    for file_name in ("functions_provider_conditions.py", "functions_orchestration_model_failures.py"):
        imported = _imported_modules(file_name)
        assert "functions_orchestration_schema" not in imported, file_name
        assert "functions_orchestration_failures" in imported, file_name
    results = _imported_modules("functions_orchestration_results.py")
    assert "functions_workflow_result_store" not in results
    assert "functions_execution_check_scope" in results
    print("Test passed!")


def test_model_failures_imports_the_policy_one_way():
    """CodeQL py/import-and-import-from: the policy module is read only through from-imports."""
    tree = ast.parse((APP / "functions_orchestration_model_failures.py").read_text(encoding="utf-8"))
    plain = [
        alias.name for node in ast.walk(tree) if isinstance(node, ast.Import)
        for alias in node.names if alias.name == "functions_provider_conditions"
    ]
    assert plain == []


def test_policy_loads_without_the_schema():
    """Importing the policy and the model-failure helpers never loads the plan schema."""
    print("Testing that the policy loads alone...")
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]);"
        "import functions_provider_conditions, functions_orchestration_failures,"
        " functions_execution_check_scope;"
        "print('functions_orchestration_schema' in sys.modules)"
    )
    result = subprocess.run(
        [sys.executable, "-c", code, str(APP)], capture_output=True, text=True, timeout=120, check=True,
    )
    assert result.stdout.strip().splitlines()[-1] == "False", result.stdout
    print("Test passed!")


def test_failure_names_behave_as_before():
    """The leaf's failures are the application-owned failures the schema made."""
    failures = importlib.import_module("functions_orchestration_failures")
    for name in FAILURE_NAMES:
        assert hasattr(failures, name), name
    made = failures.build_failure("provider_http_error", provider_status=503, retry_after_seconds=30, step_id="s1")
    assert made == {
        "code": "provider_http_error", "message": "The service used by this step returned HTTP 503.",
        "step_id": "s1", "provider_status": 503, "retry_after_seconds": 30,
    }
    assert failures.build_failure("no_such_code")["code"] == "step_failed"
    assert failures.failure_is_transient(made)
    assert failures.transient_retry_wait_seconds(made, 5) == 30
    assert failures.transient_retry_wait_seconds({"code": "provider_rate_limited"}, 5) == (
        failures.RATE_LIMIT_RETRY_WAIT_SECONDS
    )
    assert failures.FAILURE_MESSAGES[failures.LEGACY_PLAN_CODE] == failures.LEGACY_PLAN_MESSAGE


def test_schema_binds_the_same_failure_objects():
    """The schema's failure names are the leaf's objects, so its readers are unchanged."""
    source = (APP / "functions_orchestration_schema.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    bound = {}
    for node in tree.body:
        if (
            isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
            and isinstance(node.value, ast.Attribute) and isinstance(node.value.value, ast.Name)
            and node.value.value.id == "orchestration_failures"
        ):
            bound[node.targets[0].id] = node.value.attr
    assert bound == {name: name for name in FAILURE_NAMES}
    for name in FAILURE_NAMES:
        assert f"\ndef {name}(" not in source and f"\n{name} = (" not in source, name


if __name__ == "__main__":
    tests = [
        test_leaf_modules_import_no_orchestration_module,
        test_policy_and_results_modules_do_not_import_the_schema_or_store,
        test_model_failures_imports_the_policy_one_way,
        test_policy_loads_without_the_schema,
        test_failure_names_behave_as_before,
        test_schema_binds_the_same_failure_objects,
    ]
    for test in tests:
        test()
    print("All failure vocabulary leaf checks passed.")
    sys.exit(0)
