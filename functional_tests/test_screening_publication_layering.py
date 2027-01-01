#!/usr/bin/env python3
# test_screening_publication_layering.py
"""
Functional test for import layering part C: screening publication receives the document helpers.
Version: 1.0.327
Implemented in: 1.0.305

This test ensures that content_screening.publication does not import functions_documents, that its
three entry points take the document helpers as a required keyword with no default, that
functions_documents passes itself to each of them, and that the removed link stays off the import
layering allow-list.
"""

import ast
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

REMOVED_LINK = ["content_screening.publication", "functions_documents"]
ENTRY_POINTS = ("publish_document", "source_bytes", "existing_chunks")
WRAPPERS = {
    "_publish_screened_document": "publish_document",
    "_get_screening_source_bytes": "source_bytes",
    "_get_screening_existing_chunks": "existing_chunks",
}


def _tree(relative):
    return ast.parse((APP / relative).read_text(encoding="utf-8-sig"))


def _functions(tree):
    return {
        node.name: node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }


def test_the_removed_link_stays_off_the_allow_list():
    layers = json.loads((ROOT / "functional_tests" / "import_layers.json").read_text(encoding="utf-8"))
    # The guard has no allow-list since stage 9; an upward link fails test_import_layering.
    assert "allowed_links" not in layers


def test_publication_does_not_import_functions_documents():
    tree = _tree("content_screening/publication.py")
    imported = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    imported |= {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
    assert "functions_documents" not in imported
    assert "_document_helpers" not in _functions(tree)


@pytest.mark.parametrize("name", ENTRY_POINTS)
def test_entry_points_require_the_document_helpers(name):
    """A call without the helpers raises TypeError instead of reaching for an import."""
    arguments = _functions(_tree("content_screening/publication.py"))[name].args
    names = [argument.arg for argument in arguments.kwonlyargs]
    assert "document_helpers" in names
    assert arguments.kw_defaults[names.index("document_helpers")] is None


@pytest.mark.parametrize("wrapper", sorted(WRAPPERS))
def test_functions_documents_passes_itself(wrapper):
    node = _functions(_tree("functions_documents.py"))[wrapper]
    calls = [
        call for call in ast.walk(node)
        if isinstance(call, ast.Call) and getattr(call.func, "id", None) == WRAPPERS[wrapper]
    ]
    assert len(calls) == 1
    passed = {keyword.arg: ast.unparse(keyword.value) for keyword in calls[0].keywords}
    assert passed["document_helpers"] == "sys.modules[__name__]"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
