# test_workflow_react_v2_integration.py
"""
Functional tests for the workflow and React V2 connection integration.
Version: 0.261.511
Implemented in: 0.261.112

The real agent configuration resolver must retain workflow budget metadata and
Custom provider routing together, in both global and per-user execution modes.
Only credential retrieval and unrelated service boundaries are replaced.
"""

import ast
import copy
import logging
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


APP_ROOT = Path(__file__).resolve().parents[1] / "application" / "single_app"
sys.path.insert(0, str(APP_ROOT))

# Pure application helpers follow the standalone test's module-path setup.
from functions_model_capabilities import project_model_budget_metadata, resolve_model_token_budget
from functions_model_endpoint_types import get_model_endpoint_api_type, resolve_model_endpoint_request_model
from functions_model_endpoint_urls import resolve_model_endpoint_route, routing_schema_version
from model_endpoint_clients import resolve_model_inference_endpoint


@pytest.mark.parametrize("per_user_enabled", [False, True])
def test_agent_preserves_custom_routing_and_workflow_budget_metadata(per_user_enabled):
    model = {
        "id": "model", "modelName": "gpt-4.1", "deploymentName": "azure-deployment",
        "contextWindow": 8192, "outputTokenLimit": 1024, "enabled": True,
        "outputTokenAccounting": "total_generation",
    }
    endpoint = {
        "id": "connection", "provider": "custom", "api_type": "openai", "enabled": True,
        "connection": {"endpoint": "https://gateway.example.test/v1"},
        "auth": {"type": "api_key", "api_key": "fixture-key"}, "models": [model],
    }
    agent = {
        "id": "agent", "name": "Agent", "is_global": True,
        "model_endpoint_id": endpoint["id"], "model_id": model["id"],
    }
    path = APP_ROOT / "semantic_kernel_loader.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names = {"resolve_agent_config", "first_if_comma"}
    nodes = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
    assert len(nodes) == len(names)
    namespace = {
        "logging": logging, "debug_print": lambda *args, **kwargs: None,
        "log_event": lambda *args, **kwargs: None,
        "require_model_capability": lambda *args, **kwargs: None,
        "keyvault_model_endpoint_get_helper": lambda value, *args, **kwargs: copy.deepcopy(value),
        "SecretReturnType": SimpleNamespace(VALUE="value"),
        "get_model_endpoint_api_type": get_model_endpoint_api_type,
        "resolve_model_endpoint_request_model": resolve_model_endpoint_request_model,
        "project_model_budget_metadata": project_model_budget_metadata,
        "routing_schema_version": routing_schema_version,
        "resolve_model_endpoint_route": resolve_model_endpoint_route,
        "resolve_model_inference_endpoint": resolve_model_inference_endpoint,
    }
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), namespace)
    config = namespace["resolve_agent_config"](
        agent, {"per_user_semantic_kernel": per_user_enabled, "model_endpoints": [endpoint]},
    )
    assert config["deployment"] == model["modelName"]
    assert config["api_type"] == "openai"
    assert config["model_endpoint_config"] == endpoint
    assert config["model_metadata"] == model
    assert config["model_budget_model"] == project_model_budget_metadata(model)
    limits = resolve_model_token_budget(config["model_metadata"], provider=config["model_provider"])
    assert limits.context_window == 8192
    assert limits.output_limit == 1024
    assert limits.output_accounting == "total_generation"
    assert limits.remaining_input() == 7168
