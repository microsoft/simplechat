#!/usr/bin/env python3
# test_pdf_image_upload_without_enhanced_citations.py
"""
Functional test for PDF and image uploads with Enhanced Citations off.
Version: 1.0.31
Implemented in: 1.0.31

This test ensures that a PDF or image upload no longer fails with "Blob service
client not available or not configured." when Enhanced Citations is off. The
optional source copy (used only to switch extraction later) is kept when Blob
Storage is available and skipped otherwise, for personal, group and public
workspaces. The Enhanced Citations on path still uploads every chunk to Blob.
"""

import ast
import logging
import os
import sys

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FUNCTIONS_DOCUMENTS_FILE = os.path.join(ROOT_DIR, "application", "single_app", "functions_documents.py")
HELPER_NAME = "retain_pdf_image_source_without_enhanced_citations"


def _module_ast():
    with open(FUNCTIONS_DOCUMENTS_FILE, "r", encoding="utf-8") as file_handle:
        return ast.parse(file_handle.read(), filename=FUNCTIONS_DOCUMENTS_FILE)


def _function_node(module_ast, name):
    for node in module_ast.body:
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    raise AssertionError(f"{name} not found in functions_documents.py")


def _load_helper(clients, capture=None):
    """Compile the helper alone, with recording stand-ins for its collaborators."""
    calls = {"uploads": [], "logs": [], "statuses": []}

    def upload_to_blob(**kwargs):
        calls["uploads"].append(kwargs)
        return "stored/path.pdf"

    def log_event(message, extra=None, level=None, **_kwargs):
        calls["logs"].append({"message": message, "extra": extra, "level": level})

    namespace = {
        "CLIENTS": clients,
        "current_extraction": lambda document_id=None: capture,
        "upload_to_blob": upload_to_blob,
        "log_event": log_event,
        "logging": logging,
    }
    module = ast.Module(body=[_function_node(_module_ast(), HELPER_NAME)], type_ignores=[])
    exec(compile(module, FUNCTIONS_DOCUMENTS_FILE, "exec"), namespace)
    return namespace[HELPER_NAME], calls


def _run(helper, calls, **scope):
    return helper(
        temp_file_path="/tmp/report.pdf",
        user_id="user-1",
        document_id="doc-1",
        original_filename="report.pdf",
        update_callback=lambda **fields: calls["statuses"].append(fields),
        **scope,
    )


SCOPES = (
    ("personal", {}),
    ("group", {"group_id": "group-1"}),
    ("public", {"public_workspace_id": "public-1"}),
)


def test_source_copy_skipped_without_blob_client():
    """Enhanced Citations off and no Blob client: no upload, no error, for every workspace."""
    for scope_name, scope in SCOPES:
        helper, calls = _load_helper(clients={})
        result = _run(helper, calls, **scope)
        assert result is None, f"{scope_name}: expected no stored path"
        assert calls["uploads"] == [], f"{scope_name}: Blob upload must be skipped"
        assert len(calls["logs"]) == 1, f"{scope_name}: the skip must be logged once"
        assert calls["logs"][0]["level"] == logging.INFO
        extra = calls["logs"][0]["extra"]
        assert extra["group_scope"] == ("group_id" in scope)
        assert extra["public_workspace_scope"] == ("public_workspace_id" in scope)
        assert calls["statuses"], f"{scope_name}: the document status must say the source was not kept"


def test_source_copy_kept_when_blob_client_exists():
    """Enhanced Citations off with a Blob client: the copy is kept, not marked as enhanced citations."""
    for scope_name, scope in SCOPES:
        helper, calls = _load_helper(clients={"storage_account_office_docs_client": object()})
        result = _run(helper, calls, **scope)
        assert result == "stored/path.pdf", f"{scope_name}: expected the stored path"
        assert len(calls["uploads"]) == 1
        upload = calls["uploads"][0]
        assert upload["mark_enhanced_citations"] is False
        assert upload["group_id"] == scope.get("group_id")
        assert upload["public_workspace_id"] == scope.get("public_workspace_id")
        assert calls["logs"] == []


def test_screening_capture_still_routes_through_upload():
    """A content-screening capture keeps its existing upload_to_blob handling without a Blob client."""
    helper, calls = _load_helper(clients={}, capture=object())
    _run(helper, calls)
    assert len(calls["uploads"]) == 1


def test_process_di_document_uses_helper_only_when_enhanced_citations_off():
    """The off branch calls the helper; the on branch still uploads every chunk directly."""
    process_node = _function_node(_module_ast(), "process_di_document")
    helper_calls = []
    direct_uploads = []
    for node in ast.walk(process_node):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id == HELPER_NAME:
                helper_calls.append(node)
            elif node.func.id == "upload_to_blob":
                direct_uploads.append(node)

    assert len(helper_calls) == 1, "process_di_document must call the helper once"
    assert len(direct_uploads) == 1, "only the Enhanced Citations on path may call upload_to_blob directly"

    for node in ast.walk(process_node):
        if isinstance(node, ast.If) and isinstance(node.test, ast.Name) and node.test.id == "enable_enhanced_citations":
            off_branch_calls = {
                inner.func.id for stmt in node.orelse for inner in ast.walk(stmt)
                if isinstance(inner, ast.Call) and isinstance(inner.func, ast.Name)
            }
            on_branch_calls = {
                inner.func.id for stmt in node.body for inner in ast.walk(stmt)
                if isinstance(inner, ast.Call) and isinstance(inner.func, ast.Name)
            }
            assert HELPER_NAME in off_branch_calls
            assert "upload_to_blob" not in off_branch_calls
            assert HELPER_NAME not in on_branch_calls
            return
    raise AssertionError("The Enhanced Citations branch was not found in process_di_document")


if __name__ == "__main__":
    tests = [
        test_source_copy_skipped_without_blob_client,
        test_source_copy_kept_when_blob_client_exists,
        test_screening_capture_still_routes_through_upload,
        test_process_di_document_uses_helper_only_when_enhanced_citations_off,
    ]
    passed = True
    for test in tests:
        print(f"Running {test.__name__}...")
        try:
            test()
            print("Test passed!")
        except Exception as exc:
            passed = False
            print(f"Test failed: {exc}")
            import traceback
            traceback.print_exc()
    sys.exit(0 if passed else 1)
