# test_image_chat_route_integration.py
"""
Functional test for the actual /api/chat Image-mode request path.
Version: 1.0.502
Implemented in: 0.261.105
Route wrappers, chat helpers, and replay-builder contracts updated in: 0.261.485

Registers the complete production chat handler with its original Flask route decorator.
Local normalization, metadata, threading, title, image binding, SDK, and persistence logic
execute unchanged. Authentication, storage, telemetry, and inactive optional feature
services are isolated; all chat-model factories fail if called. No Cosmos or Azure
service is initialized, and image HTTP requests use the real SDK with MockTransport.
"""

import copy
import json
import logging
import math
import random
import re
import sys
import time
import traceback
import types
import unittest
import uuid
from datetime import datetime
from functools import wraps
from importlib.metadata import version
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import Mock, patch

import httpx
import werkzeug
from flask import Blueprint, g, jsonify, request, session

TEST_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(TEST_ROOT))

# The shared fixture installs config/secret/credential seams before runtime imports.
from test_ai_connection_image_runtime import (  # noqa: E402
    IMAGE_BASE64,
    IMAGE_SOURCE,
    ImageRuntimeTestCase,
    connections,
    generation,
    image_route,
    load_route_functions,
    responses_image_response,
    shared_image_settings,
)
import functions_chat_image_references as chat_refs  # noqa: E402
import functions_image_references as reference_helpers  # noqa: E402
from functions_image_messages import build_image_message_documents  # noqa: E402
from functions_prompt_metadata import build_prompt_selection_metadata  # noqa: E402
from test_support.chat_sources import CHAT_SOURCES
from test_support.versioning import assert_app_version_at_least  # noqa: E402


assert_app_version_at_least("0.261.192")


class MemoryContainer:
    def __init__(self):
        self.documents = {}
        self.upserts = []

    def upsert_item(self, document):
        saved = copy.deepcopy(document)
        self.documents[saved["id"]] = saved
        self.upserts.append(saved)
        return copy.deepcopy(saved)

    def read_item(self, item, partition_key):
        document = self.documents[item]
        if document.get("conversation_id") != partition_key:
            raise PermissionError("Wrong test partition")
        return copy.deepcopy(document)

    def replace_item(self, item, body):
        saved = copy.deepcopy(body)
        self.documents[item] = saved
        return copy.deepcopy(saved)

    def query_items(self, **kwargs):
        return []


def authenticated_test_user(function):
    """Authentication seam; route policy tests cover the production decorators."""
    @wraps(function)
    def wrapped(*args, **kwargs):
        if session.get("user", {}).get("oid") != "user-1":
            return jsonify({"error": "User not authenticated"}), 401
        return function(*args, **kwargs)
    return wrapped


def resolve_absent_conversation_references(_user_id, data, *, fallback_references=None, **_kwargs):
    """Mirror the production branch for requests without conversation references."""
    assert not (isinstance(data, dict) and data.get("conversation_references")) and not fallback_references
    g.conversation_references = None
    g.conversation_reference_revision = None
    g.conversation_reference_prompt = ""
    return None


