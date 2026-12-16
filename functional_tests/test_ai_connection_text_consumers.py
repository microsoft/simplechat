# test_ai_connection_text_consumers.py
"""Behavioral regression tests for shared AI Connection text-consumer guards.

Version: 0.261.550
Implemented in: 0.261.105
Canonical endpoint protocol and strict credential regressions: 0.261.106
Custom request identity and strict hydration merge coverage: 0.261.113
Post-merge shared chat-catalog coverage updated in: 0.261.429
Model persona consumer coverage updated in: 0.261.461 and scoped in: 0.261.463

Execute the real consumer function bodies with the real import-safe capability
module. SDK, credential, settings-store, and authorization seams stay in memory;
these tests do not initialize the application or contact Azure.
"""

import ast
import base64
import copy
import io
import json
import logging
import mimetypes
import sys
import unittest
from copy import deepcopy
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional
from unittest.mock import Mock, patch, sentinel
from urllib.parse import urlparse


APP_ROOT = Path(__file__).resolve().parents[1] / "application" / "single_app"
sys.path.insert(0, str(APP_ROOT))
# Only the pure capability modules are imported after establishing the app path.
import functions_ai_connections as connections
from functions_chat_model_catalog import build_chat_model_catalog
from functions_model_capabilities import (
    REASONING_IDENTIFIER_FIELDS,
    is_vision_capable_model,
    project_model_budget_metadata,
    resolve_model_reasoning_policy,
)
from functions_model_endpoint_providers import get_model_endpoint_provider, normalize_custom_endpoint_url_mode
from functions_model_endpoint_types import (
    DEFAULT_ANTHROPIC_VERSION,
    MODEL_ENDPOINT_PROVIDER_CUSTOM,
    find_enabled_model_endpoint_for_model_name,
    get_model_endpoint_api_type,
    resolve_model_endpoint_request_model,
)
from functions_workflow_context import wrap_workflow_model_client
from functions_model_endpoint_validation import (
    ModelEndpointValidationError,
    endpoint_uses_mai_chat_completions,
    endpoint_uses_openai_style_protocol,
)
from functions_model_endpoint_urls import routing_schema_version
from functions_model_persona import active_model_persona_markdown
from functions_model_endpoint_urls import normalize_endpoint_text


def model(name="gpt-4o", **overrides):
    return {
        "id": "selected-model",
        "deploymentName": "custom-deployment",
        "modelName": name,
        "enabled": True,
        **overrides,
    }


def endpoint(models=None, **overrides):
    return {
        "id": "selected-endpoint",
        "name": "Test connection",
        "provider": "aoai",
        "enabled": True,
        "connection": {
            "endpoint": "https://example.test/openai",
            "openai_api_version": "2025-01-01-preview",
        },
        "auth": {"type": "api_key", "api_key": "test-only-key"},
        "models": [model()] if models is None else deepcopy(models),
        **overrides,
    }


def incompatible_models():
    return [
        model("gpt-image-1"),
        model("dall-e-3"),
        model("text-embedding-3-large"),
        model(enabled_capabilities=["image_generation"]),
        model("private-alias", supportsChat=False),
        model("private-alias", enabled=False),
    ]


@lru_cache(maxsize=None)
def source_tree(filename):
    return ast.parse((APP_ROOT / filename).read_text(encoding="utf-8"), filename=filename)


def load_boundaries(filename, names, extra=None, *, constants=(), register_chat=False):
    namespace = {
        "Any": Any, "Dict": Dict, "List": List, "Optional": Optional,
        "deepcopy": deepcopy,
        "AIConnectionError": connections.AIConnectionError,
        "require_model_capability": connections.require_model_capability,
        "supports_model_capability": connections.supports_model_capability,
        "filter_model_endpoints_by_capability": connections.filter_model_endpoints_by_capability,
        "REASONING_IDENTIFIER_FIELDS": REASONING_IDENTIFIER_FIELDS,
        "resolve_model_reasoning_policy": resolve_model_reasoning_policy,
        "project_model_budget_metadata": project_model_budget_metadata,
        "normalize_custom_endpoint_url_mode": normalize_custom_endpoint_url_mode,
        "DEFAULT_ANTHROPIC_VERSION": DEFAULT_ANTHROPIC_VERSION,
        "MODEL_ENDPOINT_PROVIDER_CUSTOM": MODEL_ENDPOINT_PROVIDER_CUSTOM,
        "ModelEndpointValidationError": ModelEndpointValidationError,
        "endpoint_uses_mai_chat_completions": endpoint_uses_mai_chat_completions,
        "get_model_endpoint_provider": get_model_endpoint_provider,
        "get_model_endpoint_api_type": get_model_endpoint_api_type,
        "routing_schema_version": routing_schema_version,
        "resolve_model_endpoint_request_model": resolve_model_endpoint_request_model,
        "resolve_capability_model_selection": connections.resolve_capability_model_selection,
        "register_capability_client_factory": connections.register_capability_client_factory,
        "normalize_model_endpoints": lambda values: (deepcopy(values), False),
        "sanitize_model_endpoints_for_frontend": lambda endpoints, **_kwargs: deepcopy(endpoints),
        "wrap_workflow_model_client": wrap_workflow_model_client,
        "keyvault_model_endpoint_get_helper": Mock(side_effect=lambda value, *args, **kwargs: deepcopy(value)),
        "SecretReturnType": SimpleNamespace(VALUE="value"),
        "build_model_endpoint_identity_headers": Mock(return_value={}),
        "active_model_persona_markdown": active_model_persona_markdown,
        "bind_model_endpoint_request_policy": (
            lambda client, _route, **_kwargs: client
        ),
        "debug_print": Mock(),
        "ensure_governance_access": lambda *_args, **_kwargs: None,
        "cognitive_services_scope": "https://cognitiveservices.azure.com/.default",
        "MODEL_ENDPOINT_PROTOCOL_AZURE_OPENAI": "azure_openai",
        "MODEL_ENDPOINT_PROTOCOL_ANTHROPIC": "anthropic",
        "MODEL_ENDPOINT_PROTOCOL_OPENAI_STYLE": "openai_style",
        "infer_model_endpoint_protocol": lambda *args: "azure_openai",
        "resolve_model_inference_endpoint": lambda endpoint, **kwargs: endpoint,
        "resolve_model_token_budget": Mock(return_value=sentinel.budget),
        "model_endpoint_inference_api": lambda *args, **kwargs: "chat_completions",
        "AnthropicSemanticKernelChatCompletion": type(
            "AnthropicSemanticKernelChatCompletion", (), {}
        ),
        "copy": copy,
        "validate_model_endpoint_api_version": lambda *args, **kwargs: None,
        "AzureOpenAI": Mock(return_value=sentinel.client),
        "_build_azure_chat_completion": Mock(return_value=sentinel.service),
    }
    namespace.update(extra or {})
    tree = source_tree(filename)
    nodes = [
        node for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name in names
    ]
    assert {node.name for node in nodes} == set(names)
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id in constants for target in node.targets
        ):
            nodes.append(node)
        if register_chat and isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
            if isinstance(node.value.func, ast.Name) and node.value.func.id == "register_capability_client_factory":
                nodes.append(node)
    nodes.sort(key=lambda node: node.lineno)
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(APP_ROOT / filename), "exec"), namespace)
    return namespace


