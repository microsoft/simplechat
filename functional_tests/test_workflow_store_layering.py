#!/usr/bin/env python3
# test_workflow_store_layering.py
"""
Functional test for the workflow stores that no longer import the modules above them.
Version: 1.0.327
Implemented in: 1.0.235

This test ensures that the definitions, the journal, the runtime store, the result store and the
document selection share one copy of every moved definition with the modules they came from, that
the two functions passed in from above are required arguments with no fallback, and that none of
these modules is on the import layering allow-list as an importer.
"""

import importlib
import inspect
import json
from pathlib import Path
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
sys.path.insert(0, str(APP))

LOWER_MODULES = {
    "functions_workflow_definitions", "functions_workflow_document_selection", "functions_workflow_journal",
    "functions_workflow_result_store", "functions_workflow_runtime_store",
}
# Each contract, and the modules that held its definitions before they moved.
MOVED = {
    "functions_workflow_execution_context": ("functions_workflow_execution",),
    "functions_workflow_runtime_contract": ("functions_workflow_runtime_store", "functions_workflow_repeat_state"),
    "functions_workflow_definition_contract": ("functions_workflow_definitions", "functions_workflow_bindings"),
}


@pytest.mark.parametrize("contract_name", sorted(MOVED))
def test_the_old_modules_hand_out_the_same_objects(contract_name):
    """An exception or a context variable defined twice would never match its other copy."""
    contract = importlib.import_module(contract_name)
    old_modules = [importlib.import_module(name) for name in MOVED[contract_name]]
    own_names = [
        name for name, value in vars(contract).items()
        if getattr(value, "__module__", None) == contract_name or name.isupper() and not name.startswith("_")
    ]
    assert own_names
    for name in own_names:
        holders = [module for module in old_modules if hasattr(module, name)]
        assert holders, f"{name} is no longer importable from {MOVED[contract_name]}"
        for module in holders:
            assert getattr(module, name) is getattr(contract, name), f"{module.__name__}.{name} is a second copy"


def test_the_functions_passed_in_are_required():
    """A caller that leaves one out fails at once; nothing imports it instead."""
    from functions_workflow_document_selection import resolve_document_selection
    from functions_workflow_runtime_store import WorkflowRuntimeStore

    for function, name in (
        (WorkflowRuntimeStore.decide, "prepare_repeat_grant"),
        (WorkflowRuntimeStore.journal_decide, "prepare_repeat_grant"),
        (resolve_document_selection, "iter_documents"),
    ):
        parameter = inspect.signature(function).parameters[name]
        assert parameter.kind is inspect.Parameter.KEYWORD_ONLY
        assert parameter.default is inspect.Parameter.empty, f"{function.__qualname__} has a default {name}"


def test_the_lower_modules_have_no_allowed_link():
    layers = json.loads((ROOT / "functional_tests" / "import_layers.json").read_text(encoding="utf-8"))
    # The guard has no allow-list since stage 9; an upward link fails test_import_layering.
    assert "allowed_links" not in layers


@pytest.mark.parametrize("name", ["functions_workflow_execution_context", "functions_workflow_definition_contract"])
def test_the_base_contracts_load_no_application_module(name):
    script = (
        "import sys; sys.path.insert(0, sys.argv[1]); __import__(sys.argv[2]); "
        "from pathlib import Path; root = Path(sys.argv[1]).resolve(); "
        "print(sorted(n for n, m in sys.modules.items() if getattr(m, '__file__', None) "
        "and Path(m.__file__).resolve().is_relative_to(root)))"
    )
    completed = subprocess.run(
        [sys.executable, "-c", script, str(APP), name], capture_output=True, text=True, check=False,
    )
    assert completed.returncode == 0, completed.stderr[-2000:]
    assert completed.stdout.strip() == f"['{name}']"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
