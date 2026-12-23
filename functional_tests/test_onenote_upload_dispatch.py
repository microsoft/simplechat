# test_onenote_upload_dispatch.py
"""
Functional tests for shared OneNote workspace upload dispatch.
Version: 1.0.309
Implemented in: 0.261.142 (ported from 0.261.045)

Validates shared allowlists, dispatch for every workspace scope, safe error
status, and temporary-file cleanup without connecting to Azure services.
"""

import ast
import contextlib
import io
import logging
import os
import sys
import tempfile
import types
import unittest
from azure.cosmos._cosmos_responses import CosmosDict
from pathlib import Path
from unittest.mock import Mock, patch

from test_onenote_workspace_ingestion import APP_ROOT, chunk_tests, onenote
from functions_coordinate_systems import DocumentWaitingError
from document_chunk_counts import begin_chunk_tracking, end_chunk_tracking
from test_support.upload_limits import load_upload_limits


def config_namespace():
    path = APP_ROOT / "config.py"
    namespace = {}
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Set):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id.endswith("EXTENSIONS"):
                    namespace[target.id] = ast.literal_eval(node.value)
    chunk_tests.load_functions(
        path, ["get_allowed_extensions", "get_allowed_extension_categories"], namespace
    )
    namespace["ALLOWED_EXTENSIONS"] = namespace["get_allowed_extensions"](True, True)
    chunk_tests.load_functions(APP_ROOT / "functions_documents.py", ["allowed_file"], namespace)
    return namespace


