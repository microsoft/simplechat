#!/usr/bin/env python3
# test_workflow_result_layering.py
"""
Functional test for the workflow result readers that no longer import the modules above them.
Version: 1.0.327
Implemented in: 1.0.274

This test ensures that the definitions moved below the workflow result readers, the loop and Repeat
until modules, saved analysis, the file deliverables and the publication module have one copy, that
the moved modules do not import the module they came from, and that none of the split modules is on
the import layering allow-list as an importer.
"""

import ast
import json
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
# New home: (the module it came from, the functions and classes that moved)
MOVED = {
    "functions_artifact_publication_access": (
        "functions_artifact_publication", {"authorize_publication_status_read"}),
    "functions_saved_analysis_input": (
        "functions_saved_analysis",
        {"SavedAnalysisInput", "_final_records", "_load_section", "_public_analysis_evidence"}),
    "functions_workflow_collection_contract": ("functions_workflow_collect", {"_CollectionContract"}),
    "functions_workflow_definition_contract": ("functions_workflow_bindings", {"WorkflowInputError"}),
    "functions_workflow_file_card": ("functions_workflow_deliverables", {"workflow_file_card"}),
    "functions_workflow_file_output": (
        "functions_workflow_deliverables",
        {"_registry_entry", "_text", "normalize_workflow_file_output", "workflow_file_request",
         "workflow_file_source_kind"}),
    "functions_workflow_loop_proofs": (
        "functions_workflow_iterations",
        {"_item_digest", "_item_id", "_selectors", "frozen_item_receipt", "iteration_path_proofs",
         "load_frozen_loop", "loop_execution_identity", "read_frozen_item"}),
    "functions_workflow_repeat_proofs": (
        "functions_workflow_repeat_state",
        {"_check_source", "_selectors", "_transition", "load_repeat_admission", "load_repeat_head",
         "load_repeat_state", "repeat_identity", "repeat_iteration_receipt", "repeat_node",
         "validate_repeat_source_receipt"}),
    "functions_workflow_result_sections": (
        "functions_workflow_results",
        {"WorkflowResultNotReadyError", "_encoded_result_size", "_json_copy", "_require_completed_result",
         "_save_record_pages", "iter_result_records", "persist_result_sections",
         "public_analysis_validation", "read_result_records", "require_readable_analysis_result"}),
}
IMPORTERS = {
    "functions_workflow_conversation_references", "functions_workflow_deliverables",
    "functions_workflow_node_results", "functions_workflow_repeat_state",
    "functions_workflow_result_reader", "functions_workflow_results",
}


def _tree(name):
    return ast.parse((APP / f"{name}.py").read_text(encoding="utf-8-sig"))


def _definitions(name):
    return {
        node.name for node in _tree(name).body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    }


@pytest.mark.parametrize("module", sorted(MOVED))
def test_each_moved_definition_has_one_copy(module):
    """An error class defined twice would not be caught by a handler that names its other copy."""
    came_from, names = MOVED[module]
    assert names <= _definitions(module)
    assert names.isdisjoint(_definitions(came_from))


@pytest.mark.parametrize("module", sorted(MOVED))
def test_a_moved_module_does_not_import_where_it_came_from(module):
    imported = {node.module for node in ast.walk(_tree(module)) if isinstance(node, ast.ImportFrom)}
    imported |= {
        alias.name for node in ast.walk(_tree(module)) if isinstance(node, ast.Import) for alias in node.names
    }
    assert MOVED[module][0] not in imported


def test_these_modules_have_no_allowed_link():
    layers = json.loads((ROOT / "functional_tests" / "import_layers.json").read_text(encoding="utf-8"))
    # The guard has no allow-list since stage 9; an upward link fails test_import_layering.
    assert "allowed_links" not in layers


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
