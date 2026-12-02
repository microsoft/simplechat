#!/usr/bin/env python3
# test_storage_container_creation_lightweight.py
"""
Functional test for storage account container creation fix - lightweight version.
Version: 0.261.536
Implemented in: 0.229.016

This test validates that the storage container creation logic is properly implemented
without requiring full module import.

a9b262e0c (#1155) moved container creation out of startup: config.py only
builds the Enhanced Citations client, uploads create their target container
on demand, and Admin Settings can create every missing container.
"""

import sys
import os
from test_support.versioning import app_version_is_at_least  # noqa: E402

def _read_app_file(name):
    path = os.path.join(os.path.dirname(__file__), '..', 'application', 'single_app', name)
    with open(path, 'r', encoding='utf-8') as f:
        return f.read()


def _function_source(content, signature):
    """Return a top-level function's source, from its signature to the next top-level line."""
    start = content.index(signature)
    lines = content[start:].split('\n')
    body = [lines[0]]
    for line in lines[1:]:
        if line and not line[0].isspace():
            break
        body.append(line)
    return '\n'.join(body)


def test_config_file_structure():
    """Startup builds the storage client but leaves containers to uploads and admins."""
    print("🔍 Testing Config File Structure...")

    try:
        config_content = _read_app_file('config.py')

        for container_name in ("user-documents", "group-documents", "public-documents"):
            if f'"{container_name}"' not in config_content:
                print(f"❌ Missing container definition: {container_name}")
                return False

        startup = _function_source(
            config_content,
            'def _initialize_enhanced_citations_storage_client(settings, enable_enhanced_citations):',
        )
        startup_checks = [
            ("Disabled storage drops the client", 'CLIENTS.pop("storage_account_office_docs_client", None)' in startup),
            ("Client is built from settings", 'build_enhanced_citations_blob_service_client(settings)' in startup),
            ("Status recorded for admin diagnostics", '_set_enhanced_citations_storage_status(' in startup),
            ("No container calls at startup", 'create_container' not in startup and '.exists(' not in startup),
        ]
        for check_name, passed in startup_checks:
            if not passed:
                print(f"❌ {check_name}")
                return False

        builder = _function_source(config_content, 'def build_enhanced_citations_blob_service_client(settings):')
        for auth_check in ('managed_identity', 'BlobServiceClient.from_connection_string(connection_string)'):
            if auth_check not in builder:
                print(f"❌ Missing authentication type handling: {auth_check}")
                return False

        print("✅ Startup configures storage without creating containers")
        return True

    except Exception as e:
        print(f"❌ Test failed: {e}")
        return False


def test_version_update():
    """Test that the version was properly updated."""
    print("\n🔍 Testing Version Update...")
    
    try:
        config_path = os.path.join(os.path.dirname(__file__), '..', 'application', 'single_app', 'config.py')
        
        with open(config_path, 'r', encoding='utf-8') as f:
            config_content = f.read()
        
        if app_version_is_at_least("0.229.016"):
            print("✅ Version updated to 0.229.016")
            return True
        else:
            print("❌ Version not updated correctly")
            return False
            
    except Exception as e:
        print(f"❌ Test failed: {e}")
        return False

def test_container_creation_workflow():
    """Containers are created on upload and by the admin repair action."""
    print("\n🔍 Testing Container Creation Workflow...")

    try:
        documents_content = _read_app_file('functions_documents.py')
        settings_content = _read_app_file('route_backend_settings.py')

        upload_ready = _function_source(documents_content, 'def _ensure_blob_container_ready(blob_service_client, container_name):')
        repair = _function_source(settings_content, 'def _repair_enhanced_citations_storage_containers():')

        workflow_checks = [
            ("Upload creates its missing container",
             'create_missing_blob_container(blob_service_client, container_name, log=log_event)' in upload_ready),
            ("Upload writes through the ready container",
             'container_client = _ensure_blob_container_ready(blob_service_client, storage_account_container_name)' in documents_content),
            ("Admin repair iterates every Enhanced Citations container",
             'for name in get_enhanced_citations_storage_container_names():' in repair),
            ("Admin repair creates what is missing",
             'create_missing_blob_container(client, name, log=log_event)' in repair),
            ("Admin repair reports failures per container",
             'except BlobContainerUnavailableError as exc:' in repair),
            ("Admin repair route is registered",
             "@bp.route('/api/admin/settings/storage/repair-containers', methods=['POST'])" in settings_content),
        ]

        for check_name, condition in workflow_checks:
            if condition:
                print(f"✅ {check_name}: Verified")
            else:
                print(f"❌ {check_name}: Missing")
                return False

        print("✅ Container creation workflow test passed!")
        return True

    except Exception as e:
        print(f"❌ Test failed: {e}")
        import traceback
        traceback.print_exc()
        return False

if __name__ == "__main__":
    tests = [
        test_version_update,
        test_config_file_structure,
        test_container_creation_workflow
    ]
    
    results = []
    
    for test in tests:
        print(f"\n🧪 Running {test.__name__}...")
        results.append(test())
    
    success = all(results)
    print(f"\n📊 Results: {sum(results)}/{len(results)} tests passed")
    
    if success:
        print("🎉 All storage container creation tests passed!")
        print("\n📋 Summary:")
        print("   ✅ Storage container names are properly defined")
        print("   ✅ Startup configures storage without container calls")
        print("   ✅ Both key and managed identity authentication are handled")
        print("   ✅ Uploads and the admin repair create missing containers")
        print("   ✅ Error handling is implemented")
        print("   ✅ Version updated to 0.229.016")
    else:
        print("❌ Some tests failed - check the output above for details")
    
    sys.exit(0 if success else 1)
