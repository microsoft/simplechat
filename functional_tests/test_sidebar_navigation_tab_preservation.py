#!/usr/bin/env python3
# test_sidebar_navigation_tab_preservation.py
"""
Functional test for admin settings sidebar navigation tab preservation fix.
Version: 0.261.536
Implemented in: 0.229.046

This test specifically validates that the sidebar navigation properly preserves
the active tab when saving settings, including both tab-level and section-level
active states.

Since c1bfca2a8 the sidebar renders every tab and section from
``admin_settings_nav.ADMIN_NAV``, and the old "Search & Extract" tab was split
into Search Index, Document Extraction and Audio & Video. A saved
``#search-extract`` hash still resolves through ``LEGACY_TAB_REDIRECTS``.
"""

import sys
import os
sys.path.append(os.path.dirname(os.path.abspath(__file__)))
from test_support.nav import ADMIN_NAV, iter_tabs  # noqa: E402

def test_sidebar_navigation_structure():
    """Test that the sidebar navigation HTML structure is present."""
    print("🔍 Testing Sidebar Navigation Structure...")
    
    try:
        sidebar_nav_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "..", "application", "single_app", "templates", "_sidebar_nav.html"
        )
        
        if not os.path.exists(sidebar_nav_path):
            print(f"❌ Sidebar navigation template not found: {sidebar_nav_path}")
            return False
            
        with open(sidebar_nav_path, 'r', encoding='utf-8') as f:
            html_content = f.read()
            
        # The admin block renders from the navigation map, so its tab, section
        # and submenu markup is templated rather than spelled out per tab.
        required_elements = [
            'id="admin-settings-toggle"',
            '{% for admin_group in admin_nav %}',
            'admin-nav-tab',
            'admin-nav-section',
            'data-tab="{{ admin_tab.id }}"',
            'data-section="{{ admin_section.id }}"',
            'id="{{ admin_tab.id }}-submenu"',
        ]

        missing_elements = [element for element in required_elements if element not in html_content]
        if missing_elements:
            print(f"❌ Missing required sidebar elements: {missing_elements}")
            return False

        # The cards the old Search & Extract tab held now live in three tabs.
        sections_by_tab = {
            tab["id"]: [section["id"] for section in tab["sections"]]
            for _, tab in iter_tabs()
        }
        expected_placements = {
            "search-index": "azure-ai-search-section",
            "extraction": "document-intelligence-section",
            "audio-video": "video-intelligence-section",
            "agents": "agents-config",
        }
        misplaced = [
            f"{section_id} not in {tab_id}"
            for tab_id, section_id in expected_placements.items()
            if section_id not in sections_by_tab.get(tab_id, [])
        ]
        if misplaced:
            print(f"❌ Navigation map does not place the expected sections: {misplaced}")
            return False

        if not ADMIN_NAV:
            print("❌ Navigation map is empty")
            return False

        print("✅ Sidebar navigation structure is properly defined")
        return True
        
    except Exception as e:
        print(f"❌ Error testing sidebar structure: {e}")
        import traceback
        traceback.print_exc()
        return False

def test_sidebar_navigation_javascript_support():
    """Test that the JavaScript properly supports sidebar navigation."""
    print("🔍 Testing Sidebar Navigation JavaScript Support...")
    
    try:
        admin_settings_js_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "..", "application", "single_app", "static", "js", "admin", "admin_settings.js"
        )
        
        with open(admin_settings_js_path, 'r', encoding='utf-8') as f:
            js_content = f.read()
            
        # Check for sidebar-specific navigation support
        required_sidebar_features = [
            '.admin-nav-section.active',  # Section-level active detection
            '.admin-nav-tab.active',      # Tab-level active detection
            'data-tab',                   # Tab ID extraction
            'admin-settings-toggle',      # Sidebar detection
            'showAdminTab',               # Sidebar tab switching function
            'submenu.style.display',      # Submenu expansion
            'querySelectorAll(\'.admin-nav-tab\')', # Tab clearing
            'querySelectorAll(\'.admin-nav-section\')'  # Section clearing
        ]
        
        missing_features = []
        for feature in required_sidebar_features:
            if feature not in js_content:
                missing_features.append(feature)
                
        if missing_features:
            print(f"❌ Missing sidebar navigation features: {missing_features}")
            return False
            
        # Check for proper priority order in getCurrentActiveTab
        section_check_pos = js_content.find('.admin-nav-section.active')
        tab_check_pos = js_content.find('.admin-nav-tab.active')
        
        if section_check_pos == -1 or tab_check_pos == -1:
            print("❌ Missing active state checks in getCurrentActiveTab")
            return False
            
        if section_check_pos > tab_check_pos:
            print("❌ Section check should come before tab check for proper priority")
            return False
            
        print("✅ Sidebar navigation JavaScript support is properly implemented")
        return True
        
    except Exception as e:
        print(f"❌ Error testing sidebar JavaScript: {e}")
        import traceback
        traceback.print_exc()
        return False

