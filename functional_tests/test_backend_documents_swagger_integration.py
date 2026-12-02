#!/usr/bin/env python3
# test_backend_documents_swagger_integration.py
"""
Functional test for backend documents swagger integration.
Version: 0.261.524
Implemented in: 0.229.068

This test ensures that all document endpoints in route_backend_documents.py 
have proper swagger integration with @swagger_route decorators and authentication security.
"""

import sys
import os
sys.path.append(os.path.dirname(os.path.abspath(__file__)))
sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'application', 'single_app'))

def test_documents_swagger_imports():
    """Test that swagger imports are properly added to documents route file."""
    print("🔍 Testing documents swagger imports...")
    
    try:
        # Read the route file
        route_file_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), 
            '..', 'application', 'single_app', 
            'route_backend_documents.py'
        )
        
        with open(route_file_path, 'r', encoding='utf-8') as f:
            content = f.read()
        
        # Verify swagger imports are present
        if 'from swagger_wrapper import swagger_route, get_auth_security' not in content:
            print("❌ Missing swagger wrapper imports")
            return False
            
        print("✅ Swagger imports found successfully")
        return True
        
    except Exception as e:
        print(f"❌ Test failed: {e}")
        import traceback
        traceback.print_exc()
        return False

def test_documents_swagger_decorators():
    """Test that all document endpoints have proper swagger decorators."""
    print("🔍 Testing document swagger decorators...")
    # Routes are registered on a blueprint (`@bp.route`, 094424bc0) and some span several
    # lines, so the decorators are read from the parsed file, not counted as text.
    from test_support.route_decorators import endpoints, route_functions, swagger_placement_issues

    routes = route_functions("route_backend_documents.py")
    expected_endpoints = [('/api/get_file_content', 'POST'), ('/api/documents/upload', 'POST'), ('/api/documents', 'GET'), ('/api/documents/<document_id>', 'GET'), ('/api/documents/<document_id>', 'PATCH'), ('/api/documents/<document_id>', 'DELETE'), ('/api/documents/<document_id>/extract_metadata', 'POST'), ('/api/get_citation', 'POST'), ('/api/documents/upgrade_legacy', 'POST'), ('/api/documents/<document_id>/share', 'POST'), ('/api/documents/<document_id>/unshare', 'DELETE'), ('/api/documents/<document_id>/shared-users', 'GET'), ('/api/documents/<document_id>/remove-self', 'DELETE'), ('/api/documents/<document_id>/approve-share', 'POST')]
    missing = sorted(set(expected_endpoints) - endpoints(routes))
    misplaced = swagger_placement_issues(routes)
    assert not missing, f"Expected endpoints are not served: {missing}"
    assert not misplaced, f"Routes without @swagger_route(security=get_auth_security()) right after the route: {misplaced}"
    print(f"✅ All {len(routes)} document routes are decorated")
    return True

def test_documents_decorator_order():
    """Test that decorators are in correct order: route -> @swagger_route -> @login_required."""
    print("🔍 Testing document decorator order...")
    # Routes are registered on a blueprint (`@bp.route`, 094424bc0) and some span several
    # lines, so the decorators are read from the parsed file, not counted as text.
    from test_support.route_decorators import route_functions

    routes = route_functions("route_backend_documents.py")
    assert routes, "No route functions found"
    out_of_order = []
    for route in routes:
        names = route["decorator_names"]
        swagger_index = names.index("swagger_route") if "swagger_route" in names else -1
        if swagger_index < 0 or names[swagger_index + 1:swagger_index + 2] != ["login_required"]:
            out_of_order.append(route["name"])
    assert not out_of_order, f"Expected route -> swagger_route -> login_required on: {out_of_order}"
    print(f"✅ All {len(routes)} document routes have the correct decorator order")
    return True

