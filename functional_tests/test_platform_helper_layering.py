#!/usr/bin/env python3
# test_platform_helper_layering.py
"""
Functional test for the shared helpers that no longer import the modules built on them.
Version: 1.0.327
Implemented in: 1.0.236

This test ensures that the document access checks, the mixed-source reader, the endpoint routing
rules, the file exports and the conversation capabilities share one copy of every moved definition
with the modules they came from, that none of them is on the import layering allow-list as an
importer, and that the new base modules load nothing above the base band.
"""

import ast
import importlib
import json
from pathlib import Path
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
sys.path.insert(0, str(APP))

LOWER_MODULES = {
    "content_screening.access", "functions_artifact_publication_readiness", "functions_export_visuals",
    "functions_generated_file_exports", "functions_mixed_source_orchestration", "functions_model_endpoint_urls",
    "functions_orchestration_conversation_capabilities",
}
# Each new module, and the module that still hands its public definitions on. None: every caller
# imports the new module, because the old one now sits below it.
MOVED = {
    "functions_analysis_source_contract": "functions_analysis_access",
    "functions_chat_checked_history": "functions_chat_content_review",
    "functions_collaboration_participation": "functions_collaboration",
    "functions_document_locations": "functions_documents",
    "functions_docx_markdown": "functions_simplechat_operations",
    "functions_export_visual_markup": "functions_export_visuals",
    "functions_model_endpoint_inference": "functions_model_endpoint_validation",
    "functions_conversation_send_approvals": None,
    "functions_conversation_send_contract": None,
    "functions_document_origin": None,
    "functions_workflow_conversation_sends": None,
    "content_screening.history": None,
}
BASE_MODULES = (
    "functions_analysis_source_contract", "functions_conversation_send_contract", "functions_document_origin",
    "functions_docx_markdown", "functions_export_visual_markup", "functions_model_endpoint_inference",
)


def read_layers():
    return json.loads((ROOT / "functional_tests" / "import_layers.json").read_text(encoding="utf-8"))


def module_tree(name):
    return ast.parse((APP / (name.replace(".", "/") + ".py")).read_text(encoding="utf-8"))


def defined_names(name):
    found = set()
    for node in module_tree(name).body:
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
            found.add(node.name)
        elif isinstance(node, ast.Assign):
            found |= {target.id for target in node.targets if isinstance(target, ast.Name)}
    return found - {"__all__"}


@pytest.mark.parametrize("new,old", sorted((new, old) for new, old in MOVED.items() if old))
def test_the_old_module_defines_no_second_copy(new, old):
    """An exception or a constant defined twice would never match its other copy."""
    moved = defined_names(new)
    assert moved
    assert not moved & defined_names(old)
    imported = {
        alias.name for node in module_tree(old).body
        if isinstance(node, ast.ImportFrom) and node.module == new for alias in node.names
    }
    assert imported, f"{old} no longer imports {new}"
    assert imported <= moved


@pytest.mark.parametrize("new,old", [
    ("functions_analysis_source_contract", "functions_analysis_access"),
    ("functions_export_visual_markup", "functions_export_visuals"),
    ("functions_model_endpoint_inference", "functions_model_endpoint_validation"),
])
def test_the_old_module_hands_out_the_same_objects(new, old):
    contract, holder = importlib.import_module(new), importlib.import_module(old)
    shared = [name for name in defined_names(new) if hasattr(holder, name)]
    assert shared
    for name in shared:
        assert getattr(holder, name) is getattr(contract, name), f"{old}.{name} is a second copy"


def test_every_stage_module_is_banded_and_no_lower_module_has_an_allowed_link():
    layers = read_layers()
    assert set(MOVED) <= set(layers["modules"])
    # The guard has no allow-list since stage 9; an upward link fails test_import_layering.
    assert "allowed_links" not in layers


def test_the_routing_error_is_the_validation_error():
    """Routing raises the error the endpoint routes catch from the validation module."""
    import functions_model_endpoint_urls as urls
    import functions_model_endpoint_validation as validation

    assert isinstance(urls._validation_error("No."), validation.ModelEndpointValidationError)


@pytest.mark.parametrize("name", BASE_MODULES)
def test_the_base_modules_load_only_base_modules(name):
    script = (
        "import sys; sys.path.insert(0, sys.argv[1]); __import__(sys.argv[2]); "
        "from pathlib import Path; root = Path(sys.argv[1]).resolve(); "
        "print('\\n'.join(sorted(n for n, m in sys.modules.items() if getattr(m, '__file__', None) "
        "and Path(m.__file__).resolve().is_relative_to(root))))"
    )
    completed = subprocess.run(
        [sys.executable, "-c", script, str(APP), name], capture_output=True, text=True, check=False,
    )
    assert completed.returncode == 0, completed.stderr[-2000:]
    loaded = completed.stdout.split()
    assert name in loaded
    bands = read_layers()["modules"]
    assert {module: bands.get(module) for module in loaded if bands.get(module) != "base"} == {}


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
