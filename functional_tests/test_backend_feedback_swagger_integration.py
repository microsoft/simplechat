#!/usr/bin/env python3
# test_backend_feedback_swagger_integration.py
"""
Functional test for backend feedback swagger integration.
Version: 0.261.524
Implemented in: 0.229.069

This test ensures that all feedback endpoints in route_backend_feedback.py 
have proper swagger integration with @swagger_route decorators and authentication security.
"""

import sys
import os
sys.path.append(os.path.dirname(os.path.abspath(__file__)))
sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'application', 'single_app'))

def test_feedback_swagger_imports():
    """Test that swagger imports are properly added to feedback route file."""
    print("🔍 Testing feedback swagger imports...")
    
    try:
        # Read the route file
        route_file_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), 
            '..', 'application', 'single_app', 
            'route_backend_feedback.py'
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

def test_feedback_swagger_decorators():
    """Test that all feedback endpoints have proper swagger decorators."""
    print("🔍 Testing feedback swagger decorators...")
    # Routes are registered on a blueprint (`@bp.route`, 094424bc0) and some span several
    # lines, so the decorators are read from the parsed file, not counted as text.
    from test_support.route_decorators import endpoints, route_functions, swagger_placement_issues

    routes = route_functions("route_backend_feedback.py")
    expected_endpoints = [('/feedback/submit', 'POST'), ('/feedback/review', 'GET'), ('/feedback/review/stats', 'GET'), ('/feedback/review/export', 'GET'), ('/feedback/review/<feedbackId>', 'GET'), ('/feedback/review/<feedbackId>', 'PATCH'), ('/feedback/review/<feedbackId>/archive', 'PATCH'), ('/feedback/retest/<feedbackId>', 'POST'), ('/feedback/my', 'GET'), ('/feedback/my/stats', 'GET'), ('/feedback/my/export', 'GET')]
    missing = sorted(set(expected_endpoints) - endpoints(routes))
    misplaced = swagger_placement_issues(routes)
    assert not missing, f"Expected endpoints are not served: {missing}"
    assert not misplaced, f"Routes without @swagger_route(security=get_auth_security()) right after the route: {misplaced}"
    print(f"✅ All {len(routes)} feedback routes are decorated")
    return True

def test_feedback_decorator_order():
    """Test that decorators are in correct order: route -> @swagger_route -> @login_required."""
    print("🔍 Testing feedback decorator order...")
    # Routes are registered on a blueprint (`@bp.route`, 094424bc0) and some span several
    # lines, so the decorators are read from the parsed file, not counted as text.
    from test_support.route_decorators import route_functions

    routes = route_functions("route_backend_feedback.py")
    assert routes, "No route functions found"
    out_of_order = []
    for route in routes:
        names = route["decorator_names"]
        swagger_index = names.index("swagger_route") if "swagger_route" in names else -1
        if swagger_index < 0 or names[swagger_index + 1:swagger_index + 2] != ["login_required"]:
            out_of_order.append(route["name"])
    assert not out_of_order, f"Expected route -> swagger_route -> login_required on: {out_of_order}"
    print(f"✅ All {len(routes)} feedback routes have the correct decorator order")
    return True

def test_feedback_endpoint_coverage():
    """Test comprehensive coverage of all feedback endpoints."""
    print("🔍 Testing feedback endpoint coverage...")
    
    try:
        # Read the route file
        route_file_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), 
            '..', 'application', 'single_app', 
            'route_backend_feedback.py'
        )
        
        with open(route_file_path, 'r', encoding='utf-8') as f:
            content = f.read()
        
        # Expected feedback management functions
        expected_functions = [
            'feedback_submit',
            'feedback_review_get',
            'feedback_review_get_single',
            'feedback_review_update',
            'feedback_review_archive',
            'feedback_review_delete',
            'feedback_retest',
            'feedback_my',
            'feedback_my_stats',
            'feedback_my_export',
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
            
        print(f"✅ All {len(found_functions)} feedback functions found")
        return True
        
    except Exception as e:
        print(f"❌ Test failed: {e}")
        import traceback
        traceback.print_exc()
        return False

def test_feedback_auth_security_integration():
    """Test that get_auth_security() is properly integrated in swagger decorators."""
    print("🔍 Testing feedback auth security integration...")
    # Routes are registered on a blueprint (`@bp.route`, 094424bc0) and some span several
    # lines, so the decorators are read from the parsed file, not counted as text.
    from test_support.route_decorators import route_functions, swagger_placement_issues

    routes = route_functions("route_backend_feedback.py")
    assert routes, "No route functions found"
    misplaced = swagger_placement_issues(routes)
    assert not misplaced, f"Routes without @swagger_route(security=get_auth_security()): {misplaced}"
    print(f"✅ All {len(routes)} feedback routes have auth security integration")
    return True

def test_feedback_role_based_access():
    """Test that review routes need @feedback_admin_required and a user's own routes need @user_required."""
    print("🔍 Testing feedback role-based access...")
    from test_support.route_decorators import route_functions

    routes = route_functions("route_backend_feedback.py")
    wrong = []
    for route in routes:
        is_review = any(path.startswith(("/feedback/review", "/feedback/retest", "/api/admin/")) for path in route["paths"])
        required = "feedback_admin_required" if is_review else "user_required"
        if required not in route["decorator_names"]:
            wrong.append((route["name"], required))
    assert routes, "No feedback routes found"
    assert not wrong, f"Routes missing their role decorator: {wrong}"
    print(f"✅ All {len(routes)} feedback routes carry their role decorator")
    return True

def test_feedback_enabled_required_preservation():
    """Test that every feedback route keeps @enabled_required("enable_user_feedback")."""
    print("🔍 Testing feedback enabled_required preservation...")
    from test_support.route_decorators import route_functions

    routes = route_functions("route_backend_feedback.py")
    gate = 'enabled_required("enable_user_feedback")'
    ungated = [route["name"] for route in routes if gate not in route["decorators"]]
    assert routes, "No feedback routes found"
    assert not ungated, f"Routes without {gate}: {ungated}"
    print(f"✅ All {len(routes)} feedback routes keep {gate}")
    return True

if __name__ == "__main__":
    print("🧪 Running Backend Feedback Swagger Integration Tests...")
    print("=" * 60)
    
    tests = [
        test_feedback_swagger_imports,
        test_feedback_swagger_decorators,
        test_feedback_decorator_order,
        test_feedback_endpoint_coverage,
        test_feedback_auth_security_integration,
        test_feedback_role_based_access,
        test_feedback_enabled_required_preservation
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
        print("✅ All feedback swagger integration tests PASSED!")
        print("🎉 Swagger integration successfully applied to all feedback endpoints")
        print("📚 All endpoints will now appear in /swagger documentation")
        print("🔐 Authentication security properly configured for all endpoints")
        print("👥 Role-based access (admin/user) properly preserved")
        print("🔒 Feedback enabling requirements preserved for all endpoints")
    else:
        print("❌ Some tests FAILED!")
        print("⚠️  Please review the swagger integration implementation")
    
    sys.exit(0 if success else 1)