class AIConnectionTextConsumerTests(unittest.TestCase):
    def test_chat_catalog_projects_each_scope_without_mutating_connections(self):
        records = [
            model(),
            model("private-chat-alias", id="legacy", deploymentName="legacy"),
            *incompatible_models(),
        ]
        shared = endpoint(records)
        original = deepcopy(shared)
        governance_checks = []
        with (
            patch(
                "functions_chat_model_catalog.filter_chat_model_endpoints_by_governance",
                side_effect=lambda user, values, feature: (
                    governance_checks.append((user, feature)) or values
                ),
            ),
            patch("functions_chat_model_catalog._get_group_model_endpoints", return_value=[shared]),
            patch(
                "functions_chat_model_catalog._normalize_model_endpoints",
                side_effect=lambda values: (values, False),
            ),
            patch(
                "functions_chat_model_catalog._sanitize_model_endpoints_for_frontend",
                side_effect=lambda values, **kwargs: values,
            ),
        ):
            catalog = build_chat_model_catalog(
                user_id="reader",
                settings={
                    "enable_multi_model_endpoints": True,
                    "model_endpoints": [shared],
                    "allow_user_custom_endpoints": True,
                    "enable_group_workspaces": True,
                    "allow_group_custom_endpoints": True,
                },
                user_settings_dict={"personal_model_endpoints": [shared]},
                user_groups_raw=[{"id": "group-one", "name": "Group"}],
            )
        self.assertEqual(len(catalog), 6)
        self.assertEqual({item["model_id"] for item in catalog}, {"selected-model", "legacy"})
        self.assertEqual(len({item["selection_key"] for item in catalog}), 6)
        self.assertEqual({item["scope_type"] for item in catalog}, {"global", "personal", "group"})
        self.assertEqual(len(governance_checks), 3)
        self.assertEqual(shared, original)

    def test_chat_catalog_exposes_persona_state_and_visible_text_only(self):
        shared = endpoint([model(
            persona_enabled=True,
            persona_markdown="Be concise.",
            persona_text_visible=True,
        )])
        with (
            patch(
                "functions_chat_model_catalog.filter_chat_model_endpoints_by_governance",
                side_effect=lambda user, values, feature: values,
            ),
            patch(
                "functions_chat_model_catalog._normalize_model_endpoints",
                side_effect=lambda values: (values, False),
            ),
            patch(
                "functions_chat_model_catalog._sanitize_model_endpoints_for_frontend",
                side_effect=lambda values, **kwargs: values,
            ),
        ):
            catalog = build_chat_model_catalog(
                user_id="reader",
                settings={
                    "enable_multi_model_endpoints": True,
                    "model_endpoints": [shared],
                },
                user_settings_dict={},
                user_groups_raw=[],
            )
        self.assertTrue(catalog[0]["persona_enabled"])
        self.assertTrue(catalog[0]["persona_text_visible"])
        self.assertEqual(catalog[0]["persona_markdown"], "Be concise.")

        shared["models"][0]["persona_text_visible"] = False
        hidden = deepcopy(shared["models"][0])
        hidden.pop("persona_markdown")
        with (
            patch(
                "functions_chat_model_catalog.filter_chat_model_endpoints_by_governance",
                side_effect=lambda user, values, feature: values,
            ),
            patch(
                "functions_chat_model_catalog._normalize_model_endpoints",
                side_effect=lambda values: (values, False),
            ),
            patch(
                "functions_chat_model_catalog._sanitize_model_endpoints_for_frontend",
                side_effect=lambda values, **kwargs: [
                    {**values[0], "models": [hidden]}
                ],
            ),
        ):
            hidden_catalog = build_chat_model_catalog(
                user_id="reader",
                settings={
                    "enable_multi_model_endpoints": True,
                    "model_endpoints": [shared],
                },
                user_settings_dict={},
                user_groups_raw=[],
            )
        self.assertTrue(hidden_catalog[0]["persona_enabled"])
        self.assertFalse(hidden_catalog[0]["persona_text_visible"])
        self.assertEqual(hidden_catalog[0]["persona_markdown"], "")

    def test_scoped_context_resolution_rejects_images_before_secret_hydration(self):
        for scope in ("global", "user", "group"):
            for record in [*incompatible_models(), model("private-chat-alias")]:
                with self.subTest(scope=scope, record=record):
                    selected = endpoint([record])
                    settings = {
                        "enable_multi_model_endpoints": True,
                        "model_endpoints": [selected] if scope == "global" else [],
                        "allow_user_custom_endpoints": scope == "user",
                        "allow_group_custom_endpoints": scope == "group",
                    }
                    helpers = load_boundaries("functions_model_endpoint_runtime.py", {
                        "_append_model_endpoint_candidate", "resolve_model_endpoint_from_context",
                    })
                    role_check = Mock()
                    governed = Mock(side_effect=lambda user, values, feature: values)
                    stores = {
                        "functions_group": SimpleNamespace(
                            get_group_model_endpoints=lambda group: [selected], assert_group_role=role_check,
                        ),
                        "functions_settings": SimpleNamespace(
                            get_user_settings=lambda user: {"settings": {"personal_model_endpoints": [selected]}},
                            normalize_model_endpoints=helpers["normalize_model_endpoints"],
                        ),
                        "functions_keyvault": SimpleNamespace(
                            SecretReturnType=helpers["SecretReturnType"],
                            keyvault_model_endpoint_get_helper=helpers["keyvault_model_endpoint_get_helper"],
                        ),
                        "functions_governance": SimpleNamespace(filter_governed_model_endpoints=governed),
                    }
                    context = {
                        "endpoint_id": selected["id"], "model_id": record["id"], "user_id": "reader",
                        "active_group_ids": ["group-one"] if scope == "group" else [],
                    }
                    with patch.dict(sys.modules, stores):
                        if connections.supports_model_capability(record):
                            resolved = helpers["resolve_model_endpoint_from_context"](settings, context, authorize=True)
                            self.assertEqual(resolved["models"], [record])
                            self.assertEqual(helpers["keyvault_model_endpoint_get_helper"].call_args.kwargs["scope"], scope)
                        else:
                            with self.assertRaises(connections.AIConnectionError):
                                helpers["resolve_model_endpoint_from_context"](settings, context, authorize=True)
                            helpers["keyvault_model_endpoint_get_helper"].assert_not_called()
                    if scope == "group":
                        role_check.assert_called_once_with(
                            "reader", "group-one", allowed_roles=("Owner", "Admin", "DocumentManager", "User"),
                        )
                    self.assertTrue(governed.called)

    def test_chat_factories_validate_metadata_and_name_only_overrides(self):
        helpers = load_boundaries("functions_model_endpoint_runtime.py", {
            "_require_chat_model_for_endpoint", "build_model_endpoint_sync_chat_client",
            "build_semantic_kernel_chat_service_for_model",
        })
        for record in incompatible_models():
            with self.subTest(record=record):
                selected = endpoint([record])
                with self.assertRaises(connections.AIConnectionError):
                    helpers["build_model_endpoint_sync_chat_client"](
                        selected["auth"], "aoai", selected["connection"]["endpoint"], "v1",
                        record["deploymentName"], endpoint_config=selected,
                    )
                with self.assertRaises(connections.AIConnectionError):
                    helpers["build_semantic_kernel_chat_service_for_model"](
                        "gpt-4o", {}, model_context={"model_id": record["id"]},
                        resolved_model_endpoint=selected,
                    )
        with self.assertRaises(connections.AIConnectionError):
            helpers["build_semantic_kernel_chat_service_for_model"]("gpt-image-1", {})
        with self.assertRaises(connections.AIConnectionError):
            helpers["build_model_endpoint_sync_chat_client"](
                {"type": "api_key", "api_key": "test-key"}, "aoai", "https://example.test", "v1", "gpt-image-1",
            )
        helpers["AzureOpenAI"].assert_not_called()
        helpers["_build_azure_chat_completion"].assert_not_called()
        selected = endpoint([model("private-chat-alias")])
        service, protocol = helpers["build_semantic_kernel_chat_service_for_model"](
            "stale-deployment", {}, model_context={"model_id": "selected-model"},
            resolved_model_endpoint=selected,
        )
        self.assertIs(service, sentinel.service)
        self.assertEqual(protocol, "azure_openai")
        self.assertEqual(helpers["_build_azure_chat_completion"].call_args.kwargs["deployment_name"], "custom-deployment")
        with self.assertRaises(connections.AIConnectionError):
            helpers["build_semantic_kernel_chat_service_for_model"](
                "custom-deployment", {}, model_context={"model_id": "forged-model"}, resolved_model_endpoint=selected,
            )
        selected["models"].insert(0, model(
            "custom-deployment", id="image-alias", deploymentName="images", enabled_capabilities=["image_generation"],
        ))
        client, _ = helpers["build_model_endpoint_sync_chat_client"](
            selected["auth"], "aoai", selected["connection"]["endpoint"], "v1",
            "custom-deployment", endpoint_config=selected,
        )
        self.assertIs(client, sentinel.client)

    def test_chat_binding_registers_adapter_and_preserves_factory_arguments(self):
        selected = endpoint()
        settings = {"enable_multi_model_endpoints": True, "model_endpoints": [selected]}
        binding = connections.ModelBinding("chat", {
            "endpoint_id": selected["id"], "model_id": "selected-model", "provider": "aoai",
        }, selected, selected["models"][0])
        builder = Mock(return_value=(sentinel.client, "azure_openai"))
        hydrated = deepcopy(selected)
        hydrated["auth"]["api_key"] = "hydrated-test-key"
        hydrate = Mock(return_value=hydrated)
        vault = SimpleNamespace(
            SecretReturnType=SimpleNamespace(VALUE="value"),
            keyvault_model_endpoint_get_helper=hydrate,
        )
        with patch.dict(connections._CLIENT_FACTORIES), patch.dict(sys.modules, {"functions_keyvault": vault}):
            load_boundaries("functions_model_endpoint_runtime.py", {
                "_require_chat_model_for_endpoint", "build_chat_connection_client",
            }, {
                "build_model_endpoint_sync_chat_client": builder,
            }, register_chat=True)
            self.assertIs(connections.create_capability_client(binding, settings), sentinel.client)
        hydrate.assert_called_once_with(selected, selected["id"], scope="global", return_type="value")
        builder.assert_called_once_with(
            hydrated["auth"], "aoai", selected["connection"]["endpoint"],
            selected["connection"]["openai_api_version"], deployment_name="custom-deployment",
            api_type="", url_mode="", anthropic_version=DEFAULT_ANTHROPIC_VERSION,
            allow_private_custom_endpoints=False, allow_insecure_custom_endpoints=False,
            custom_endpoint_ca_bundle_path="",
            settings=settings, endpoint_config=hydrated, model_id="selected-model",
            # 864bfe8eb: only routing-schema-2 endpoints resolve a route.
            resolved_route=None,
        )

    def test_sync_factory_uses_canonical_identity_and_keeps_legacy_name_only_calls(self):
        # 87c0891fe moved endpoint_uses_openai_style_protocol into
        # functions_model_endpoint_validation; model_endpoint_clients imports it.
        protocols = load_boundaries("model_endpoint_clients.py", {
            "get_endpoint_path", "is_anthropic_model", "infer_model_endpoint_protocol",
        }, {
            "urlparse": urlparse, "normalize_endpoint_text": normalize_endpoint_text,
            "endpoint_uses_openai_style_protocol": endpoint_uses_openai_style_protocol,
        },
            constants=("ANTHROPIC_MODEL_MARKERS",))
        for record, deployment, expected in (
            (model("claude-sonnet-4"), "custom-deployment", "anthropic"),
            (model("", behavior_name="claude-sonnet-4"), "custom-deployment", "anthropic"),
            (model("gpt-4o", deploymentName="claude-team-assistant"), "claude-team-assistant", "openai_style"),
            (None, "claude-sonnet-4", "anthropic"),
            (None, "gpt-4o", "openai_style"),
        ):
            with self.subTest(record=record, deployment=deployment):
                selected = endpoint([record], provider="new_foundry") if record is not None else None
                helpers = load_boundaries("functions_model_endpoint_runtime.py", {
                    "_require_chat_model_for_endpoint", "build_model_endpoint_sync_chat_client",
                }, {
                    "infer_model_endpoint_protocol": protocols["infer_model_endpoint_protocol"],
                    "build_anthropic_chat_client": Mock(return_value=sentinel.client),
                    "build_openai_style_chat_client": Mock(return_value=sentinel.client),
                })
                client, protocol = helpers["build_model_endpoint_sync_chat_client"](
                    {"type": "api_key", "api_key": "test-only-key"}, "new_foundry",
                    "https://selected.services.ai.azure.com/api/projects/test", "v1", deployment,
                    endpoint_config=selected,
                )
                self.assertIs(client, sentinel.client)
                self.assertEqual(protocol, expected)
                helpers["AzureOpenAI"].assert_not_called()
                if expected == "anthropic":
                    helpers["build_anthropic_chat_client"].assert_called_once_with(
                        endpoint="https://selected.services.ai.azure.com/api/projects/test",
                        api_key="test-only-key", extra_headers={},
                    )
                    helpers["build_openai_style_chat_client"].assert_not_called()
                else:
                    helpers["build_openai_style_chat_client"].assert_called_once_with(
                        "test-only-key", "https://selected.services.ai.azure.com/api/projects/test", "v1",
                        # 864bfe8eb passes the canonical model name for the request policy.
                        default_headers={}, model_name="gpt-4o",
                    )
                    helpers["build_anthropic_chat_client"].assert_not_called()

    def test_sync_factory_exact_model_id_prevents_alias_based_protocol_retargeting(self):
        selected = endpoint([
            model("gpt-4o", id="other-model"),
            model("claude-sonnet-4"),
        ], provider="new_foundry")
        infer = Mock(return_value="anthropic")
        helpers = load_boundaries("functions_model_endpoint_runtime.py", {
            "_require_chat_model_for_endpoint", "build_model_endpoint_sync_chat_client",
        }, {
            "infer_model_endpoint_protocol": infer,
            "build_anthropic_chat_client": Mock(return_value=sentinel.client),
        })
        client, protocol = helpers["build_model_endpoint_sync_chat_client"](
            selected["auth"], "new_foundry", selected["connection"]["endpoint"], "v1",
            "custom-deployment", endpoint_config=selected, model_id="selected-model",
        )
        self.assertIs(client, sentinel.client)
        self.assertEqual(protocol, "anthropic")

        infer.assert_called_once_with("new_foundry", selected["connection"]["endpoint"], "claude-sonnet-4", "")
        with self.assertRaises(connections.AIConnectionError):
            helpers["build_model_endpoint_sync_chat_client"](
                selected["auth"], "new_foundry", selected["connection"]["endpoint"], "v1",
                "custom-deployment", endpoint_config=selected, model_id="missing-model",
            )
        self.assertEqual(helpers["build_anthropic_chat_client"].call_count, 1)
        helpers["AzureOpenAI"].assert_not_called()
        selected = endpoint([model("claude-sonnet-4", id="")], provider="new_foundry")
        client, protocol = helpers["build_model_endpoint_sync_chat_client"](
            selected["auth"], "new_foundry", selected["connection"]["endpoint"], "v1",
            "custom-deployment", endpoint_config=selected, model_id="custom-deployment",
        )
        self.assertIs(client, sentinel.client)
        self.assertEqual(protocol, "anthropic")
        self.assertEqual(infer.call_args.args[-2], "claude-sonnet-4")

    def test_sync_factory_does_not_infer_persona_without_exact_model_id(self):
        selected = endpoint([model(
            persona_enabled=True,
            persona_markdown="Only exact identity receives this.",
        )])
        binder = Mock(side_effect=lambda client, *_args, **_kwargs: client)
        helpers = load_boundaries("functions_model_endpoint_runtime.py", {
            "_require_chat_model_for_endpoint", "build_model_endpoint_sync_chat_client",
        }, {
            "bind_model_endpoint_request_policy": binder,
            "infer_model_endpoint_protocol": lambda *_args: "azure_openai",
        })

        helpers["build_model_endpoint_sync_chat_client"](
            selected["auth"], "aoai", selected["connection"]["endpoint"],
            selected["connection"]["openai_api_version"],
            selected["models"][0]["deploymentName"],
            endpoint_config=selected,
        )
        assert binder.call_args.kwargs["persona_markdown"] == ""

        helpers["build_model_endpoint_sync_chat_client"](
            selected["auth"], "aoai", selected["connection"]["endpoint"],
            selected["connection"]["openai_api_version"],
            selected["models"][0]["deploymentName"],
            endpoint_config=selected,
            model_id="selected-model",
        )
        assert binder.call_args.kwargs["persona_markdown"] == "Only exact identity receives this."

    def test_chat_binding_strict_credentials_fail_safely_before_client_creation(self):
        selected = endpoint()
        binding = connections.ModelBinding("chat", {
            "endpoint_id": selected["id"], "model_id": "selected-model", "provider": "aoai",
        }, selected, selected["models"][0])
        builder = Mock(return_value=(sentinel.client, "azure_openai"))
        hydrate = Mock(side_effect=RuntimeError("PRIVATE credential reference and provider response"))
        vault = SimpleNamespace(
            SecretReturnType=SimpleNamespace(VALUE="value"), keyvault_model_endpoint_get_helper=hydrate,
        )
        helpers = load_boundaries("functions_model_endpoint_runtime.py", {
            "_require_chat_model_for_endpoint", "build_chat_connection_client",
        }, {"build_model_endpoint_sync_chat_client": builder})
        with patch.dict(sys.modules, {"functions_keyvault": vault}):
            with self.assertRaises(connections.AIConnectionError) as error:
                helpers["build_chat_connection_client"](binding, {}, strict_credentials=True)
        self.assertEqual(error.exception.code, "model_configuration_unavailable")
        self.assertNotIn("PRIVATE", str(error.exception))
        self.assertTrue(error.exception.__suppress_context__)
        hydrate.assert_called_once_with(
            selected, selected["id"], scope="global", return_type="value", strict=True,
        )
        builder.assert_not_called()

    def test_custom_chat_binding_keeps_request_identity_and_strict_saved_selection(self):
        for api_type in ("openai", "azure_openai", "anthropic", "gemini"):
            with self.subTest(api_type=api_type):
                selected = endpoint([
                    model("gpt-image-1", id="image-model"),
                    model("gateway-chat-model", supportsChat=True),
                ], provider="custom", api_type=api_type)
                original = deepcopy(selected)
                binding = connections.ModelBinding("chat", {
                    "endpoint_id": selected["id"], "model_id": "selected-model", "provider": "custom",
                }, selected, selected["models"][1])
                hydrated = deepcopy(selected)
                hydrated["auth"]["api_key"] = "hydrated-test-key"
                hydrate = Mock(return_value=hydrated)
                builder = Mock(return_value=(sentinel.client, "custom-protocol"))
                helpers = load_boundaries("functions_model_endpoint_runtime.py", {
                    "_require_chat_model_for_endpoint", "build_chat_connection_client",
                }, {"build_model_endpoint_sync_chat_client": builder})
                vault = SimpleNamespace(
                    SecretReturnType=SimpleNamespace(VALUE="value"),
                    keyvault_model_endpoint_get_helper=hydrate,
                )
                with patch.dict(sys.modules, {"functions_keyvault": vault}):
                    self.assertIs(
                        helpers["build_chat_connection_client"](binding, {}, strict_credentials=True),
                        sentinel.client,
                    )
                hydrate.assert_called_once_with(
                    selected, selected["id"], scope="global", return_type="value", strict=True,
                )
                expected_request_model = "custom-deployment" if api_type == "azure_openai" else "gateway-chat-model"
                self.assertEqual(builder.call_args.kwargs["deployment_name"], expected_request_model)
                self.assertEqual(builder.call_args.kwargs["model_id"], "selected-model")
                self.assertEqual(builder.call_args.kwargs["endpoint_config"], hydrated)
                self.assertEqual(builder.call_args.args[0]["api_key"], "hydrated-test-key")
                self.assertEqual(selected, original)

    def test_custom_chat_binding_rejects_registry_only_or_stale_models_before_hydration(self):
        for api_type, record, selected_id in (
            ("openai", model("", deploymentName="", supportsChat=True), "selected-model"),
            ("azure_openai", model("gateway-chat-model", deploymentName="", supportsChat=True), "selected-model"),
            ("openai", model("gateway-chat-model", supportsChat=True), "missing-model"),
        ):
            with self.subTest(api_type=api_type, selected_id=selected_id):
                selected = endpoint([record], provider="custom", api_type=api_type)
                binding = connections.ModelBinding("chat", {
                    "endpoint_id": selected["id"], "model_id": selected_id, "provider": "custom",
                }, selected, record)
                hydrate = Mock()
                builder = Mock()
                helpers = load_boundaries("functions_model_endpoint_runtime.py", {
                    "_require_chat_model_for_endpoint", "build_chat_connection_client",
                }, {"build_model_endpoint_sync_chat_client": builder})
                vault = SimpleNamespace(
                    SecretReturnType=SimpleNamespace(VALUE="value"),
                    keyvault_model_endpoint_get_helper=hydrate,
                )
                with patch.dict(sys.modules, {"functions_keyvault": vault}):
                    with self.assertRaises(connections.AIConnectionError):
                        helpers["build_chat_connection_client"](binding, {}, strict_credentials=True)
                hydrate.assert_not_called()
                builder.assert_not_called()

    def test_agent_catalog_keeps_foundry_projects_without_forcing_chat_mode(self):
        image = endpoint([model("gpt-image-1")], provider="new_foundry")
        project = endpoint([], id="foundry-project", provider="new_foundry")
        settings = {"model_endpoints": [image, project], "enable_multi_model_endpoints": False}
        original = deepcopy(settings)
        helpers = load_boundaries("route_backend_agents.py", {
            "build_combined_model_endpoints", "get_global_agent_settings",
        }, {
            "collect_agent_model_endpoints": load_boundaries("functions_agent_model_endpoints.py", {
                "collect_agent_model_endpoints",
            }, {"get_user_settings": Mock(), "get_group_model_endpoints": Mock()})["collect_agent_model_endpoints"],
            "get_settings": lambda: settings,
            "get_global_agents": lambda: [],
            # 88a167097 marks the response no-store, so jsonify returns a response.
            "jsonify": lambda values: SimpleNamespace(json=values, headers={}),
        })
        response = helpers["get_global_agent_settings"]()
        self.assertEqual("no-store", response.headers["Cache-Control"])
        result = response.json
        self.assertFalse(result["enable_multi_model_endpoints"])
        self.assertEqual([item["id"] for item in result["model_endpoints"]], [image["id"], project["id"]])
        self.assertTrue(all(item["models"] == [] for item in result["model_endpoints"]))
        self.assertEqual(settings, original)

    def test_native_agent_options_filter_models_but_retain_project_choices(self):
        selected = endpoint([model(), *incompatible_models()], scope="global")
        project = endpoint([], id="foundry-project", provider="new_foundry", scope="global")
        image = endpoint([model("gpt-image-1")], scope="global")
        settings_module = SimpleNamespace(sanitize_settings_for_user=deepcopy)
        governance = SimpleNamespace(
            ensure_governance_access=Mock(), filter_governed_model_endpoints=lambda user, values, feature: values,
        )
        # The real Key Vault reminder helper both editor option builders share is loaded
        # with the builder, so the test exercises the block the route actually returns.
        helpers = load_boundaries("functions_workspace_authoring.py", {
            "_project_agent_editor_endpoints", "build_agent_editor_options", "build_secret_reminder_defaults",
        }, {
            "ensure_editor_options_access": lambda user, settings: True,
            "ensure_editor_access": Mock(),
            "import_module": lambda name: {"functions_settings": settings_module, "functions_governance": governance}[name],
            "editor_secret_paths": lambda *args: [],
        }, constants=("_OPTION_DEFAULTS", "_BUILTIN_ACTIONS", "_AGENT_TYPES"))
        options = helpers["build_agent_editor_options"]("reader", {}, [selected, project])
        self.assertEqual(options["model_endpoints"][0]["models"], [model()])
        self.assertEqual(options["model_endpoints"][1]["id"], "foundry-project")
        legacy = helpers["build_agent_editor_options"]("reader", {}, [image, project])
        self.assertFalse(legacy["settings"]["enable_multi_model_endpoints"])
        self.assertEqual(len(legacy["model_endpoints"]), 2)
        self.assertEqual(len(selected["models"]), 1 + len(incompatible_models()))

    def test_agent_saved_bindings_and_semantic_kernel_binding_are_guarded(self):
        summaries = load_boundaries("route_backend_agents.py", {
            "_summarize_model_binding", "_format_model_provider_label",
        })
        runtime = load_boundaries("semantic_kernel_loader.py", {"resolve_multi_endpoint_agent_binding"})
        for record in incompatible_models():
            with self.subTest(record=record):
                selected = endpoint([record], _endpoint_scope="group")
                summary = summaries["_summarize_model_binding"]([selected], {
                    "endpoint_id": selected["id"], "model_id": record["id"],
                })
                self.assertFalse(summary["valid"])
                with self.assertRaises(connections.AIConnectionError):
                    runtime["resolve_multi_endpoint_agent_binding"]([selected], selected["id"], record["id"])
        runtime["keyvault_model_endpoint_get_helper"].assert_not_called()
        selected = endpoint([model("private-chat-alias")], _endpoint_scope="group")
        binding = runtime["resolve_multi_endpoint_agent_binding"]([selected], selected["id"], "selected-model")
        self.assertEqual(binding["deployment"], "custom-deployment")
        self.assertEqual(runtime["keyvault_model_endpoint_get_helper"].call_args.kwargs["scope"], "group")

    def test_agent_service_factory_explicitly_disables_model_personas(self):
        builder = Mock(return_value=(sentinel.agent_service, "azure_openai"))
        helpers = load_boundaries(
            "semantic_kernel_loader.py",
            {"create_model_endpoint_chat_completion_service"},
            {"build_semantic_kernel_chat_service_for_model": builder},
        )
        resolved_endpoint = endpoint()
        service = helpers["create_model_endpoint_chat_completion_service"](
            {
                "endpoint": resolved_endpoint["connection"]["endpoint"],
                "deployment": "custom-deployment",
                "model_provider": "aoai",
                "model_endpoint_id": resolved_endpoint["id"],
                "model_id": "selected-model",
                "resolved_model_endpoint": resolved_endpoint,
            },
            "agent-test",
            settings={},
        )
        self.assertIs(service, sentinel.agent_service)
        self.assertFalse(builder.call_args.kwargs["apply_model_persona"])

    def test_semantic_kernel_model_context_can_disable_agent_tabular_personas(self):
        selected = endpoint([model(
            persona_enabled=True,
            persona_markdown="Do not send to agent tabular work.",
        )])
        service = SimpleNamespace(client=SimpleNamespace())
        binder = Mock(side_effect=lambda client, *_args, **_kwargs: client)
        helpers = load_boundaries("functions_model_endpoint_runtime.py", {
            "_require_chat_model_for_endpoint", "build_semantic_kernel_chat_service_for_model",
        }, {
            "_build_azure_chat_completion": Mock(return_value=service),
            "bind_model_endpoint_request_policy": binder,
        })
        helpers["build_semantic_kernel_chat_service_for_model"](
            "custom-deployment",
            {},
            model_context={
                "endpoint_id": selected["id"],
                "model_id": "selected-model",
                "apply_model_persona": False,
            },
            resolved_model_endpoint=selected,
        )
        binder.assert_not_called()

    def test_personal_and_group_workflow_bindings_require_text_models(self):
        for filename in ("functions_personal_workflows.py", "functions_group_workflows.py"):
            helpers = load_boundaries(filename, {"_summarize_model_binding"})
            for record in incompatible_models():
                with self.subTest(filename=filename, record=record):
                    selected = endpoint([record])
                    with self.assertRaises(ValueError):
                        helpers["_summarize_model_binding"]([selected], selected["id"], record["id"])
            selected = endpoint([model("private-chat-alias")])
            self.assertTrue(helpers["_summarize_model_binding"]([selected], selected["id"], "selected-model")["valid"])

    def test_agent_workflow_auxiliary_model_resolves_without_persona(self):
        builder = Mock(return_value=(sentinel.client, "deployment", "aoai"))
        helpers = load_boundaries(
            "functions_workflow_runner.py",
            {"_resolve_model_workflow_client"},
            {
                "_get_workflow_group_id": lambda workflow: "",
                "_build_multi_endpoint_client": builder,
            },
        )
        workflow = {
            "user_id": "reader",
            "runner_type": "agent",
            "model_endpoint_id": "endpoint-one",
            "model_id": "model-one",
        }
        helpers["_resolve_model_workflow_client"](workflow, {})
        assert builder.call_args.kwargs["apply_model_persona"] is False

        group_workflow = {
            "user_id": "reader",
            "group_id": "group-one",
            "runner_type": "model",
            "model_endpoint_id": "global-endpoint",
            "model_id": "model-one",
            "model_binding_summary": {"scope": "global"},
        }
        helpers["_resolve_model_workflow_client"](group_workflow, {})
        assert builder.call_args.kwargs["requested_scope_type"] == "global"
        assert builder.call_args.kwargs["requested_scope_id"] == "global"

        historical_default_workflow = {
            "user_id": "reader",
            "group_id": "group-one",
            "runner_type": "model",
            "model_binding_summary": {
                "mode": "default_selection",
                "endpoint_id": "global-endpoint",
                "model_id": "model-one",
            },
        }
        builder.reset_mock()
        helpers["_resolve_model_workflow_client"](
            historical_default_workflow,
            {"default_model_selection": {
                "endpoint_id": "current-default-endpoint",
                "model_id": "current-default-model",
            }},
        )
        assert builder.call_args.args[1:3] == (
            "current-default-endpoint", "current-default-model",
        )
        assert builder.call_args.kwargs["requested_scope_type"] == "global"
        assert builder.call_args.kwargs["requested_scope_id"] == "global"

    def test_task_model_override_replaces_parent_scope_and_agent_clears_it(self):
        normalized_model = {
            "type": "model",
            "model_endpoint_id": "shared-endpoint",
            "model_id": "shared-model",
            "model_scope_type": "group",
            "model_scope_id": "group-one",
            "model_provider": "aoai",
            "model_binding_summary": {
                "scope": "group",
                "scope_type": "group",
                "scope_id": "group-one",
            },
        }

        def normalize_runner(_user_id, _group_id, requested_runner, **_kwargs):
            if requested_runner.get("type") == "agent":
                return {"type": "agent", "selected_agent": {"id": "agent-one"}}
            return normalized_model

        helpers = load_boundaries(
            "functions_workflow_runner.py",
            {"_resolve_workflow_task_runner"},
            {
                "_get_workflow_group_id": lambda workflow: workflow.get("group_id") or "",
                "_get_workflow_task_requested_runner_mode": lambda task: (
                    (task.get("runner") or {}).get("type") or "inherit"
                ),
                "normalize_group_workflow_task_runner": normalize_runner,
                "normalize_personal_workflow_task_runner": Mock(),
                "_build_workflow_task_runner_audit": lambda *_args: {},
                "current_workflow_execution": lambda: None,
            },
        )
        parent = {
            "user_id": "reader",
            "group_id": "group-one",
            "runner_type": "model",
            "model_scope_type": "global",
            "model_scope_id": "global",
        }
        resolved, _ = helpers["_resolve_workflow_task_runner"](
            parent,
            {"runner": {"type": "model"}},
            {},
            actor_user_id="reader",
        )
        assert resolved["model_scope_type"] == "group"
        assert resolved["model_scope_id"] == "group-one"
        agent_resolved, _ = helpers["_resolve_workflow_task_runner"](
            parent,
            {"runner": {"type": "agent"}},
            {},
            actor_user_id="reader",
        )
        assert agent_resolved["model_scope_type"] == ""
        assert agent_resolved["model_scope_id"] == ""

    def test_v2_auto_routing_removes_complete_model_identity(self):
        composer_source = (
            APP_ROOT.parent / "v2_ui" / "src" / "components" / "chat" / "Composer.tsx"
        ).read_text(encoding="utf-8")
        assert "'model_scope_type', 'model_scope_id'" in composer_source

    def test_unscoped_analysis_checkpoints_keep_legacy_fingerprint_shape(self):
        helpers = load_boundaries(
            "functions_workflow_runner.py",
            {"_configure_analysis_checkpoints"},
            {
                "json": json,
                "analysis_source_snapshot": lambda manifest: manifest,
            },
        )
        checkpoints = SimpleNamespace(operation_request=None, operation_sources=None)
        workflow = {
            "task_prompt": "Analyze",
            "runner_type": "model",
            "model_endpoint_id": "endpoint-one",
            "model_id": "model-one",
            "model_provider": "aoai",
            "legacy_model_deployment": "",
            "selected_agent": {},
        }
        helpers["_configure_analysis_checkpoints"](
            {"_analysis_checkpoints": checkpoints, **workflow},
            {"type": "analyze"},
            [],
        )
        assert "model_scope_type" not in checkpoints.operation_request["runner"]
        assert "model_scope_id" not in checkpoints.operation_request["runner"]

    def test_workflow_defaults_validate_real_model_references(self):
        helpers = load_boundaries("functions_personal_workflows.py", {"_build_default_model_summary", "first_if_comma"})
        for record in [*incompatible_models(), model("private-chat-alias")]:
            with self.subTest(record=record):
                selected = endpoint([record])
                summary = helpers["_build_default_model_summary"]({
                    "model_endpoints": [selected],
                    "default_model_selection": {
                        "endpoint_id": selected["id"], "model_id": record["id"], "provider": "forged-provider",
                    },
                    "enable_gpt_apim": True,
                })
                self.assertEqual(summary["valid"], connections.supports_model_capability(record))
                self.assertEqual(summary["mode"], "default_selection")
                if summary["valid"]:
                    self.assertEqual(summary["provider"], "aoai")
                    self.assertEqual(summary["scope_type"], "global")
                    self.assertEqual(summary["scope_id"], "global")
        self.assertFalse(helpers["_build_default_model_summary"]({
            "default_model_selection": {"endpoint_id": "missing"}, "enable_gpt_apim": True,
        })["valid"])

    def test_workflow_runtime_rechecks_disabled_and_incompatible_saved_models(self):
        builder = Mock(return_value=(sentinel.client, "azure_openai"))
        wrapper = Mock(wraps=wrap_workflow_model_client)
        helpers = load_boundaries("functions_workflow_runner.py", {"_build_multi_endpoint_client"}, {
            "build_model_endpoint_sync_chat_client": builder,
            "wrap_workflow_model_client": wrapper,
        })
        cases = [endpoint([record]) for record in incompatible_models()] + [endpoint(enabled=False)]
        for selected in cases:
            with self.subTest(selected=selected):
                with self.assertRaises(ValueError):
                    helpers["_build_multi_endpoint_client"](
                        "reader", selected["id"], "selected-model", {"model_endpoints": [selected]},
                    )
        helpers["keyvault_model_endpoint_get_helper"].assert_not_called()
        builder.assert_not_called()
        wrapper.assert_not_called()
        selected = endpoint([model("private-chat-alias")])
        self.assertEqual(helpers["_build_multi_endpoint_client"](
            "reader", selected["id"], "selected-model", {"model_endpoints": [selected]},
        ), (sentinel.client, "custom-deployment", "aoai"))
        wrapper.assert_called_once()
        self.assertEqual(wrapper.call_args.args, (sentinel.client, selected["models"][0], "aoai"))
        self.assertEqual(wrapper.call_args.kwargs["endpoint_metadata"], {**selected, "scope": "global"})
        self.assertEqual(wrapper.call_args.kwargs["api_type"], get_model_endpoint_api_type(selected))

    def test_metadata_rejects_incompatible_models_before_loading_credentials(self):
        builder = Mock(return_value=sentinel.client)
        helpers = load_boundaries("functions_documents.py", {
            "_normalize_model_endpoint_selection",
            "_build_model_endpoint_client_for_model",
            # 2d35effa0 made the resolver public (the private name is an alias).
            "resolve_metadata_extraction_client",
        }, {
            "_build_model_endpoint_client": builder,
            "find_enabled_model_endpoint_for_model_name": find_enabled_model_endpoint_for_model_name,
            "MODEL_ENDPOINT_PROVIDER_ALLOWLIST": {"aoai", "new_foundry"},
        })
        for record in incompatible_models():
            with self.subTest(record=record):
                selected = endpoint([record])
                with self.assertRaises(ValueError):
                    helpers["resolve_metadata_extraction_client"]({
                        "enable_multi_model_endpoints": True, "model_endpoints": [selected],
                        "metadata_extraction_model_selection": {
                            "endpoint_id": selected["id"], "model_id": record["id"],
                        },
                    })
        helpers["keyvault_model_endpoint_get_helper"].assert_not_called()
        builder.assert_not_called()
        selected = endpoint([model("private-chat-alias")])
        client, deployment = helpers["resolve_metadata_extraction_client"]({
            "enable_multi_model_endpoints": True, "model_endpoints": [selected],
            "metadata_extraction_model_selection": {"endpoint_id": selected["id"], "model_id": "selected-model"},
        })
        self.assertIs(client, sentinel.client)
        self.assertEqual(deployment, "custom-deployment")

        # Duplicate deployment names across connections resolve to the selected endpoint_id/model_id.
        first = endpoint(
            [model("gpt-5.6-terra", id="terra-1", deploymentName="gpt-5.6-terra")],
            id="endpoint-one",
        )
        second = endpoint(
            [model("gpt-5.6-terra", id="terra-2", deploymentName="gpt-5.6-terra")],
            id="endpoint-two",
            provider="new_foundry",
        )
        client, deployment = helpers["resolve_metadata_extraction_client"]({
            "enable_multi_model_endpoints": True,
            "model_endpoints": [first, second],
            "metadata_extraction_model": "gpt-5.6-terra",
            "metadata_extraction_model_selection": {
                "endpoint_id": "endpoint-two",
                "model_id": "terra-2",
                "provider": "new_foundry",
            },
        })
        self.assertIs(client, sentinel.client)
        self.assertEqual("gpt-5.6-terra", deployment)
        self.assertEqual("new_foundry", builder.call_args.args[1])

    def test_vision_analysis_requires_both_image_input_and_text_output(self):
        client = Mock()
        client.chat.completions.create.return_value = SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content='{"description":"A drawing."}'))],
        )
        endpoint_builder = Mock(return_value=client)
        helpers = load_boundaries("functions_documents.py", {
            "_normalize_model_endpoint_selection",
            "_build_model_endpoint_client_for_model",
            "resolve_vision_model_endpoint",
            "analyze_image_with_vision_model",
        }, {
            "open": lambda *args, **kwargs: io.BytesIO(b"test-image"),
            "base64": base64, "mimetypes": mimetypes, "json": json,
            "traceback": SimpleNamespace(print_exc=Mock()), "print": Mock(),
            "log_event": Mock(), "logging": logging,
            "is_vision_capable_model": is_vision_capable_model,
            "find_enabled_model_endpoint_for_model_name": find_enabled_model_endpoint_for_model_name,
            "_build_model_endpoint_client": endpoint_builder,
            "MODEL_ENDPOINT_PROVIDER_ALLOWLIST": {"aoai", "new_foundry"},
            "clean_json_codeFence": lambda value: value,
            "AzureOpenAI": Mock(return_value=client),
        })
        for record in [
            model("gpt-image-1", supportsVision=True),
            model("private-text", supportsVision=False),
            model(supportsVision=True, enabled_capabilities=["image_generation"]),
        ]:
            with self.subTest(record=record):
                self.assertIsNone(helpers["analyze_image_with_vision_model"](
                    "image.png", "reader", "document", {
                        "multimodal_vision_model": "custom-deployment", "gpt_model": {"selected": [record]},
                    },
                ))
        helpers["AzureOpenAI"].assert_not_called()
        record = model("private-vision-chat", supportsVision=True)
        result = helpers["analyze_image_with_vision_model"]("image.png", "reader", "document", {
            "multimodal_vision_model": "custom-deployment", "gpt_model": {"selected": [record]},
        })
        self.assertEqual(result["description"], "A drawing.")
        client.chat.completions.create.assert_called_once()

        # Structured vision selection picks the chosen connection even with duplicate deployment names,
        # and fails closed instead of falling back when the selected connection is disabled.
        first = endpoint(
            [model("gpt-5.6-terra", id="terra-1", deploymentName="gpt-5.6-terra")],
            id="endpoint-one",
        )
        second = endpoint(
            [model("gpt-5.6-terra", id="terra-2", deploymentName="gpt-5.6-terra")],
            id="endpoint-two",
            provider="new_foundry",
        )
        resolved_ep, resolved_model = helpers["resolve_vision_model_endpoint"](
            {
                "enable_multi_model_endpoints": True,
                "model_endpoints": [first, second],
                "multimodal_vision_model": "gpt-5.6-terra",
                "multimodal_vision_model_selection": {
                    "endpoint_id": "endpoint-two",
                    "model_id": "terra-2",
                    "provider": "new_foundry",
                },
            },
            "gpt-5.6-terra",
        )
        self.assertEqual("endpoint-two", resolved_ep["id"])
        self.assertEqual("terra-2", resolved_model["id"])

        disabled_second = deepcopy(second)
        disabled_second["enabled"] = False
        with self.assertRaises(ValueError):
            helpers["resolve_vision_model_endpoint"](
                {
                    "enable_multi_model_endpoints": True,
                    "model_endpoints": [first, disabled_second],
                    "multimodal_vision_model": "gpt-5.6-terra",
                    "multimodal_vision_model_selection": {
                        "endpoint_id": "endpoint-two",
                        "model_id": "terra-2",
                    },
                },
                "gpt-5.6-terra",
            )

    def test_summary_resolution_rejects_image_aliases_without_legacy_fallback(self):
        builder = Mock(return_value=sentinel.client)
        helpers = load_boundaries("route_backend_conversation_export.py", {
            "_normalize_summary_model_value", "_summary_model_matches", "_find_summary_endpoint_model",
            "_resolve_summary_multi_endpoint_client",
        }, {"_build_summary_model_endpoint_client": builder})
        for record in incompatible_models():
            selected = endpoint([record])
            helpers["_get_summary_model_endpoint_candidates"] = lambda *args, **kwargs: [selected]
            for explicit in (True, False):
                with self.subTest(record=record, explicit=explicit):
                    with self.assertRaises(ValueError):
                        helpers["_resolve_summary_multi_endpoint_client"](
                            {"enable_multi_model_endpoints": True}, requested_model="custom-deployment",
                            requested_endpoint_id=selected["id"] if explicit else "",
                            requested_model_id=record["id"] if explicit else "",
                        )
        helpers["keyvault_model_endpoint_get_helper"].assert_not_called()
        builder.assert_not_called()
        selected = endpoint([model("private-chat-alias")])
        selected["models"].insert(0, model(
            "custom-deployment", id="image-alias", deploymentName="images", enabled_capabilities=["image_generation"],
        ))
        helpers["_get_summary_model_endpoint_candidates"] = lambda *args, **kwargs: [selected]
        result = helpers["_resolve_summary_multi_endpoint_client"](
            {"enable_multi_model_endpoints": True}, requested_endpoint_id=selected["id"],
            requested_model_id="selected-model", requested_provider="forged-provider",
        )
        self.assertEqual(result, (sentinel.client, "custom-deployment"))
        self.assertEqual(builder.call_args.args[1], "aoai")
        self.assertEqual(
            helpers["_resolve_summary_multi_endpoint_client"](
                {"enable_multi_model_endpoints": True}, requested_model="custom-deployment",
            ),
            (sentinel.client, "custom-deployment"),
        )
        for selection in (
            {"endpoint_id": selected["id"], "model_id": "missing"},
            {"endpoint_id": "missing", "model_id": "selected-model"},
        ):
            with self.assertRaises(ValueError):
                helpers["_resolve_summary_multi_endpoint_client"]({
                    "enable_multi_model_endpoints": True, "default_model_selection": selection,
                })

    def test_knowledge_fill_independently_validates_resolved_default_models(self):
        selection = {"endpoint_id": "selected-endpoint", "model_id": "selected-model", "provider": "aoai"}
        builder = Mock(return_value=(sentinel.client, "azure_openai"))
        resolver = Mock()
        helpers = load_boundaries("functions_prompt_variables.py", {"PromptKnowledgeFillError", "resolve_fill_client"}, {
            "resolve_default_model_selection": lambda *args: (selection, None),
            "resolve_model_endpoint_from_context": resolver,
            "build_model_endpoint_sync_chat_client": builder,
        })
        for record in incompatible_models():
            with self.subTest(record=record):
                resolver.return_value = endpoint([record])
                with self.assertRaises(helpers["PromptKnowledgeFillError"]) as error:
                    helpers["resolve_fill_client"]({"enable_multi_model_endpoints": True}, "reader")
                self.assertEqual(error.exception.status_code, 503)
        builder.assert_not_called()
        resolver.return_value = endpoint([model("private-chat-alias")])
        self.assertEqual(
            helpers["resolve_fill_client"]({"enable_multi_model_endpoints": True}, "reader"),
            (sentinel.client, "custom-deployment", "private-chat-alias"),
        )
        resolver.side_effect = connections.AIConnectionError("The selected model is unavailable.")
        with self.assertRaises(helpers["PromptKnowledgeFillError"]) as error:
            helpers["resolve_fill_client"]({"enable_multi_model_endpoints": True}, "reader")
        self.assertEqual(error.exception.status_code, 503)


if __name__ == "__main__":
    unittest.main()
