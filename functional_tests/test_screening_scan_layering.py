#!/usr/bin/env python3
# test_screening_scan_layering.py
"""
Functional test for import layering part C: the screening scan pipeline moves above the service.
Version: 1.0.404
Implemented in: 1.0.309

This test ensures that the scan job lease fence sits below the screening repository and takes the
repository from its caller, that the scan pipeline, the job runner and the review decisions live in
content_screening.document_scans above the service, the jobs and the reviews, that the document
intake entry points live in functions_document_intake above functions_documents, that no moved
name is left behind at its old home, and that the four removed links stay off the allow-list.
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

REMOVED_LINKS = [
    ["content_screening.jobs", "content_screening.service"],
    ["content_screening.repository", "content_screening.jobs"],
    ["content_screening.service", "content_screening.reviews"],
    ["content_screening.service", "functions_documents"],
]
FENCE_ENTRY_POINTS = ("assert_scan_job_active", "checkpoint_scan_job_item", "_assert_authority")
MOVED = {
    "content_screening/job_fence.py": {
        "content_screening/jobs.py": [
            "PROCESSOR_CONTEXT", "ScreeningJobStopped", "assert_scan_job_active", "checkpoint_scan_job_item",
            "_source_fingerprint", "_assert_authority", "_assert_admission",
        ],
    },
    "content_screening/document_scans.py": {
        "content_screening/service.py": [
            "prepare_document_upload", "process_screened_upload", "inspect_scan", "publish_scan",
            "create_candidate_scan", "scan_existing_document", "reprocess_document", "delete_screened_document",
            "reconcile_scan_completion",
        ],
        "content_screening/jobs.py": [
            "create_scan_job", "request_scan_job_action", "run_scan_job", "check_due_scan_jobs_once",
        ],
        "content_screening/reviews.py": ["remediate_review", "decide_review"],
    },
    "functions_document_intake.py": {
        "functions_documents.py": [
            "process_document_upload_background", "process_document_reprocess_extraction_background",
            "queue_personal_workspace_upload_from_temp_file", "queue_group_workspace_upload_from_temp_file",
        ],
    },
    "content_screening/approval_review.py": {
        "content_screening/permissions.py": ["can_review_approval"],
    },
}
# The modules below the composer, and what none of them may reach.
LOWER_MODULES = (
    "content_screening/job_fence.py", "content_screening/repository.py", "content_screening/service.py",
    "content_screening/jobs.py", "content_screening/reviews.py", "content_screening/permissions.py",
)


def _tree(relative):
    return ast.parse((APP / relative).read_text(encoding="utf-8-sig"))


def _defined_names(tree):
    """Every name a module defines at its top level (imports excluded)."""
    names = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            names.update(target.id for target in node.targets if isinstance(target, ast.Name))
    return names


def _exported_names(tree):
    """Names a module lists in __all__, if it has one."""
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(target, "id", None) == "__all__" for target in node.targets):
            return {element.value for element in node.value.elts}
    return set()


def _imported_modules(tree, *, top_level_only=False):
    """Modules named by import statements and by import_module("...") calls."""
    nodes = tree.body if top_level_only else list(ast.walk(tree))
    modules = set()
    for node in nodes:
        if isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
        elif isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif (
            not top_level_only and isinstance(node, ast.Call) and getattr(node.func, "attr", None) == "import_module"
            and node.args and isinstance(node.args[0], ast.Constant)
        ):
            modules.add(node.args[0].value)
    return modules


def test_the_removed_links_stay_off_the_allow_list():
    layers = json.loads((ROOT / "functional_tests" / "import_layers.json").read_text(encoding="utf-8"))
    # The guard has no allow-list since stage 9; an upward link fails test_import_layering.
    assert "allowed_links" not in layers


@pytest.mark.parametrize("relative", LOWER_MODULES)
def test_lower_modules_do_not_reach_the_composer_or_the_document_module(relative):
    modules = _imported_modules(_tree(relative))
    assert "content_screening.document_scans" not in modules
    assert "functions_document_intake" not in modules
    assert "functions_documents" not in modules


def test_the_fence_does_not_import_the_jobs_or_the_repository():
    modules = _imported_modules(_tree("content_screening/job_fence.py"))
    assert not modules & {"content_screening.jobs", "content_screening.repository", "content_screening.service"}


def test_the_repository_fences_the_release_write_through_the_fence():
    modules = _imported_modules(_tree("content_screening/repository.py"))
    assert "content_screening.job_fence" in modules
    assert "content_screening.jobs" not in modules


@pytest.mark.parametrize("name", FENCE_ENTRY_POINTS)
def test_fence_entry_points_require_the_repository(name):
    """A call without the repository raises TypeError instead of resolving the configured one."""
    functions = {node.name: node for node in _tree("content_screening/job_fence.py").body
                 if isinstance(node, ast.FunctionDef)}
    arguments = functions[name].args
    names = [argument.arg for argument in arguments.kwonlyargs]
    assert "repository" in names
    assert arguments.kw_defaults[names.index("repository")] is None


def test_the_composer_loads_without_the_application_configuration():
    """Document processing is reached through function-local imports, as it was from the service."""
    modules = _imported_modules(_tree("content_screening/document_scans.py"), top_level_only=True)
    assert not modules & {"config", "flask", "functions_documents", "functions_settings", "functions_appinsights"}


@pytest.mark.parametrize("home,old,name", [
    (home, old, name) for home, sources in MOVED.items() for old, names in sources.items() for name in names
])
def test_each_moved_name_has_one_home(home, old, name):
    """Defined once, at its new home; the old home neither defines nor re-exports it."""
    assert name in _defined_names(_tree(home))
    old_tree = _tree(old)
    assert name not in _defined_names(old_tree), f"{name} is still defined in {old}"
    assert name not in _exported_names(old_tree), f"{name} is still exported by {old}"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
