#!/usr/bin/env python3
# test_create_group_permission_fix.py
"""
Functional test for Create Group Permission Display Fix.
Version: 0.261.525
Implemented in: 0.227.012

This test ensures that the "Create New Group" button is only shown to users
who have the required CreateGroups role when the "Require Membership to Create Groups"
setting is enabled.
"""

import os
import sys
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

def test_create_group_button_visibility():
    """Test that the Create Group button is conditionally displayed based on user permissions."""
    print("🔍 Testing Create Group Button Permission Display...")
    # Since #912 (3fab884e5) /my_groups and /my_public_workspaces redirect to the profile
    # page's Groups and Public Workspaces tabs; profile() in route_frontend_profile.py and
    # templates/profile.html decide and show who may create groups and public workspaces.
    from pathlib import Path
    from test_support.profile_permissions import creation_permissions, profile_render_call

    APP_ROOT = Path(__file__).resolve().parents[1] / "application" / "single_app"

    groups_route = (APP_ROOT / "route_frontend_groups.py").read_text(encoding="utf-8")
    assert "redirect(url_for('frontend_profile.profile', tab='groups'))" in groups_route
    profile_template = (APP_ROOT / "templates" / "profile.html").read_text(encoding="utf-8")
    # The template recomputes the permission from app_settings and the user's roles, so a
    # cached page and the route agree.
    assert "{% set profile_can_create_groups_from_settings = profile_group_workspaces_enabled and profile_group_creation_enabled and (not profile_requires_create_group or 'CreateGroups' in profile_user_roles) %}" in profile_template
    button = profile_template.index('data-bs-target="#profileCreateGroupModal"')
    assert profile_template.rfind("{% if profile_can_create_groups %}", 0, button) > profile_template.rfind("{% endif %}", 0, button), (
        "Create Group button section should be within the profile_can_create_groups conditional"
    )
    modal = profile_template.index('<div class="modal fade" id="profileCreateGroupModal"')
    assert profile_template.rfind("{% if profile_can_create_groups %}", 0, modal) > profile_template.rfind("{% endif %}", 0, modal), (
        "Create Group modal should also be conditionally displayed"
    )
    assert "canCreateGroups: {{ profile_can_create_groups | tojson }}" in profile_template, (
        "JavaScript should receive canCreateGroups permission from the page"
    )
    print("✅ Template correctly implements conditional Create Group button display")

    assert "can_create_groups=can_create_groups" in profile_render_call(), "Route should pass can_create_groups to template"
    assert creation_permissions({"enable_group_workspaces": True, "require_member_of_create_group": True}, ["CreateGroups"])[0]
    assert not creation_permissions({"enable_group_workspaces": True, "require_member_of_create_group": True}, [])[0]
    print("✅ Route correctly implements permission checking logic")
    print("✅ Create Group Permission Display Fix test passed!")
    return True

def test_permission_logic_correctness():
    """Test that the permission logic works correctly in different scenarios."""
    print("🔍 Testing Permission Logic Scenarios...")
    # Since #912 (3fab884e5) /my_groups and /my_public_workspaces redirect to the profile
    # page's Groups and Public Workspaces tabs; profile() in route_frontend_profile.py and
    # templates/profile.html decide and show who may create groups and public workspaces.
    from pathlib import Path
    from test_support.profile_permissions import creation_permissions, profile_render_call

    APP_ROOT = Path(__file__).resolve().parents[1] / "application" / "single_app"

    on = {"enable_group_workspaces": True}
    required = {"enable_group_workspaces": True, "require_member_of_create_group": True}
    assert creation_permissions(on, [])[0], "Anyone may create groups when membership is not required"
    assert creation_permissions(required, ["CreateGroups"])[0], "CreateGroups members may create groups"
    assert not creation_permissions(required, ["User"])[0], "Users without CreateGroups may not create groups"
    assert not creation_permissions({"enable_group_workspaces": False}, ["CreateGroups"])[0], (
        "Nobody may create groups while group workspaces are off"
    )
    print("✅ Permission logic structure is correct")

    auth_content = (APP_ROOT / "functions_authentication.py").read_text(encoding="utf-8")
    assert "create_group_role_required" in auth_content, "Authentication decorator exists for API endpoints"
    print("✅ Permission Logic Scenarios test passed!")
    return True

if __name__ == "__main__":
    tests = [test_create_group_button_visibility, test_permission_logic_correctness]
    results = []
    
    for test in tests:
        print(f"\n🧪 Running {test.__name__}...")
        results.append(test())
    
    success = all(results)
    print(f"\n📊 Results: {sum(results)}/{len(results)} tests passed")
    
    if success:
        print("🎉 All tests passed! Create Group Permission Display Fix is working correctly.")
    else:
        print("❌ Some tests failed. Please review the implementation.")
    
    sys.exit(0 if success else 1)
