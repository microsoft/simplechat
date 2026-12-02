#!/usr/bin/env python3
# test_create_public_workspace_permission_fix.py
"""
Functional test for Create Public Workspace Permission Display Fix.
Version: 0.261.525
Implemented in: 0.227.013

This test ensures that the "Create New Public Workspace" button is only shown to users
who have the required CreatePublicWorkspaces role when the "Require Membership to Create Public Workspaces"
setting is enabled.
"""

import os
import sys
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

def test_create_public_workspace_button_visibility():
    """Test that the Create Public Workspace button is conditionally displayed based on user permissions."""
    print("🔍 Testing Create Public Workspace Button Permission Display...")
    # Since #912 (3fab884e5) /my_groups and /my_public_workspaces redirect to the profile
    # page's Groups and Public Workspaces tabs; profile() in route_frontend_profile.py and
    # templates/profile.html decide and show who may create groups and public workspaces.
    from pathlib import Path
    from test_support.profile_permissions import creation_permissions, profile_render_call

    APP_ROOT = Path(__file__).resolve().parents[1] / "application" / "single_app"

    public_route = (APP_ROOT / "route_frontend_public_workspaces.py").read_text(encoding="utf-8")
    assert "redirect(url_for('frontend_profile.profile', tab='public-workspaces'))" in public_route
    profile_template = (APP_ROOT / "templates" / "profile.html").read_text(encoding="utf-8")
    assert "{% set profile_can_create_public_workspaces_from_settings = profile_public_workspaces_enabled and (not profile_requires_create_public_workspace or 'CreatePublicWorkspaces' in profile_user_roles) %}" in profile_template
    button = profile_template.index('data-bs-target="#profileCreatePublicWorkspaceModal"')
    assert profile_template.rfind("{% if profile_can_create_public_workspaces %}", 0, button) > profile_template.rfind("{% endif %}", 0, button), (
        "Create Public Workspace button section should be within the profile_can_create_public_workspaces conditional"
    )
    modal = profile_template.index('<div class="modal fade" id="profileCreatePublicWorkspaceModal"')
    assert profile_template.rfind("{% if profile_can_create_public_workspaces %}", 0, modal) > profile_template.rfind("{% endif %}", 0, modal), (
        "Create Public Workspace modal should also be conditionally displayed"
    )
    assert "canCreatePublicWorkspaces: {{ profile_can_create_public_workspaces | tojson }}" in profile_template, (
        "JavaScript should receive canCreatePublicWorkspaces permission from the page"
    )
    print("✅ Template correctly implements conditional Create Public Workspace button display")

    assert "can_create_public_workspaces=can_create_public_workspaces" in profile_render_call(), (
        "Route should pass can_create_public_workspaces to template"
    )
    # The page itself is open to every signed-in user; only creating is restricted.
    from test_support.route_decorators import route_functions
    my_workspaces = [route for route in route_functions("route_frontend_public_workspaces.py") if route["name"] == "my_public_workspaces"]
    assert my_workspaces and "create_public_workspace_role_required" not in my_workspaces[0]["decorator_names"], (
        "@create_public_workspace_role_required decorator should be removed from my_public_workspaces route"
    )
    print("✅ Route correctly implements permission checking logic")
    print("✅ Create Public Workspace Permission Display Fix test passed!")
    return True

def test_javascript_permission_handling():
    """Test that the JavaScript correctly handles permissions."""
    print("🔍 Testing JavaScript Permission Handling...")
    
    try:
        # Read the JavaScript file
        js_path = os.path.join(os.path.dirname(__file__), "../application/single_app/static/js/public/my_public_workspaces.js")
        
        if not os.path.exists(js_path):
            raise FileNotFoundError(f"JavaScript file not found: {js_path}")
        
        with open(js_path, 'r', encoding='utf-8') as f:
            js_content = f.read()
        
        # Check that modal initialization is conditional
        if 'window.canCreatePublicWorkspaces ? new bootstrap.Modal' not in js_content:
            raise AssertionError("Modal initialization should be conditional based on permissions")
        
        # Check that form event handler is conditional
        if 'if (window.canCreatePublicWorkspaces) {' not in js_content:
            raise AssertionError("Form event handler should be conditional")
        
        if '$("#createPublicWorkspaceForm").on("submit", handleCreateForm);' not in js_content:
            raise AssertionError("Form submission handler should be present within conditional")
        
        # Check that createModal.hide() is safely handled
        if 'if (createModal) {' not in js_content or 'createModal.hide();' not in js_content:
            raise AssertionError("Modal hide should be safely handled for null modal")
        
        print("✅ JavaScript correctly handles permission-based functionality")
        
        print("✅ JavaScript Permission Handling test passed!")
        return True
        
    except Exception as e:
        print(f"❌ Test failed: {e}")
        import traceback
        traceback.print_exc()
        return False

def test_permission_logic_correctness():
    """Test that the permission logic works correctly in different scenarios."""
    print("🔍 Testing Permission Logic Scenarios...")
    # Since #912 (3fab884e5) /my_groups and /my_public_workspaces redirect to the profile
    # page's Groups and Public Workspaces tabs; profile() in route_frontend_profile.py and
    # templates/profile.html decide and show who may create groups and public workspaces.
    from pathlib import Path
    from test_support.profile_permissions import creation_permissions, profile_render_call

    APP_ROOT = Path(__file__).resolve().parents[1] / "application" / "single_app"

    on = {"enable_public_workspaces": True}
    required = {"enable_public_workspaces": True, "require_member_of_create_public_workspace": True}
    assert creation_permissions(on, [])[1], "Anyone may create public workspaces when membership is not required"
    assert creation_permissions(required, ["CreatePublicWorkspaces"])[1], "CreatePublicWorkspaces members may create"
    assert not creation_permissions(required, ["User"])[1], "Users without CreatePublicWorkspaces may not create"
    assert not creation_permissions({"enable_public_workspaces": False}, ["CreatePublicWorkspaces"])[1], (
        "Nobody may create public workspaces while they are off"
    )
    print("✅ Permission logic structure is correct")

    auth_content = (APP_ROOT / "functions_authentication.py").read_text(encoding="utf-8")
    assert "create_public_workspace_role_required" in auth_content, "Authentication decorator exists for API endpoints"
    print("✅ Permission Logic Scenarios test passed!")
    return True

if __name__ == "__main__":
    tests = [test_create_public_workspace_button_visibility, test_javascript_permission_handling, test_permission_logic_correctness]
    results = []
    
    for test in tests:
        print(f"\n🧪 Running {test.__name__}...")
        results.append(test())
    
    success = all(results)
    print(f"\n📊 Results: {sum(results)}/{len(results)} tests passed")
    
    if success:
        print("🎉 All tests passed! Create Public Workspace Permission Display Fix is working correctly.")
    else:
        print("❌ Some tests failed. Please review the implementation.")
    
    sys.exit(0 if success else 1)
