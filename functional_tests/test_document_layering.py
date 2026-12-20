#!/usr/bin/env python3
# test_document_layering.py
"""
Functional test for import layering part C: document search, source discovery and provenance.
Version: 1.0.404
Implemented in: 1.0.304

This test ensures that search and source discovery read the revision-family and tag-filter helpers
from modules below functions_documents, that functions_documents stamps origins through
functions_document_origin and receives provenance's summary reader from the route instead of
importing provenance, that each moved definition has one copy, and that the eight links this change
removed stay off the import layering allow-list.
"""

import ast
import inspect
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
sys.path.insert(0, str(APP))
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

REMOVED_LINKS = [
    ["functions_document_provenance", "functions_collaboration"],
    ["functions_document_provenance", "functions_documents"],
    ["functions_document_provenance", "functions_group_document_access"],
    ["functions_document_provenance", "functions_group_workflows"],
    ["functions_document_provenance", "functions_personal_workflows"],
    ["functions_document_provenance", "functions_public_document_access"],
    ["functions_document_source_discovery", "functions_documents"],
    ["functions_search", "functions_documents"],
]
# New home: (the module it came from, the definitions that moved)
MOVED = {
    "functions_document_revisions": (
        "functions_documents",
        {"ARCHIVED_SCOPE_PREFIX", "DocumentMutationPropagationError", "_build_archived_scope_value",
         "_choose_current_document", "_document_revision_sort_key", "_execute_document_search_write",
         "_get_document_family_key", "_get_documents_container", "_has_persisted_blob_reference",
         "_normalize_document_enhanced_citations", "_query_accessible_documents", "_safe_int",
         "_search_indexing_results_succeeded", "_upsert_document_and_sync_access_index",
         "normalize_document_revision_families", "select_current_documents", "set_document_chunk_visibility"}),
    "functions_document_tag_filters": ("functions_documents", {"normalize_tag", "sanitize_tags_for_filter"}),
    "functions_document_origin": ("functions_document_provenance", {"_SERVER_TAG", "apply_document_provenance"}),
}
# Importers that still take a moved name through functions_documents, which imports it back for its
# own use. functions_workflow_runner belongs to another import layering part that edits it in parallel.
KEPT_IMPORTS = {("functions_workflow_runner", "select_current_documents")}


def _tree(name):
    return ast.parse((APP / f"{name.replace('.', '/')}.py").read_text(encoding="utf-8-sig"))


def _top_level_names(name):
    """The functions, classes and constants a module defines itself, not the names it imports."""
    names = set()
    for node in _tree(name).body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names |= {target.id for target in targets if isinstance(target, ast.Name)}
    return names


def _imports(name):
    nodes = list(ast.walk(_tree(name)))
    modules = {node.module for node in nodes if isinstance(node, ast.ImportFrom)} | {
        alias.name for node in nodes if isinstance(node, ast.Import) for alias in node.names
    }
    modules |= {
        node.args[0].value for node in nodes
        if isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", None)) == "import_module"
        and node.args and isinstance(node.args[0], ast.Constant)
    }
    return modules


def test_the_removed_links_stay_off_the_allow_list():
    layers = json.loads((ROOT / "functional_tests" / "import_layers.json").read_text(encoding="utf-8"))
    # The guard has no allow-list since stage 9; an upward link fails test_import_layering.
    assert "allowed_links" not in layers


def test_search_and_source_discovery_do_not_import_functions_documents():
    for module in ("functions_search", "functions_document_source_discovery"):
        assert "functions_documents" not in _imports(module), module


def test_functions_documents_does_not_import_provenance():
    assert "functions_document_provenance" not in _imports("functions_documents")


def test_the_new_modules_import_neither_end_of_a_removed_link():
    for module in ("functions_document_revisions", "functions_document_tag_filters"):
        assert _imports(module).isdisjoint({"functions_documents", "functions_search", "functions_document_provenance"})


@pytest.mark.parametrize("module", sorted(MOVED))
def test_each_moved_definition_has_one_copy(module):
    """An error class defined twice would not be caught by a handler that names its other copy."""
    came_from, names = MOVED[module]
    assert names <= _top_level_names(module)
    assert names.isdisjoint(_top_level_names(came_from))
    assert came_from not in _imports(module)


def test_no_module_imports_a_moved_name_through_its_old_module():
    """A patch of the old module's copy would not reach a caller that uses the new module."""
    found = []
    for path in sorted(APP.rglob("*.py")):
        stem = path.relative_to(APP).with_suffix("").as_posix().replace("/", ".")
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig"))):
            if not isinstance(node, ast.ImportFrom):
                continue
            for module, (came_from, names) in MOVED.items():
                if node.module == came_from and stem not in (module, came_from):
                    found += [(stem, alias.name) for alias in node.names if alias.name in names]
    assert set(found) <= KEPT_IMPORTS, sorted(set(found) - KEPT_IMPORTS)


def test_get_document_receives_the_summary_reader_from_its_caller():
    """The personal route passes provenance's reader; functions_documents never imports it."""
    node = next(
        node for node in _tree("functions_documents").body
        if isinstance(node, ast.FunctionDef) and node.name == "get_document"
    )
    arguments = node.args
    names = [argument.arg for argument in arguments.args]
    assert "origin_summary_reader" in names and "include_origin_summary" not in names
    default = arguments.defaults[names.index("origin_summary_reader") - (len(names) - len(arguments.defaults))]
    assert isinstance(default, ast.Constant) and default.value is None


def test_the_moved_tag_filter_behaves_as_before():
    from functions_document_tag_filters import normalize_tag, sanitize_tags_for_filter

    assert normalize_tag("  Mixed-Case ") == "mixed-case"
    assert sanitize_tags_for_filter("good, b@d,Good,x) or true") == ["good"]
    assert sanitize_tags_for_filter(None) == []
    assert inspect.signature(sanitize_tags_for_filter).parameters.keys() == {"raw_tags"}


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
