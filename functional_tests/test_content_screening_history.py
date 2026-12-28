# test_content_screening_history.py
"""
Functional regressions for public history and native evidence quarantine.
Version: 1.0.236
Runs with Content Screening active (withheld from 1.0) from: 1.0.164
Implemented in: 0.261.106
Upload-only history checks covered in: 0.261.232
Soft-deleted message filter seeded in the history route in: 0.261.257

Executes the real history route, artifact hydration, and model-history guard
against fake Cosmos. Removed metadata aliases and missing release proofs must
not turn old source material into newly authorized evidence. Since 0.261.230,
metadata edited after a release keeps the document available. Stored replies and
their citations are conversation content and are not rechecked; a workspace
attachment shown in history is an input read and is.
"""

from test_support.screening_gate import activate_screening_for_module

# Content Screening is withheld from 1.0; these tests describe the capability with it on.
setUpModule, tearDownModule = activate_screening_for_module()

import ast
from collections import Counter, defaultdict
from collections.abc import Mapping
from copy import deepcopy
import importlib
import json
from types import SimpleNamespace
from typing import Any, Dict, List
import unittest

from flask import Blueprint, Response, jsonify, request
from werkzeug.test import Client

from test_content_screening_access import APP_ROOT, ScreeningAccessFixture
from test_support.app_stubs import import_app_module
from content_screening import access
from content_screening import history as screening_history
from content_screening.contracts import DocumentHeldError, ScreeningError
# history.py loads this at its first use; load it before the fixture replaces the modules it imports.
importlib.import_module("functions_generated_artifact_history")


def load_body(file_name, function_name, namespace, *, nested=False):
    tree = ast.parse((APP_ROOT / file_name).read_text(encoding="utf-8"))
    candidates = ast.walk(tree) if nested else tree.body
    node = next(
        node for node in candidates
        if isinstance(node, ast.FunctionDef) and node.name == function_name
    )
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(APP_ROOT / file_name), "exec"), namespace)
    return namespace[function_name]


