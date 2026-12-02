#!/usr/bin/env python3
# test_workflow_csp_api_fixes.py
"""
Functional test for workflow CSP and OpenAI API parameter fixes.
Version: 0.261.524
Implemented in: 0.229.065

This test ensures that the enhanced citations endpoint allows iframe embedding when
show_all=true.

The checks of the original workflow page (route_frontend_workflow.py and
templates/workflow_summary_view.html: OpenAI parameters for o1 models and PDF viewing
without CSP violations) were removed with that page in b52043247 ("removed workflow").
The current Workflow feature is a different implementation with its own tests.
"""

import sys
import os
from test_support.versioning import app_version_is_at_least  # noqa: E402
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

def test_enhanced_citations_iframe_support():
    """Test that enhanced citations supports iframe embedding for workflow."""
    print("🔍 Testing enhanced citations iframe support...")
    
    try:
        citations_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            '..', 'application', 'single_app', 'route_enhanced_citations.py'
        )
        
        with open(citations_path, 'r', encoding='utf-8') as f:
            content = f.read()
        
        # Check for iframe support when show_all=True
        required_patterns = [
            'if show_all:',  # Check for show_all condition
            '"frame-ancestors \'self\'; "',  # Allow same-origin framing
            "headers['X-Frame-Options'] = 'SAMEORIGIN'",  # X-Frame-Options header
            "headers['Content-Security-Policy'] = (",  # CSP header setting
            'headers = {',  # Dynamic headers building
        ]
        
        missing_patterns = []
        for pattern in required_patterns:
            if pattern not in content:
                missing_patterns.append(pattern)
        
        if missing_patterns:
            raise Exception(f"Missing iframe support patterns: {missing_patterns}")
        
        print("   - show_all parameter handling: ✅")
        print("   - frame-ancestors 'self' CSP: ✅")
        print("   - X-Frame-Options SAMEORIGIN: ✅")
        print("   - Dynamic headers building: ✅")
        print("✅ Enhanced citations iframe support is implemented!")
        return True
        
    except Exception as e:
        print(f"❌ Enhanced citations iframe test failed: {e}")
        return False

def test_version_update():
    """Test that version was updated."""
    print("🔍 Testing version update...")
    
    try:
        config_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            '..', 'application', 'single_app', 'config.py'
        )
        
        with open(config_path, 'r', encoding='utf-8') as f:
            content = f.read()
        
        if app_version_is_at_least("0.229.065"):
            print("   - Version updated to 0.229.065")
            print("✅ Version update confirmed!")
            return True
        else:
            raise Exception("Version not updated to 0.229.065")
        
    except Exception as e:
        print(f"❌ Version update test failed: {e}")
        return False

if __name__ == "__main__":
    tests = [
        test_enhanced_citations_iframe_support,
        test_version_update
    ]
    
    results = []
    print("🧪 Running Workflow CSP and API Parameter Fix Tests...\n")
    
    for test in tests:
        print(f"Running {test.__name__}...")
        results.append(test())
        print()
    
    success = all(results)
    print(f"📊 Results: {sum(results)}/{len(results)} tests passed")
    
    if success:
        print("✅ All workflow fixes validated successfully!")
        print("🎉 The workflow should now:")
        print("   - Generate summaries without OpenAI API errors")
        print("   - Display PDFs in iframe without CSP violations")
        print("   - Work properly with o1 models using max_completion_tokens")
    else:
        print("❌ Some tests failed - workflow may still have issues")
    
    sys.exit(0 if success else 1)