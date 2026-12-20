# v2_documents_ready.py
"""
Opt-in bootstrap for V2 document tests whose subject is not document readiness.
Version: 1.0.309
Implemented in: 1.0.309

Since 1.0.53 the V2 SPA offers Upload, the Documents composer control and workspace document
search only when the bootstrap reports ``features.documents_available`` (a workspace is on and
Azure AI Search, an embedding model and Document Intelligence are configured). The closed
WorkspaceAuthoringFixture bootstrap does not report it, so tests that exercise uploads, upload
explanations or document search request ``documents_ready_bootstrap`` to declare a ready
deployment, as functional_tests/test_support/documents_ready.py does for the route tests.
"""

import pytest

from ui_tests.fixtures.workspace_authoring import WorkspaceAuthoringFixture


@pytest.fixture
def documents_ready_bootstrap(monkeypatch):
    """Report a deployment whose documents prerequisites are all configured."""
    original = WorkspaceAuthoringFixture._bootstrap

    def ready_bootstrap(self):
        payload = original(self)
        payload["features"]["documents_available"] = True
        return payload

    monkeypatch.setattr(WorkspaceAuthoringFixture, "_bootstrap", ready_bootstrap)