class OneNoteUploadDispatchTests(unittest.TestCase):
    def test_formats_are_allowed_without_changing_document_intelligence_types(self):
        namespace = config_namespace()
        for filename in ("fixture.one", "fixture.ONE", "fixture.onepkg", "fixture.ONEPKG"):
            allowed = namespace["allowed_file"](filename)
            self.assertTrue(allowed)
        self.assertTrue({"one", "onepkg"}.isdisjoint(namespace["DOCUMENT_EXTENSIONS"]))
        rejected = namespace["allowed_file"]("fixture.onetoc2")
        self.assertFalse(rejected)

    def test_direct_chat_attachment_allowlist_does_not_expand(self):
        namespace = config_namespace()
        path = APP_ROOT / "route_frontend_chats.py"
        node = next(
            node for node in ast.parse(path.read_text(encoding="utf-8")).body
            if isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == "CHAT_WORKSPACE_UPLOAD_EXTENSIONS" for target in node.targets)
        )
        exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), "exec"), namespace)
        self.assertTrue({"one", "onepkg"}.isdisjoint(namespace["CHAT_WORKSPACE_UPLOAD_EXTENSIONS"]))

    def run_dispatch(self, suffix, scope, failure=None):
        namespace = config_namespace()
        metadata = {"id": "document-1", "file_name": f"fixture{suffix}", "author": "Fixture"}
        processor = Mock(side_effect=failure, return_value=(3, 21, "fixture-embedding"))
        container = types.SimpleNamespace(
            read_item=lambda **kwargs: CosmosDict(dict(metadata), response_headers={}),
            upsert_item=lambda item: CosmosDict(dict(item), response_headers={}),
        )
        point = container.read_item(item="document-1", partition_key="document-1")
        self.assertIs(type(point), CosmosDict)
        namespace.update({
            "os": os,
            "logging": logging,
            "get_settings": lambda: {"max_file_size_mb": 50},
            "update_document": lambda **kwargs: metadata.update(kwargs),
            "get_document_metadata": lambda *args, **kwargs: dict(metadata),
            "PUBLICATION_BINDING": "generated_artifact_publication_binding",
            "document_requires_screening": lambda document, settings: False,
            "current_extraction": lambda document_id: None,
            "DocumentWaitingError": DocumentWaitingError,
            "process_onenote": processor,
            "_run_final_metadata_extraction": lambda *args, **kwargs: "disabled",
            "sync_chat_upload_workspace_attachment_status": lambda value: None,
            "cosmos_user_documents_container": container,
            "cosmos_group_documents_container": container,
            "cosmos_public_documents_container": container,
            "log_event": lambda *args, **kwargs: None,
            "begin_chunk_tracking": begin_chunk_tracking, "end_chunk_tracking": end_chunk_tracking,
            "upload_size_refusal": load_upload_limits().upload_size_refusal,
            "_indexed_chunk_count_for_document": lambda document: 3,
            "TEMPLATE_EXTENSIONS": (),
            "document_is_available": lambda document: True,
        })
        # The public upload dispatcher lives in functions_document_intake (import layering part C).
        chunk_tests.load_functions(
            APP_ROOT / "functions_document_intake.py",
            ["process_document_upload_background"],
            namespace,
        )
        chunk_tests.load_functions(
            APP_ROOT / "functions_documents.py",
            [
                "_process_document_upload_background_impl",
                "_resolve_processing_complete_status",
                "_update_failed_document_chunk_count",
            ],
            namespace,
        )
        activity = types.ModuleType("functions_activity_logging")
        activity.log_document_creation_transaction = lambda **kwargs: None
        activity.log_token_usage = lambda **kwargs: None
        notifications = types.ModuleType("functions_notifications")
        notifications.create_notification = lambda **kwargs: None
        notifications.create_group_notification = lambda **kwargs: None
        notifications.create_public_workspace_notification = lambda **kwargs: None
        groups = types.ModuleType("functions_group")
        groups.find_group_by_id = lambda group_id: {"id": group_id, "name": "Fixture"}

        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / f"fixture{suffix}"
            source.write_bytes(b"native input is covered by separate extractor tests")
            with patch.dict(sys.modules, {
                "functions_activity_logging": activity,
                "functions_notifications": notifications,
                "functions_group": groups,
            }):
                with contextlib.redirect_stdout(io.StringIO()):
                    namespace["process_document_upload_background"](
                        document_id="document-1", user_id="user-1",
                        temp_file_path=str(source), original_filename=source.name, **scope,
                    )
            source_exists = source.exists()
        return processor, metadata, source_exists

    def test_all_workspace_scopes_dispatch_both_formats_and_clean_up(self):
        for suffix in (".one", ".ONEPKG"):
            for scope in ({}, {"group_id": "group-1"}, {"public_workspace_id": "public-1"}):
                with self.subTest(suffix=suffix, scope=scope):
                    processor, metadata, source_exists = self.run_dispatch(suffix, scope)
                    self.assertEqual(processor.call_count, 1)
                    self.assertEqual(processor.call_args.kwargs["user_id"], "user-1")
                    self.assertEqual(processor.call_args.kwargs["document_id"], "document-1")
                    self.assertFalse(processor.call_args.kwargs["auto_extract_metadata"])
                    for key, value in scope.items():
                        self.assertEqual(processor.call_args.kwargs[key], value)
                    self.assertNotIn("file_ext", processor.call_args.kwargs)
                    self.assertEqual(metadata["number_of_pages"], 3)
                    self.assertEqual(metadata["embedding_tokens"], 21)
                    self.assertEqual(metadata["percentage_complete"], 100)
                    self.assertIn("OneNote typed text only", metadata["status"])
                    self.assertFalse(source_exists)

    def test_native_failure_marks_error_and_cleans_up(self):
        failure = onenote.OneNoteExtractionError("incomplete_notebook")
        _, metadata, source_exists = self.run_dispatch(".onepkg", {}, failure)
        self.assertTrue(metadata["status"].startswith("Error:"))
        self.assertIn("complete OneNote notebook could not be read", metadata["status"])
        self.assertEqual(metadata["percentage_complete"], 0)
        self.assertFalse(source_exists)

    def test_missing_runtime_has_actionable_status_for_every_scope(self):
        for scope in ({}, {"group_id": "group-1"}, {"public_workspace_id": "public-1"}):
            with self.subTest(scope=scope):
                failure = onenote.OneNoteExtractionError("runtime_unavailable")
                _, metadata, source_exists = self.run_dispatch(".one", scope, failure)
                self.assertIn("Install the native component", metadata["status"])
                self.assertEqual(metadata["percentage_complete"], 0)
                self.assertFalse(source_exists)

    def test_screened_onenote_intake_keeps_the_existing_guard(self):
        for suffix in (".one", ".onepkg"):
            for scope in ({}, {"group_id": "group-1"}, {"public_workspace_id": "public-1"}):
                with self.subTest(suffix=suffix, scope=scope):
                    private_pipeline = Mock(return_value={"screening_status": "pending"})
                    processor = Mock()
                    namespace = {
                        "get_document_metadata": lambda *args: {"id": "document-1"},
                        "get_settings": lambda: {},
                        "PUBLICATION_BINDING": "generated_artifact_publication_binding",
                        "document_requires_screening": lambda document, settings: True,
                        "process_screened_upload": private_pipeline,
                        "_process_document_upload_background_impl": processor,
                    }
                    chunk_tests.load_functions(
                        APP_ROOT / "functions_document_intake.py",
                        ["process_document_upload_background"],
                        namespace,
                    )
                    result = namespace["process_document_upload_background"](
                        "document-1", "user-1", f"temporary{suffix}", f"fixture{suffix}", **scope,
                    )
                    self.assertEqual(result, {"screening_status": "pending"})
                    processor.assert_not_called()
                    private_pipeline.assert_called_once_with(
                        "document-1", "user-1", f"temporary{suffix}", f"fixture{suffix}", processor,
                        group_id=scope.get("group_id"), public_workspace_id=scope.get("public_workspace_id"),
                        extraction_mode_override=None,
                    )


if __name__ == "__main__":
    unittest.main()