def test_admin_sidebar_nav_integration():
    """Test integration with admin_sidebar_nav.js file."""
    print("🔍 Testing Admin Sidebar Navigation Integration...")
    
    try:
        admin_sidebar_nav_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "..", "application", "single_app", "static", "js", "admin", "admin_sidebar_nav.js"
        )
        
        if not os.path.exists(admin_sidebar_nav_path):
            print(f"❌ Admin sidebar nav file not found: {admin_sidebar_nav_path}")
            return False
            
        with open(admin_sidebar_nav_path, 'r', encoding='utf-8') as f:
            js_content = f.read()
            
        # Check for required functions and features
        required_functions = [
            'showAdminTab',
            'admin-nav-tab',
            'admin-nav-section',
            'data-tab',
            'data-section',
            'window.location.hash'
        ]
        
        missing_functions = []
        for func in required_functions:
            if func not in js_content:
                missing_functions.append(func)
                
        if missing_functions:
            print(f"❌ Missing required functions in admin sidebar nav: {missing_functions}")
            return False
            
        # Check for proper active state management
        active_state_features = [
            'classList.add(\'active\')',
            'classList.remove(\'active\')',
            '.admin-nav-tab',
            '.admin-nav-section'
        ]
        
        found_features = []
        for feature in active_state_features:
            if feature in js_content:
                found_features.append(feature)
                
        if len(found_features) < 3:  # Should find at least 3 of 4 features
            print(f"❌ Insufficient active state management. Found: {found_features}")
            return False
            
        print("✅ Admin sidebar navigation integration is properly configured")
        return True
        
    except Exception as e:
        print(f"❌ Error testing sidebar integration: {e}")
        import traceback
        traceback.print_exc()
        return False

def test_search_extract_tab_specific():
    """Test specific support for the search-extract tab mentioned by user."""
    print("🔍 Testing Search & Extract Tab Specific Support...")
    
    try:
        # Check both JavaScript files for search-extract support
        files_to_check = [
            ("admin_settings.js", os.path.join(
                os.path.dirname(os.path.abspath(__file__)),
                "..", "application", "single_app", "static", "js", "admin", "admin_settings.js"
            )),
            ("admin_sidebar_nav.js", os.path.join(
                os.path.dirname(os.path.abspath(__file__)),
                "..", "application", "single_app", "static", "js", "admin", "admin_sidebar_nav.js"
            )),
            ("_sidebar_nav.html", os.path.join(
                os.path.dirname(os.path.abspath(__file__)),
                "..", "application", "single_app", "templates", "_sidebar_nav.html"
            ))
        ]
        
        search_extract_support = {
            'html_structure': False,
            'js_tab_detection': False,
            'js_navigation': False
        }
        
        for file_name, file_path in files_to_check:
            if not os.path.exists(file_path):
                continue
                
            with open(file_path, 'r', encoding='utf-8') as f:
                content = f.read()
                
            if file_name == "_sidebar_nav.html":
                if 'data-tab="{{ admin_tab.id }}"' in content and 'admin_nav' in content:
                    search_extract_support['html_structure'] = True

            elif file_name == "admin_settings.js":
                if 'search-extract' in content or 'data-tab' in content:
                    search_extract_support['js_tab_detection'] = True

            elif file_name == "admin_sidebar_nav.js":
                # A saved #search-extract hash lands on the first of the tabs
                # that replaced it.
                if (
                    'showAdminTab' in content
                    and 'data-tab' in content
                    and "'search-extract': 'web-research'" in content
                ):
                    search_extract_support['js_navigation'] = True

        missing_support = []
        for feature, supported in search_extract_support.items():
            if not supported:
                missing_support.append(feature)
                
        if missing_support:
            print(f"❌ Missing search-extract support: {missing_support}")
            return False
            
        print("✅ Search & Extract tab is properly supported")
        print("   - Sidebar tabs render from the navigation map ✓")
        print("   - JavaScript tab detection support ✓")
        print("   - JavaScript navigation functions ✓")
        return True
        
    except Exception as e:
        print(f"❌ Error testing search-extract support: {e}")
        import traceback
        traceback.print_exc()
        return False

def main():
    """Run all sidebar navigation specific tests."""
    print("🧪 Running Admin Settings Sidebar Navigation Tests...\n")
    
    tests = [
        test_sidebar_navigation_structure,
        test_sidebar_navigation_javascript_support,
        test_admin_sidebar_nav_integration,
        test_search_extract_tab_specific
    ]
    
    results = []
    for test in tests:
        print(f"\n🧪 Running {test.__name__}...")
        results.append(test())
    
    success = all(results)
    print(f"\n📊 Results: {sum(results)}/{len(results)} tests passed")
    
    if success:
        print("✅ All sidebar navigation tests passed!")
        print("💡 The sidebar navigation should now preserve tabs like #search-extract when saving")
        print("🔧 Debug console logs have been added - check browser console for detailed information")
    else:
        print("❌ Some sidebar navigation tests failed")
        print("🔧 Review the sidebar navigation implementation")
    
    return success

if __name__ == "__main__":
    success = main()
    sys.exit(0 if success else 1)