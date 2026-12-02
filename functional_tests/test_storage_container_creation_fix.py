#!/usr/bin/env python3
# test_storage_container_creation_fix.py
"""
Functional test for storage account container creation fix.
Version: 0.261.535
Implemented in: 0.229.016

This test ensures that the storage account containers for personal (user-documents),
groups (group-documents), and public workspaces (public-documents) exist when
documents are written to them.

a9b262e0c (#1155, "Fix enhanced citations storage startup") moved container
creation out of app startup: startup now only builds the Enhanced Citations
client and records its status, uploads create their target container on
demand (``functions_documents._ensure_blob_container_ready``), and admins can
create every missing container from Admin Settings. These tests exercise that
behavior with in-memory storage clients.
"""

import sys
import os
sys.path.append(os.path.dirname(os.path.abspath(__file__)))
sys.path.append(os.path.join(os.path.dirname(__file__), '..', 'application', 'single_app'))


class _RecordingContainer:
    def __init__(self, service, name):
        self.service = service
        self.name = name

    def create_container(self, **kwargs):
        self.service.calls.append(("create_container", self.name))
        if self.name in self.service.existing:
            from azure.core.exceptions import ResourceExistsError

            error = ResourceExistsError(message="The specified container already exists.")
            error.error_code = "ContainerAlreadyExists"
            raise error
        self.service.existing.add(self.name)

    def exists(self, **kwargs):
        self.service.calls.append(("exists", self.name))
        return self.name in self.service.existing


class _RecordingBlobService:
    """In-memory BlobServiceClient that records every container operation."""

    def __init__(self, existing=()):
        self.existing = set(existing)
        self.calls = []

    def get_container_client(self, name):
        return _RecordingContainer(self, name)


def test_storage_container_creation():
    """Startup configures the storage client without touching containers."""
    print("🔍 Testing Enhanced Citations storage startup...")

    try:
        import config

        names = config.get_enhanced_citations_storage_container_names()
        for expected in (
            config.storage_account_user_documents_container_name,
            config.storage_account_group_documents_container_name,
            config.storage_account_public_documents_container_name,
        ):
            assert expected in names, f"{expected} is not an Enhanced Citations container: {names}"

        service = _RecordingBlobService()
        original_builder = config.build_enhanced_citations_blob_service_client
        original_client = config.CLIENTS.get("storage_account_office_docs_client")
        config.build_enhanced_citations_blob_service_client = lambda settings: service
        try:
            config._initialize_enhanced_citations_storage_client({"office_docs_authentication_type": "key"}, True)
            assert config.CLIENTS.get("storage_account_office_docs_client") is service
            assert config.ENHANCED_CITATIONS_STORAGE_STATUS["state"] == "configured", config.ENHANCED_CITATIONS_STORAGE_STATUS
            assert service.calls == [], f"Startup must not reach storage: {service.calls}"

            config._initialize_enhanced_citations_storage_client({}, False)
            assert "storage_account_office_docs_client" not in config.CLIENTS
            assert config.ENHANCED_CITATIONS_STORAGE_STATUS["state"] == "disabled"
        finally:
            config.build_enhanced_citations_blob_service_client = original_builder
            if original_client is None:
                config.CLIENTS.pop("storage_account_office_docs_client", None)
            else:
                config.CLIENTS["storage_account_office_docs_client"] = original_client

        print("✅ Startup configures storage without container calls")
        return True

    except Exception as e:
        print(f"❌ Test failed: {e}")
        import traceback
        traceback.print_exc()
        return False


def test_container_name_constants():
    """Test that container name constants are properly defined."""
    print("\n🔍 Testing Container Name Constants...")

    try:
        # Import container name constants
        from config import (
            storage_account_user_documents_container_name,
            storage_account_group_documents_container_name,
            storage_account_public_documents_container_name
        )

        # Validate container names follow expected naming convention
        expected_names = {
            storage_account_user_documents_container_name: "user-documents",
            storage_account_group_documents_container_name: "group-documents",
            storage_account_public_documents_container_name: "public-documents"
        }

        for actual, expected in expected_names.items():
            if actual == expected:
                print(f"✅ Container name '{actual}' matches expected value")
            else:
                print(f"❌ Container name mismatch: got '{actual}', expected '{expected}'")
                return False

        print("✅ Container name constants test passed!")
        return True

    except Exception as e:
        print(f"❌ Test failed: {e}")
        import traceback
        traceback.print_exc()
        return False

def test_initialization_logic():
    """An upload creates its missing container and accepts one that exists."""
    print("\n🔍 Testing upload-time container readiness...")

    try:
        from functions_documents import _ensure_blob_container_ready

        service = _RecordingBlobService(existing={"user-documents"})

        container = _ensure_blob_container_ready(service, "group-documents")
        assert container.name == "group-documents"
        assert "group-documents" in service.existing, "A missing container should be created on upload"

        container = _ensure_blob_container_ready(service, "user-documents")
        assert container.name == "user-documents", "An existing container should be used as-is"

        created = [name for call, name in service.calls if call == "create_container"]
        assert created == ["group-documents", "user-documents"], service.calls

        print("✅ Uploads create missing containers and reuse existing ones")
        return True

    except Exception as e:
        print(f"❌ Test failed: {e}")
        import traceback
        traceback.print_exc()
        return False

if __name__ == "__main__":
    tests = [
        test_container_name_constants,
        test_initialization_logic,
        test_storage_container_creation
    ]

    results = []

    for test in tests:
        print(f"\n🧪 Running {test.__name__}...")
        results.append(test())

    success = all(results)
    print(f"\n📊 Results: {sum(results)}/{len(results)} tests passed")

    if success:
        print("🎉 All storage container creation tests passed!")
    else:
        print("❌ Some tests failed - check the output above for details")

    sys.exit(0 if success else 1)
