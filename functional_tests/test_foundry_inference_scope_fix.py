# test_foundry_inference_scope_fix.py
#!/usr/bin/env python3
"""
Functional test for Foundry scope selection by cloud.
Version: 0.261.520
Implemented in: 0.236.028

This test ensures Foundry model inference uses cloud-specific scopes and supports custom scope overrides.
Since #902 the models route's resolve_foundry_scope delegates to the shared resolver in
functions_settings.py; the scope rules are checked where they now live.
"""

import ast
import os

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
APP_ROOT = os.path.join(REPO_ROOT, 'application', 'single_app')


def read_file_text(file_path):
    with open(file_path, 'r', encoding='utf-8') as file:
        return file.read()


def function_source(file_name, function_name):
    """Return one top-level or nested function's source from an application file."""
    path = os.path.join(APP_ROOT, file_name)
    content = read_file_text(path)
    for node in ast.walk(ast.parse(content, filename=path)):
        if isinstance(node, ast.FunctionDef) and node.name == function_name:
            return ast.get_source_segment(content, node)
    raise AssertionError(f"Missing {function_name} in {file_name}.")


def assert_shared_resolver_is_cloud_aware():
    """The shared resolver every Foundry caller delegates to picks the scope by cloud."""
    resolver = function_source('functions_settings.py', 'resolve_model_endpoint_foundry_scope')
    assert "https://ai.azure.com/.default" in resolver, "Expected public Foundry scope constant."
    assert "https://ai.azure.us/.default" in resolver, "Expected government Foundry scope constant."
    assert "foundry_scope" in resolver, "Expected custom Foundry scope override field."


def test_foundry_inference_scope_fix():
    delegate = function_source('route_backend_models.py', 'resolve_foundry_scope')
    assert "resolve_model_endpoint_foundry_scope(auth_settings)" in delegate, (
        "The models route's Foundry scope resolver must use the shared, cloud-aware resolver."
    )
    assert_shared_resolver_is_cloud_aware()

    print("Foundry scope selection verified.")


if __name__ == "__main__":
    test_foundry_inference_scope_fix()