class ScreeningHistoryTests(ScreeningAccessFixture):
    def test_exports_suppress_thoughts_for_screening_or_saved_analysis_holds(self):
        for collaboration in (False, True):
            for blocked in ("none", "screening", "saved", "both"):
                with self.subTest(collaboration=collaboration, blocked=blocked):
                    snapshot = {"id": "answer", "role": "assistant", "content": "Safe displayed text"}
                    if blocked in ("screening", "both"):
                        snapshot["content_unavailable"] = True
                    if blocked in ("saved", "both"):
                        snapshot["metadata"] = {"saved_analysis": {"available": False}}
                    thought = {"message_id": "answer", "text": "SOURCE_THOUGHT_CANARY"}
                    collaboration_reads = []

                    def collaboration_thoughts(*args):
                        collaboration_reads.append(True)
                        return [thought]

                    namespace = {
                        "Any": Any, "Dict": Dict, "List": List, "Mapping": Mapping,
                        "Counter": Counter, "defaultdict": defaultdict,
                        "TRANSCRIPT_ROLES": {"user", "assistant"},
                        "build_message_artifact_payload_map": lambda messages: {},
                        "_filter_messages_for_export": list,
                        "sanitize_saved_analysis_messages": lambda messages, user_id: messages,
                        "hydrate_agent_citations_from_artifacts": lambda messages, payloads: messages,
                        # These conversations hold no map, so none has a layer to hide.
                        "hide_layers_in_messages": lambda shown, user_id: shown,
                        "public_history_messages": lambda messages, user_id: messages,
                        "exclude_superseded_orchestration_attempts": import_app_module(
                            "functions_orchestration_attempts",
                        ).exclude_superseded_orchestration_attempts,
                        "sort_messages_by_thread": list,
                        "is_collaboration_conversation": lambda conversation: collaboration,
                        "get_thoughts_for_conversation": lambda *args: [thought],
                        "get_accessible_collaboration_message_thoughts": collaboration_thoughts,
                        "_sanitize_thought": deepcopy,
                        "_sanitize_message": lambda message, **kwargs: {"id": message["id"], "thoughts": kwargs["thoughts"]},
                        "_sanitize_conversation": lambda conversation, **kwargs: conversation,
                        "_build_summary_intro": lambda **kwargs: None,
                    }
                    load_body("functions_saved_analysis.py", "is_saved_analysis_unavailable", namespace)
                    export = load_body("route_backend_conversation_export.py", "_build_export_entry", namespace)
                    result = export({"id": "conversation-1"}, [snapshot], "user-1", {})
                    self.assertEqual(result["messages"][0]["thoughts"], [thought] if blocked == "none" else [])
                    self.assertEqual(collaboration_reads, [True] if collaboration and blocked == "none" else [])

    def native_citation(self, *, tabular=False):
        arguments = (
            {"source": "workspace", "filename": self.document["file_name"], "column": "email"}
            if tabular else {
                "blob_name": self.document["content_screening"]["active_blob"]["path"],
            }
        )
        return {
            "plugin_name": "TabularProcessingPlugin" if tabular else "BlobStoragePlugin",
            "function_name": "get_distinct_values" if tabular else "read_file_content",
            "success": True,
            "function_arguments": arguments,
            "function_result": (
                {"filename": self.document["file_name"], "values": ["TOOL_PRIVATE_CANARY"]}
                if tabular else {
                    "container_name": "user-documents", "blob_name": arguments["blob_name"],
                    "content": "TOOL_PRIVATE_CANARY",
                }
            ),
        }

    def test_legacy_native_evidence_is_not_source_free_history(self):
        for tabular in (False, True):
            with self.subTest(tabular=tabular):
                evidence = {"role": "assistant", "agent_citations": [self.native_citation(tabular=tabular)]}
                with self.assertRaises(ScreeningError):
                    access.assert_evidence_available(evidence, "user-1", cached=True)
        self.assertGreater(self.personal.reads["document-1"], 0)

    def test_unrelated_business_fields_do_not_become_native_workspace_references(self):
        access.assert_evidence_available({
            "function_name": "ExternalService.report",
            "function_result": json.dumps({"source": "public", "filename": "third-party-record"}),
        }, "user-1", cached=True)
        self.assertEqual(self.personal.reads["document-1"], 0)

    def test_known_native_results_can_use_their_matching_recorded_generation(self):
        evidence = {
            "role": "assistant", "agent_citations": [self.native_citation()],
            "metadata": {"screening_sources": [{
                access.PROVENANCE_FIELD: access.document_provenance(self.document),
            }]},
        }
        access.assert_evidence_available(evidence, "user-1", cached=True)
        self.hold()
        with self.assertRaises(DocumentHeldError):
            access.assert_evidence_available(evidence, "user-1", cached=True)

    def test_source_authorization_descriptor_cannot_bypass_a_hold(self):
        source = {
            "source_authorization": {
                "source": "workspace", "scope_id": "user-1", "container": "user-documents",
                "blob_path": self.document["content_screening"]["active_blob"]["path"],
            },
        }
        self.hold()
        with self.assertRaises(DocumentHeldError):
            access.assert_evidence_available(source, "user-1", cached=True)

    def test_real_model_history_helper_replays_a_stored_reply_without_rechecking_its_sources(self):
        reads = []
        helper = load_body("route_backend_chats.py", "build_assistant_history_content_with_citations", {
            "assert_evidence_available": lambda *args, **kwargs: reads.append(args),
            "_build_agent_citation_history_lines": lambda citations: [json.dumps(citations)],
            "_build_document_citation_history_lines": lambda citations: [],
            "_build_web_citation_history_lines": lambda citations: [],
            "_truncate_history_citation_text": lambda text, max_chars: text,
        })
        self.hold()
        for tabular in (False, True):
            with self.subTest(tabular=tabular):
                content = helper({"agent_citations": [self.native_citation(tabular=tabular)]}, "Previous answer")
                self.assertIn("Previous answer", content)
                self.assertIn("TOOL_PRIVATE_CANARY", content)
        self.assertEqual(reads, [])
        self.assertEqual(self.personal.reads["document-1"], 0)

    def test_history_api_suppresses_held_attachments_but_keeps_replies_and_citations(self):
        citation = self.native_citation()
        items = [
            {"id": "user-message", "role": "user", "content": "Preserve ordinary conversation text"},
            {"id": "file-message", "role": "file", "workspace_document_id": "document-1",
             "file_content": "ATTACHMENT_PRIVATE_CANARY", "extracted_text": "ATTACHMENT_PRIVATE_CANARY"},
            {"id": "assistant-message", "role": "assistant", "content": "SOURCE_DERIVED_REPLY",
             "agent_citations": [{"artifact_id": "artifact-one"}]},
        ]
        namespace = {
            "bp": Blueprint("screening_history", __name__),
            "swagger_route": lambda **kwargs: lambda function: function,
            "get_auth_security": lambda: [],
            "login_required": lambda function: function,
            "user_required": lambda function: function,
            "request": request, "jsonify": jsonify,
            "get_current_user_id": lambda: "user-1",
            "_authorize_personal_conversation_read": lambda actor, conversation: None,
            "debug_print": lambda *args, **kwargs: None,
            "cosmos_messages_container": SimpleNamespace(query_items=lambda **kwargs: deepcopy(items)),
            "build_message_artifact_payload_map": lambda messages: {"artifact-one": {"citation": citation}},
            "filter_assistant_artifact_items": lambda messages: messages,
            "exclude_soft_deleted_messages": import_app_module(
                "functions_message_deletion",
            ).exclude_soft_deleted_messages,
            "hydrate_image_messages": lambda messages, **kwargs: messages,
            "public_history_messages": screening_history.public_history_messages,
            "sanitize_saved_analysis_messages": import_app_module("functions_saved_analysis").sanitize_saved_analysis_messages,
            "hydrate_m365_pending_action_cards": lambda messages, _reader, _conversation: messages,
            "deepcopy": deepcopy, "List": List, "Dict": Dict, "Any": Any,
            "refresh_azure_maps_citation_payload": lambda value: value,
            "refresh_azure_maps_message_citations": lambda messages: messages,
        }
        load_body("functions_message_artifacts.py", "hydrate_agent_citations_from_artifacts", namespace)
        load_body("route_backend_conversations.py", "api_get_messages", namespace, nested=True)
        self.app.register_blueprint(namespace["bp"])
        self.hold()
        response = Client(self.app, Response).get("/api/get_messages?conversation_id=conversation-one")
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertIn("Preserve ordinary conversation text", json.dumps(payload))
        self.assertNotIn("ATTACHMENT_PRIVATE_CANARY", json.dumps(payload))
        messages_by_id = {message["id"]: message for message in payload["messages"]}
        self.assertTrue(messages_by_id["file-message"]["content_unavailable"])
        reply = messages_by_id["assistant-message"]
        self.assertEqual(reply["content"], "SOURCE_DERIVED_REPLY")
        self.assertNotIn("content_unavailable", reply)
        self.assertIn("TOOL_PRIVATE_CANARY", json.dumps(reply["agent_citations"]))
        self.assertGreater(self.personal.reads["document-1"], 0)

    def test_screened_attachment_history_uses_only_current_clean_text(self):
        self.modules["functions_documents"].get_ordered_document_chunks = lambda *args, **kwargs: [self.search_result()]
        result = screening_history.public_history_messages([{
            "id": "file-message", "role": "image", "workspace_document_id": "document-1",
            "file_content": "REMOVED_PRIVATE_TEXT", "extracted_text": "REMOVED_PRIVATE_TEXT",
            "blob_path": "reviewer-only-original", "metadata": {"vision_analysis": {"text": "REMOVED_PRIVATE_TEXT"}},
        }], "user-1")
        self.assertEqual(result[0]["file_content"], "Clean approved text")
        self.assertNotIn("REMOVED_PRIVATE_TEXT", json.dumps(result))
        self.assertNotIn("reviewer-only-original", json.dumps(result))

    def test_removed_search_metadata_aliases_are_replaced_before_provenance(self):
        self.document.update({"tags": ["allowed"], "document_classification": "Reviewed"})
        self.seed_release(self.document)
        stale = {
            **self.search_result(), "document_tags": ["REMOVED_PRIVATE_TAG"],
            "document_classification": "REMOVED_PRIVATE_CLASSIFICATION",
        }
        for result in (
            access.filter_available_results([stale], "user-1")[0],
            access.assert_document_chunks_available([stale], self.document, "user-1")[0],
        ):
            self.assertEqual(result["document_tags"], ["allowed"])
            self.assertEqual(result["document_classification"], "Reviewed")
            self.assertNotIn("REMOVED_PRIVATE", json.dumps(result))

    def test_public_metadata_is_status_only_without_matching_release_proof(self):
        self.scans.documents.clear()
        self.document["abstract"] = "UNRELEASED_PRIVATE_ABSTRACT"
        result = access.public_documents_payload([self.document], "user-1")[0]
        self.assertFalse(result["content_screening"]["available"])
        self.assertNotIn("abstract", result)
        self.seed_release(self.document)
        scan = self.scans.documents[self.document["content_screening"]["scan_id"]]
        scan["publication"]["content_fingerprint"] = "a-different-release"
        result = access.public_document_payload(self.document)
        self.assertFalse(result["content_screening"]["available"])
        self.assertNotIn("UNRELEASED_PRIVATE_ABSTRACT", json.dumps(result))

    def test_metadata_edited_after_release_stays_available(self):
        """Metadata edits apply directly and are not screened, so they don't revoke a release."""
        self.seed_release(self.document)
        self.document.update({"abstract": "Edited after release", "title": "Edited title"})
        result = access.public_document_payload(self.document)
        self.assertTrue(result["content_screening"]["available"])
        self.assertEqual(result["abstract"], "Edited after release")
        self.assertEqual(result["title"], "Edited title")


if __name__ == "__main__":
    unittest.main()