def test_documents_endpoint_coverage():
    """Test comprehensive coverage of all document endpoints."""
    print("🔍 Testing documents endpoint coverage...")
    
    try:
        # Read the route file
        route_file_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), 
            '..', 'application', 'single_app', 
            'route_backend_documents.py'
        )
        
        with open(route_file_path, 'r', encoding='utf-8') as f:
            content = f.read()
        
        # Expected document management functions
        expected_functions = [
            'get_file_content',
            'api_user_upload_document',
            'api_get_user_documents',
            'api_get_user_document',
            'api_patch_user_document',
            'api_delete_user_document',
            'api_extract_user_metadata',
            'get_citation',
            'api_upgrade_legacy_user_documents',
            'api_share_document',
            'api_unshare_document',
            'api_get_shared_users',
            'api_remove_self_from_document',
            'api_approve_shared_document'
        ]
        
        found_functions = []
        
        for func_name in expected_functions:
            if f'def {func_name}(' in content:
                found_functions.append(func_name)
                print(f"✅ Found function: {func_name}")
            else:
                print(f"❌ Missing function: {func_name}")
                return False
        
        if len(found_functions) != len(expected_functions):
            print(f"❌ Expected {len(expected_functions)} functions, found {len(found_functions)}")
            return False
            
        print(f"✅ All {len(found_functions)} document functions found")
        return True
        
    except Exception as e:
        print(f"❌ Test failed: {e}")
        import traceback
        traceback.print_exc()
        return False

def test_documents_auth_security_integration():
    """Test that get_auth_security() is properly integrated in swagger decorators."""
    print("🔍 Testing document auth security integration...")
    # Routes are registered on a blueprint (`@bp.route`, 094424bc0) and some span several
    # lines, so the decorators are read from the parsed file, not counted as text.
    from test_support.route_decorators import route_functions, swagger_placement_issues

    routes = route_functions("route_backend_documents.py")
    assert routes, "No route functions found"
    misplaced = swagger_placement_issues(routes)
    assert not misplaced, f"Routes without @swagger_route(security=get_auth_security()): {misplaced}"
    print(f"✅ All {len(routes)} document routes have auth security integration")
    return True

def test_documents_enabled_required_preservation():
    """Test that @enabled_required("enable_user_workspace") stays on every workspace route.

    get_citation is the one exception, as it was when this test was written.
    """
    print("🔍 Testing documents enabled_required preservation...")
    from test_support.route_decorators import route_functions

    routes = route_functions("route_backend_documents.py")
    gate = 'enabled_required("enable_user_workspace")'
    ungated = sorted(route["name"] for route in routes if gate not in route["decorators"])
    assert ungated == ["get_citation"], f"Routes without {gate}: {ungated}"
    print(f"✅ {len(routes) - 1} workspace routes keep {gate}")
    return True

if __name__ == "__main__":
    print("🧪 Running Backend Documents Swagger Integration Tests...")
    print("=" * 60)
    
    tests = [
        test_documents_swagger_imports,
        test_documents_swagger_decorators,
        test_documents_decorator_order,
        test_documents_endpoint_coverage,
        test_documents_auth_security_integration,
        test_documents_enabled_required_preservation
    ]
    
    results = []
    
    for test in tests:
        print(f"\n🧪 Running {test.__name__}...")
        results.append(test())
    
    success = all(results)
    passed = sum(results)
    total = len(results)
    
    print("\n" + "=" * 60)
    print(f"📊 Test Results: {passed}/{total} tests passed")
    
    if success:
        print("✅ All documents swagger integration tests PASSED!")
        print("🎉 Swagger integration successfully applied to all document endpoints")
        print("📚 All endpoints will now appear in /swagger documentation")
        print("🔐 Authentication security properly configured for all endpoints")
        print("🔒 Workspace enabling requirements preserved for document endpoints")
    else:
        print("❌ Some tests FAILED!")
        print("⚠️  Please review the swagger integration implementation")
    
    sys.exit(0 if success else 1)