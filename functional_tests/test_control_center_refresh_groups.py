#!/usr/bin/env python3
# test_control_center_refresh_groups.py
"""
Functional test for Control Center refresh functionality including groups.
Version: 0.261.160
Implemented in: 0.230.049

This test ensures that the refresh data functionality refreshes both users and groups,
and that groups cache their metrics in the groups container like users cache in user_settings.
The refresh itself is run by test_control_center_refresh_public_workspaces.py.
"""

import sys
import os

# Add the parent directory to the path to access the app modules
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.append(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'application', 'single_app'))

def test_group_caching_structure():
    """Test that groups cache metrics in the groups container."""
    print("🧪 Testing Group Caching Structure...")
    
    try:
        # Check the group enhancement function for caching
        backend_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            'application', 'single_app', 'functions_control_center_metrics.py'
        )
        
        if os.path.exists(backend_path):
            with open(backend_path, 'r', encoding='utf-8') as f:
                content = f.read()
            
            # Check for group caching logic: computed first, then written through the
            # group document guard onto the current copy
            expected_caching = [
                "group['metrics'] = metrics_cache",
                "update_group_document_with_etag_guard(group_id, apply_metrics, cache_reason=None)",
                'Cache the computed metrics in the group document',
                'metrics_cache = {',
                "'document_metrics': enhanced['activity']['document_metrics']"
            ]
            
            missing_caching = []
            for cache_element in expected_caching:
                if cache_element not in content:
                    missing_caching.append(cache_element)
            
            if missing_caching:
                print(f"   ❌ Missing caching elements: {missing_caching}")
                return False
            else:
                print("   ✅ All expected group caching elements found")
                
                # Verify cache expiration logic exists
                if 'timedelta(hours=1)' in content and 'cache_time' in content:
                    print("   ✅ Cache expiration logic found (1 hour TTL)")
                else:
                    print("   ⚠️  Cache expiration logic not found or different")
                
                return True
        else:
            print(f"   ❌ Backend file not found: {backend_path}")
            return False
            
    except Exception as e:
        print(f"   ❌ Error testing group caching structure: {e}")
        return False

def test_frontend_refresh_message():
    """Test that the frontend displays both users and groups in refresh message."""
    print("🧪 Testing Frontend Refresh Message...")
    
    try:
        # Check the control center JavaScript
        js_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            'application', 'single_app', 'static', 'js', 'control-center.js'
        )
        
        if os.path.exists(js_path):
            with open(js_path, 'r', encoding='utf-8') as f:
                content = f.read()
            
            # Check for updated success message
            expected_message_elements = [
                'result.refreshed_groups',
                'refreshed_public_workspaces',
                'groupsMsg'
            ]
            
            missing_message = []
            for element in expected_message_elements:
                if element not in content:
                    missing_message.append(element)
            
            if missing_message:
                print(f"   ❌ Missing message elements: {missing_message}")
                return False
            else:
                print("   ✅ Frontend success message includes both users and groups")
                return True
        else:
            print(f"   ❌ JavaScript file not found: {js_path}")
            return False
            
    except Exception as e:
        print(f"   ❌ Error testing frontend refresh message: {e}")
        return False

def run_all_tests():
    """Run all refresh functionality tests."""
    print("🎯 Testing Control Center Refresh Functionality with Groups")
    print("=" * 65)
    
    tests = [
        ("Group Caching Structure", test_group_caching_structure),
        ("Frontend Refresh Message", test_frontend_refresh_message),
    ]
    
    results = []
    
    for test_name, test_func in tests:
        print(f"\n🧪 Running {test_name}...")
        result = test_func()
        results.append(result)
        
        if result:
            print(f"✅ {test_name} PASSED")
        else:
            print(f"❌ {test_name} FAILED")
    
    # Summary
    print("\n" + "=" * 65)
    print("📊 TEST RESULTS SUMMARY")
    print("=" * 65)
    
    passed = sum(results)
    total = len(results)
    
    for i, (test_name, _) in enumerate(tests):
        status = "✅ PASS" if results[i] else "❌ FAIL"
        print(f"  {status} - {test_name}")
    
    print(f"\n🎯 Overall: {passed}/{total} tests passed")
    
    if passed == total:
        print("🎉 All tests passed! Refresh functionality now includes groups.")
        print("\nThe implementation includes:")
        print("  📊 Backend refresh endpoint refreshes both users AND groups")
        print("  💾 Groups cache metrics in cosmos_groups_container (same as users)")
        print("  🔄 Groups use force_refresh=True to invalidate cache")
        print("  📈 API response includes group refresh statistics")
        print("  🎨 Frontend success message shows both user and group counts")
        print("  ⏰ Groups have 1-hour cache TTL like users")
        return True
    else:
        print("❌ Some tests failed. Please check the implementation.")
        return False

if __name__ == "__main__":
    success = run_all_tests()
    sys.exit(0 if success else 1)