# test_foundry_model_list_fallback.py
#!/usr/bin/env python3
"""
Functional test for Foundry project deployments discovery.
Version: 0.261.543
Implemented in: 0.236.026

This test ensures Foundry model discovery uses the project deployments list endpoint.
"""

import os


def read_file_text(file_path):
    with open(file_path, 'r', encoding='utf-8') as file:
        return file.read()


def test_foundry_model_list_fallback():
    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
    backend_path = os.path.join(repo_root, 'application', 'single_app', 'route_backend_models.py')
    content = read_file_text(backend_path)

    assert "fetch_foundry_project_deployments" in content, "Expected project deployments discovery helper."
    assert "/deployments" in content, "Expected Foundry project deployments list endpoint."
    # Discovery takes its token scope from the shared Foundry scope resolver (functions_settings.py).
    assert "scope = resolve_foundry_scope(auth_settings)" in content, "Expected Foundry scope for discovery token."
    assert "return resolve_model_endpoint_foundry_scope(auth_settings)" in content
    settings_content = read_file_text(os.path.join(repo_root, 'application', 'single_app', 'functions_settings.py'))
    assert "https://ai.azure.com/.default" in settings_content, "Expected Foundry project scope for discovery token."

    print("✅ Foundry project deployments discovery verified.")


if __name__ == "__main__":
    test_foundry_model_list_fallback()