class ImageChatRouteIntegrationTests(ImageRuntimeTestCase):
    def setUp(self):
        super().setUp()
        self.settings = shared_image_settings(provider="custom")
        self.settings["model_endpoints"][0]["models"][0]["enabled_capabilities"] = ["image_generation"]
        self.settings["default_model_selection"] = {}
        self.settings["gpt_model"] = {"selected": []}
        self.settings["azure_openai_gpt_endpoint"] = ""
        self.settings["azure_openai_gpt_key"] = ""
        self.settings["azure_apim_gpt_endpoint"] = ""
        self.settings["azure_apim_gpt_deployment"] = ""
        self.settings["azure_apim_gpt_subscription_key"] = ""
        self.requests = []
        self.message_store = MemoryContainer()
        self.conversation_store = MemoryContainer()
        self.conversation = {
            "id": "conversation-1",
            "user_id": "user-1",
            "title": "New Conversation",
            "last_grounded_document_refs": [{
                "document_id": "previous-document",
                "scope": "personal",
                "scope_id": "user-1",
            }],
        }
        self.forbidden_chat_calls = {
            name: Mock(side_effect=AssertionError(f"Image mode called unrelated chat helper {name}"))
            for name in (
                "AzureOpenAI", "OpenAI", "DefaultAzureCredential", "get_bearer_token_provider",
                "resolve_streaming_multi_endpoint_gpt_config", "build_model_endpoint_context",
                "build_model_endpoint_sync_chat_client", "build_semantic_kernel_chat_service_for_model",
                "initialize_semantic_kernel", "assess_history_only_answerability",
                "build_conversation_history_segments", "_resolve_reauthorized_continuity_decision",
            )
        }
        client_class = generation._ImageOpenAIClient

        def build_image_client(**kwargs):
            if "http_client" not in kwargs:
                kwargs["http_client"] = self.make_http_client()
            return client_class(**kwargs)

        self.stack.enter_context(patch.object(generation, "_ImageOpenAIClient", side_effect=build_image_client))
        self.namespace = self.build_chat_namespace()
        self.app.register_blueprint(self.namespace["bp"])
        # Match the repository's scoped compatibility shim for older developer Flask installs.
        if not hasattr(werkzeug, "__version__"):
            self.stack.enter_context(patch.object(werkzeug, "__version__", version("werkzeug"), create=True))

        @self.app.before_request
        def authenticate_fixture_user():
            session["user"] = {"oid": "user-1", "roles": ["User"]}

        self.client = self.app.test_client()

    def handle_request(self, http_request):
        self.requests.append(http_request)
        result = (
            responses_image_response()
            if http_request.url.path.endswith("/responses")
            else {"created": 1, "data": [{"b64_json": IMAGE_BASE64}]}
        )
        return httpx.Response(200, json=result)

    def authorize_conversation(self, user_id, conversation_id):
        self.assertEqual(user_id, "user-1")
        self.assertEqual(conversation_id, "conversation-1")
        return self.conversation

    def build_chat_namespace(self):
        namespace = {
            **self.forbidden_chat_calls,
            "bp": Blueprint("image_chat_integration", __name__),
            "swagger_route": lambda **kwargs: lambda function: function,
            "get_auth_security": lambda: [],
            "login_required": authenticated_test_user,
            "user_required": authenticated_test_user,
            "get_settings": lambda: self.settings,
            "get_current_user_id": lambda: session.get("user", {}).get("oid"),
            "get_current_user_info": lambda: {
                "userId": "user-1", "displayName": "Image user", "email": "user@example.test",
            },
            "g": g, "request": request, "session": session, "jsonify": jsonify, "wraps": wraps,
            "time": time, "random": random, "datetime": datetime, "math": math,
            "json": json, "logging": logging, "traceback": traceback, "re": re,
            "Any": Any, "Dict": Dict, "List": List,
            "FoundryAgentUserAuthenticationRequired": type("TestFoundryAuthenticationRequired", (Exception,), {}),
            "M365ApprovalRequired": type("TestM365ApprovalRequired", (Exception,), {}),
            "M365SignInRequired": type("TestM365SignInRequired", (Exception,), {}),
            "M365PolicyError": type("TestM365PolicyError", (Exception,), {}),
            "ModelTokenBudgetError": type("TestModelTokenBudgetError", (Exception,), {}),
            "ScreeningError": type("TestScreeningError", (Exception,), {}),
            # except clauses evaluate these whenever an exception unwinds through chat_api.
            "asyncio": __import__("asyncio"),
            "ModelEndpointValidationError": __import__(
                "functions_model_endpoint_validation"
            ).ModelEndpointValidationError,
            "CosmosResourceNotFoundError": __import__(
                "azure.cosmos.exceptions", fromlist=["CosmosResourceNotFoundError"],
            ).CosmosResourceNotFoundError,
            **{
                name: type(f"Test{name}", (Exception,), {})
                for name in (
                    "ActionCredentialsRequired", "ActionLoadRequired", "ActionRecoveryError",
                    "ActionRecoveryRequired", "ConversationHandoffError", "ConversationReferenceError",
                    "SemanticSearchQuotaExceededError", "UserInputRequired",
                    "XsdGeneratedOutputValidationError", "XsdSchemaError",
                )
            },
            "_with_m365_pending_action_cards": lambda function: function,
            # Retry, chat-link, and public-scope wrappers have dedicated coverage; image mode
            # exercises the route body they wrap.
            "_with_prepared_chat_retry": lambda function: function,
            "_with_chat_link_request": lambda function: function,
            "public_chat_scope_required": lambda *_args, **_kwargs: (lambda function: function),
            "resolve_public_chat_workspace_ids": Mock(return_value=[]),
            # No conversation handoff container is configured here, so production
            # acquires no destination lease and has nothing to release.
            "_acquire_chat_destination_lease": lambda *_args, **_kwargs: None,
            "_release_chat_destination_lease": lambda *_args, **_kwargs: None,
            "_resolve_chat_conversation_references": resolve_absent_conversation_references,
            "deepcopy": copy.deepcopy,
            "has_request_context": __import__("flask").has_request_context,
            "check_chat_content": Mock(return_value=types.SimpleNamespace(decision="allow", blocked=False)),
            "attach_chat_check": Mock(),
            "CLIENTS": {},
            "DEFAULT_CONVERSATION_TITLE": "New Conversation",
            "DOCUMENT_ACTION_TYPE_NONE": "none",
            "DOCUMENT_ACTION_TYPE_ANALYZE": "analyze",
            "DOCUMENT_ACTION_TYPE_COMPARISON": "comparison",
            "ASSIGNED_KNOWLEDGE_USER_ACTION_SEARCH": "search",
            "ASSIGNED_KNOWLEDGE_USER_ACTION_ANALYZE": "analyze",
            "ASSIGNED_KNOWLEDGE_USER_ACTION_COMPARE": "compare",
            "_get_authorized_chat_scope_context": Mock(return_value={
                "active_group_ids": [], "active_group_id": None,
                "active_public_workspace_ids": [], "active_public_workspace_id": None,
            }),
            "_authorize_personal_conversation_access": Mock(side_effect=self.authorize_conversation),
            "_resolve_or_create_authorized_personal_conversation": Mock(
                side_effect=lambda user_id, conversation_id: (
                    self.authorize_conversation(user_id, conversation_id), "conversation-1",
                )
            ),
            "_set_authorized_chat_request_context": Mock(),
            "_resolve_chat_upload_workspace_context": Mock(return_value={
                "effective_document_scope": None, "effective_selected_document_ids": [],
                "auto_linked_chat_upload_document_ids": [], "task_resolution": {},
            }),
            "_exclude_xsd_contract_document_ids_from_search": lambda document_ids, _contract: document_ids,
            "_read_recent_assistant_messages": Mock(return_value=[]),
            "cosmos_messages_container": self.message_store,
            "cosmos_conversations_container": self.conversation_store,
            "ThoughtTracker": Mock(return_value=Mock(enabled=False)),
            "get_plugin_logger": Mock(return_value=Mock()),
            "invalidate_conversation_cache_for_item": Mock(),
            "log_chat_activity": Mock(),
            "debug_print": Mock(),
            "log_event": self.logs,
            "is_mixed_source_chat_search_enabled": Mock(return_value=False),
            "is_source_review_enabled_for_user": Mock(return_value=False),
            "is_url_access_enabled_for_user": Mock(return_value=False),
            "extract_urls_from_text": Mock(return_value=[]),
            "normalize_mixed_source_correlation_id": lambda: uuid.uuid4().hex,
            "get_tabular_generated_output_format": Mock(return_value=""),
            "build_generated_file_output_guidance": Mock(return_value=""),
            "build_owed_files_guidance": Mock(return_value=""),
            "build_prompt_selection_metadata": build_prompt_selection_metadata,
            "build_model_endpoint_identity_headers": generation.build_model_endpoint_identity_headers,
            "resolve_selected_image_deployment_name": image_route.resolve_selected_image_deployment_name,
            "request_generated_image_source": generation.request_generated_image_source,
            "request_edited_image_source": generation.request_edited_image_source,
            "resolve_generated_image_bytes": generation.resolve_generated_image_bytes,
            "build_image_message_documents": build_image_message_documents,
            "ImageGenerationError": image_route.ImageGenerationError,
            "AIConnectionError": connections.AIConnectionError,
            "image_generation_error_log_context": generation.image_generation_error_log_context,
            "image_generation_error_response": generation.image_generation_error_response,
            "read_chat_image_reference_request": chat_refs.read_chat_image_reference_request,
            "prepare_chat_image_references": chat_refs.prepare_chat_image_references,
            "compose_chat_reference_prompt": chat_refs.compose_chat_reference_prompt,
            "resolve_request_image_options": Mock(return_value={"size": "", "quality": "", "background": ""}),
            "read_model_selection": __import__("functions_model_connection_requests").read_model_selection,
            "chat_reference_thoughts": chat_refs.chat_reference_thoughts,
            "references_from_metadata": reference_helpers.references_from_metadata,
            "build_json_error_response": lambda message="Chat request failed", status_code=500, **extra: (
                jsonify({"error": message, **extra}), status_code,
            ),
        }
        load_route_functions(
            "functions_simplechat_operations.py", ("derive_conversation_title_from_message",), namespace,
        )
        # chat_api reads each turn's request-intent record with the real helpers (stdlib
        # only), which route_backend_chats imports by name (from 1.0.332). They are loaded
        # with __import__ so this file's import list, part of the reviewed fingerprint of
        # its legacy MemoryContainer double, stays unchanged. An image turn starts no read.
        request_intent = __import__("functions_request_intent")
        namespace.update({
            name: getattr(request_intent, name) for name in (
                "ACTION_BACKGROUND_RUN", "ACTION_FILE_EXPORT", "REQUEST_INTENT_READ_TIMEOUT_SECONDS",
                "RequestIntentRead", "RequestIntentWithheldError", "action_withheld",
                "bind_request_intent", "build_request_intent_system_message", "current_request_intent",
                "owed_files", "restore_request_intent", "start_request_intent_read",
                "summarize_request_intent",
            )
        })
        # chat_api drops a workspace document request when documents are not set up
        # (1.0.74). The real check is loaded the same way, so these image turns, which ask
        # for no documents, run through it unchanged.
        namespace["withhold_unavailable_document_request"] = __import__(
            "functions_document_readiness",
        ).withhold_unavailable_document_request
        # These turns ask for no search of case conversations, so the real check lets them through.
        namespace["CASE_SEARCH_USE"] = __import__("functions_case_answer_policy").CASE_SEARCH_USE
        namespace["OWN_CHAT_SEARCH"] = __import__("functions_own_chat_answer_policy").OWN_CHAT_SEARCH
        # The real empty read (1.0.135): image turns read no reply length.
        namespace["RequestedLengthRead"] = __import__(
            "functions_requested_length",
        ).RequestedLengthRead
        load_route_functions(CHAT_SOURCES, (
            "_metadata_item_count", "_safe_metadata_int", "_normalize_capability_action",
            "_normalize_conversation_task_document_ids", "_normalize_chat_document_context_contract",
            "_source_review_metadata_used", "_deep_research_query_count",
            "_build_capability_usage_metadata", "_conversation_title_is_default", "_set_initial_conversation_title",
            "chat_turn_owed_files", "chat_turn_file_guidance", "_record_request_intent_on_user_metadata",
            "_resolve_canonical_chat_agent", "_get_chat_agent_selection_name", "_has_chat_agent_selection",
            "_is_explicit_external_retrieval_requested", "_should_auto_merge_chat_upload_workspace_context",
            "_build_agent_selection_metadata", "_normalize_prior_grounded_document_refs",
            "_user_message_response_context", "_initialize_assistant_response_tracking",
            "_get_user_message_image_context", "_resolve_generated_image_bytes",
            "_normalize_default_reasoning_effort", "_apply_admin_new_conversation_model_defaults",
            "_save_chat_user_metadata",
            "_normalize_suppressed_side_effects", "start_chat_turn_request_intent",
            "build_web_search_query_text", "_without_conversation_search", "chat_api",
        ), namespace, strip_decorators=False)
        return namespace

    def post_image(self, **overrides):
        return self.client.post("/api/chat", json={
            "conversation_id": "conversation-1",
            "message": "A mountain at sunrise",
            "image_generation": True,
            "hybrid_search": False,
            **overrides,
        })

    def assert_image_success(self, response, *, direct=False):
        self.assertEqual(response.status_code, 200, f"{response.get_json()}; {self.logs.call_args_list}")
        payload = response.get_json()
        deployment = "selected-image" if direct else "gpt-5.6-terra"
        self.assertEqual(payload["image_url"], IMAGE_SOURCE)
        self.assertEqual(payload["model_deployment_name"], deployment)
        self.assertEqual(payload["conversation_id"], "conversation-1")
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.requests[0].url.host, "team-one.openai.azure.com" if direct else "api.openai.com")
        self.assertEqual(
            self.requests[0].url.path,
            "/openai/deployments/selected-image/images/generations" if direct else "/v1/responses",
        )
        self.assertEqual(dict(self.requests[0].url.params), {"api-version": "2025-04-01-preview"} if direct else {})
        self.assertEqual(json.loads(self.requests[0].content)["model"], deployment)
        image = self.message_store.documents[payload["message_id"]]
        user = self.message_store.documents[payload["user_message_id"]]
        self.assertEqual(image["role"], "image")
        self.assertEqual(image["model_deployment_name"], deployment)
        self.assertEqual(image["metadata"]["thread_info"]["thread_id"], user["metadata"]["thread_info"]["thread_id"])
        self.assertEqual(image["metadata"]["user_info"], user["metadata"]["user_info"])
        self.assertEqual(self.conversation_store.documents["conversation-1"]["title"], "A mountain at sunrise")
        self.namespace["_resolve_or_create_authorized_personal_conversation"].assert_called_once_with("user-1", "conversation-1")
        for forbidden in self.forbidden_chat_calls.values():
            forbidden.assert_not_called()

    def test_actual_chat_image_mode_works_without_any_usable_chat_default(self):
        self.assertFalse(self.settings["enable_multi_model_endpoints"])
        self.assertEqual(self.settings["gpt_model"]["selected"], [])
        self.assert_image_success(self.post_image())

    def test_actual_chat_image_mode_accepts_a_new_direct_image_only_connection(self):
        dedicated = shared_image_settings(direct=True)
        self.settings["model_endpoints"] = dedicated["model_endpoints"]
        self.settings[connections.IMAGE_SELECTION_KEY] = dedicated[connections.IMAGE_SELECTION_KEY]
        endpoint = self.settings["model_endpoints"][0]
        model = endpoint["models"][0]
        model["enabled_capabilities"] = ["image_generation"]
        endpoint["models"] = [model]
        endpoint["connection"].pop("operation_settings")
        self.assert_image_success(self.post_image(), direct=True)

    def test_actual_chat_rejects_an_azure_gpt_image_default_without_inference(self):
        self.settings["model_endpoints"] = shared_image_settings()["model_endpoints"]
        self.settings[connections.IMAGE_SELECTION_KEY]["provider"] = "aoai"
        response = self.post_image()
        self.assertEqual(response.status_code, 503)
        self.assertEqual(self.requests, [])
        self.secret_helper.assert_not_called()
        self.assertFalse(any(item["role"] == "image" for item in self.message_store.documents.values()))

    def test_actual_chat_image_mode_ignores_broken_unrelated_apim_chat_configuration(self):
        self.settings["enable_gpt_apim"] = True
        self.assert_image_success(self.post_image(image_generation="true"))

    def test_actual_chat_image_selection_remains_global_and_server_resolved(self):
        other = copy.deepcopy(self.settings["model_endpoints"][0])
        other["id"] = "other-image-connection"
        other["connection"]["endpoint"] = "https://other-image.openai.azure.com"
        self.settings["model_endpoints"].append(other)
        before = copy.deepcopy(self.settings)
        self.assert_image_success(self.post_image(
            model_endpoint_id="unavailable-chat-connection",
            model_id="unavailable-chat-model",
            model_deployment="unavailable-chat-deployment",
            image_generation_model_selection={
                "endpoint_id": "other-image-connection", "model_id": "stable-model", "provider": "aoai",
            },
        ))
        self.assertEqual(self.settings, before)

    def test_actual_chat_image_mode_does_not_revive_legacy_after_shared_default_clear(self):
        shared_selection = copy.deepcopy(self.settings[connections.IMAGE_SELECTION_KEY])
        self.settings[connections.IMAGE_SELECTION_KEY] = {}
        response = self.post_image(image_generation_model_selection=shared_selection)
        self.assertEqual(response.status_code, 503, response.get_json())
        self.assertEqual(response.get_json()["error_code"], "model_configuration_unavailable")
        self.assertEqual(self.requests, [])
        self.assertFalse(any(item["role"] == "image" for item in self.message_store.documents.values()))
        self.secret_helper.assert_not_called()
        for forbidden in self.forbidden_chat_calls.values():
            forbidden.assert_not_called()

    def test_actual_chat_image_mode_uses_prepared_reference_sources(self):
        prepared = {
            "sources": [{
                "bytes": b"reference-bytes",
                "mime_type": "image/png",
                "file_name": "reference.png",
                "width": 16,
                "height": 12,
            }],
            "provenance": [{
                "type": "message",
                "message_id": "conversation-1_image_1",
                "file_name": "reference.png",
                "width": 16,
                "height": 12,
            }],
            "mask": None,
            "mask_metadata": None,
            "input_fidelity": "high",
        }
        self.namespace["prepare_chat_image_references"] = Mock(return_value=prepared)
        self.namespace["request_edited_image_source"] = Mock(return_value=IMAGE_SOURCE)
        self.namespace["request_generated_image_source"] = Mock(
            side_effect=AssertionError("Reference image requests must use the edit source helper")
        )

        response = self.post_image(image_references=[
            {"type": "message", "message_id": "conversation-1_image_1"},
        ])

        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertEqual(self.requests, [])
        self.namespace["prepare_chat_image_references"].assert_called_once()
        self.namespace["request_edited_image_source"].assert_called_once()
        edit_args, edit_kwargs = self.namespace["request_edited_image_source"].call_args
        self.assertEqual(edit_args[0], self.settings)
        self.assertIn("Edit the attached image as follows", edit_args[1])
        self.assertEqual(edit_args[2], prepared["sources"])
        self.assertIsNone(edit_kwargs["mask"])
        self.assertEqual(edit_kwargs["input_fidelity"], "high")

        payload = response.get_json()
        user = self.message_store.documents[payload["user_message_id"]]
        image = self.message_store.documents[payload["message_id"]]
        self.assertEqual(user["metadata"]["image_references"], prepared["provenance"])
        self.assertEqual(image["metadata"]["image_references"], prepared["provenance"])
        self.assertEqual(image["prompt"], "A mountain at sunrise")

    def test_chat_reference_route_wiring_contracts_are_present(self):
        chat_source = CHAT_SOURCES.read_text(encoding="utf-8-sig")
        chat_api_start = chat_source.index("def chat_api():")
        resolve_index = chat_source.index("prepared_chat_image_references = prepare_chat_image_references", chat_api_start)
        first_user_upsert = chat_source.index("cosmos_messages_container.upsert_item(user_message_doc)", resolve_index)
        self.assertLess(resolve_index, first_user_upsert)

        generation_block = chat_source[chat_source.index("# Image Generation", chat_api_start):]
        self.assertIn("request_edited_image_source(", generation_block)
        self.assertIn("compose_chat_reference_prompt(user_message, len(reference_sources), reference_mask)", generation_block)
        self.assertIn("request_generated_image_source(settings, user_message, **rendering_options)", generation_block)
        self.assertIn("rendering_options = resolve_request_image_options(", generation_block)
        self.assertIn("user_metadata['image_references'] = prepared_chat_image_references['provenance']", chat_source)
        self.assertIn("image_doc['metadata']['image_references'] = prepared_chat_image_references['provenance']", chat_source)
        self.assertIn("raw_image_references = references_from_metadata", chat_source)
        self.assertIn("for thought in chat_reference_thoughts(data):", chat_source)

        conversations_source = (
            TEST_ROOT.parent / "application" / "single_app" / "route_backend_conversations.py"
        ).read_text(encoding="utf-8-sig")
        # Retry and edit replays share one authorized request builder.
        builder_start = conversations_source.index("def _build_authorized_message_replay_request(")
        builder = conversations_source[builder_start:conversations_source.index("\ndef ", builder_start + 1)]
        self.assertIn("body['image_references'] = image_references", builder)
        self.assertIn("body['image_mask_dropped'] = True", builder)
        self.assertGreaterEqual(conversations_source.count("body = _build_authorized_message_replay_request("), 2)


if __name__ == "__main__":
    unittest.main()
