#!/usr/bin/env python3
# test_backend_conversations_swagger_integration.py
"""
Functional test for backend conversations swagger integration.
Version: 0.261.524
Implemented in: 0.229.067

This test ensures that all conversation endpoints in route_backend_conversations.py 
have proper swagger integration with @swagger_route decorators and authentication security.
"""

import sys
import os
sys.path.append(os.path.dirname(os.path.abspath(__file__)))
sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'application', 'single_app'))

def test_conversations_swagger_imports():
    """Test that swagger imports are properly added to conversations route file."""
    print("🔍 Testing conversations swagger imports...")
    
    try:
        # Read the route file
        route_file_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), 
            '..', 'application', 'single_app', 
            'route_backend_conversations.py'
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

def test_conversations_swagger_decorators():
    """Test that all conversation endpoints have proper swagger decorators."""
    print("🔍 Testing conversation swagger decorators...")
    # Routes are registered on a blueprint (`@bp.route`, 094424bc0) and some span several
    # lines, so the decorators are read from the parsed file, not counted as text.
    from test_support.route_decorators import endpoints, route_functions, swagger_placement_issues

    routes = route_functions("route_backend_conversations.py")
    expected_endpoints = [('/api/get_messages', 'GET'), ('/api/image/<image_id>', 'GET'), ('/api/get_conversations', 'GET'), ('/api/create_conversation', 'POST'), ('/api/conversations/<conversation_id>', 'PUT'), ('/api/conversations/<conversation_id>', 'DELETE'), ('/api/delete_multiple_conversations', 'POST'), ('/api/conversations/<conversation_id>/metadata', 'GET')]
    missing = sorted(set(expected_endpoints) - endpoints(routes))
    misplaced = swagger_placement_issues(routes)
    assert not missing, f"Expected endpoints are not served: {missing}"
    assert not misplaced, f"Routes without @swagger_route(security=get_auth_security()) right after the route: {misplaced}"
    print(f"✅ All {len(routes)} conversation routes are decorated")
    return True

def test_conversations_decorator_order():
    """Test that decorators are in correct order: route -> @swagger_route -> @login_required."""
    print("🔍 Testing conversation decorator order...")
    # Routes are registered on a blueprint (`@bp.route`, 094424bc0) and some span several
    # lines, so the decorators are read from the parsed file, not counted as text.
    from test_support.route_decorators import route_functions

    routes = route_functions("route_backend_conversations.py")
    assert routes, "No route functions found"
    out_of_order = []
    for route in routes:
        names = route["decorator_names"]
        swagger_index = names.index("swagger_route") if "swagger_route" in names else -1
        if swagger_index < 0 or names[swagger_index + 1:swagger_index + 2] != ["login_required"]:
            out_of_order.append(route["name"])
    assert not out_of_order, f"Expected route -> swagger_route -> login_required on: {out_of_order}"
    print(f"✅ All {len(routes)} conversation routes have the correct decorator order")
    return True

def test_conversations_endpoint_coverage():
    """Test comprehensive coverage of all conversation endpoints."""
    print("🔍 Testing conversations endpoint coverage...")
    
    try:
        # Read the route file
        route_file_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), 
            '..', 'application', 'single_app', 
            'route_backend_conversations.py'
        )
        
        with open(route_file_path, 'r', encoding='utf-8') as f:
            content = f.read()
        
        # Expected conversation management functions
        expected_functions = [
            'api_get_messages',
            'api_get_image', 
            'get_conversations',
            'create_conversation',
            'update_conversation_title',
            'delete_conversation',
            'delete_multiple_conversations',
            'get_conversation_metadata_api'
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
            
        print(f"✅ All {len(found_functions)} conversation functions found")
        return True
        
    except Exception as e:
        print(f"❌ Test failed: {e}")
        import traceback
        traceback.print_exc()
        return False

def test_conversations_auth_security_integration():
    """Test that get_auth_security() is properly integrated in swagger decorators."""
    print("🔍 Testing conversation auth security integration...")
    # Routes are registered on a blueprint (`@bp.route`, 094424bc0) and some span several
    # lines, so the decorators are read from the parsed file, not counted as text.
    from test_support.route_decorators import route_functions, swagger_placement_issues

    routes = route_functions("route_backend_conversations.py")
    assert routes, "No route functions found"
    misplaced = swagger_placement_issues(routes)
    assert not misplaced, f"Routes without @swagger_route(security=get_auth_security()): {misplaced}"
    print(f"✅ All {len(routes)} conversation routes have auth security integration")
    return True

if __name__ == "__main__":
    print("🧪 Running Backend Conversations Swagger Integration Tests...")
    print("=" * 60)
    
    tests = [
        test_conversations_swagger_imports,
        test_conversations_swagger_decorators,
        test_conversations_decorator_order,
        test_conversations_endpoint_coverage,
        test_conversations_auth_security_integration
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
        print("✅ All conversations swagger integration tests PASSED!")
        print("🎉 Swagger integration successfully applied to all conversation endpoints")
        print("📚 All endpoints will now appear in /swagger documentation")
        print("🔐 Authentication security properly configured for all endpoints")
    else:
        print("❌ Some tests FAILED!")
        print("⚠️  Please review the swagger integration implementation")
    
    sys.exit(0 if success else 1)