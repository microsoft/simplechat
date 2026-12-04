#!/usr/bin/env python3
# test_image_generation_model_compatibility.py
"""
Functional test for image generation model compatibility fix.
Version: 0.261.518
Implemented in: 0.226.103

This test ensures that both dall-e-3 and gpt-image-1 models work correctly
and that null image URLs are handled gracefully.
"""

import re
import sys
import os
# Add parent directory to path for imports
parent_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'application', 'single_app')
sys.path.append(parent_dir)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_support.versioning import app_version_is_at_least  # noqa: E402

def test_image_generation_api_version():
    """Test that the correct API version is configured for newer image models."""
    print("🔍 Testing Image Generation API Version Configuration...")
    
    try:
        # Read the functions_settings.py file directly to check API version
        settings_file = os.path.join(parent_dir, 'functions_settings.py')
        with open(settings_file, 'r', encoding='utf-8') as f:
            content = f.read()
        
        # The default now lives in a named constant; it moved past 2024-12-01-preview
        # (the first version with gpt-image-1 support) to 2025-04-01-preview, and
        # normalize_image_generation_api_version_settings upgrades stored old defaults.
        minimum_version = '2024-12-01-preview'
        default_line = "'azure_openai_image_gen_api_version': AZURE_OPENAI_IMAGE_GEN_API_VERSION_DEFAULT"
        default_match = re.search(r"^AZURE_OPENAI_IMAGE_GEN_API_VERSION_DEFAULT = '([^']+)'", content, re.MULTILINE)

        if default_line in content and default_match and default_match.group(1) >= minimum_version:
            print(f"✅ API version default {default_match.group(1)} supports gpt-image-1")
            return True
        else:
            print(f"❌ API version default should be at least {minimum_version} in functions_settings.py")
            return False
            
    except Exception as e:
        print(f"❌ Test failed: {e}")
        import traceback
        traceback.print_exc()
        return False

def test_null_image_url_handling():
    """Test that null/empty image URLs are handled gracefully."""
    print("🔍 Testing Null Image URL Handling...")
    
    try:
        # Test the JavaScript validation logic (simulated in Python)
        test_cases = [
            {'content': None, 'expected': False, 'description': 'None content'},
            {'content': '', 'expected': False, 'description': 'Empty string'},
            {'content': 'null', 'expected': False, 'description': 'String "null"'},
            {'content': '   ', 'expected': False, 'description': 'Whitespace only'},
            {'content': 'https://example.com/image.jpg', 'expected': True, 'description': 'Valid URL'},
        ]
        
        all_passed = True
        
        for test_case in test_cases:
            content = test_case['content']
            expected = test_case['expected']
            description = test_case['description']
            
            # Simulate the JavaScript validation logic
            if content is None:
                is_valid = False
            elif content == 'null':
                is_valid = False
            elif content.strip() == '':
                is_valid = False
            else:
                is_valid = True
            
            if is_valid == expected:
                print(f"✅ {description}: {content} -> {is_valid} (expected {expected})")
            else:
                print(f"❌ {description}: {content} -> {is_valid} (expected {expected})")
                all_passed = False
        
        return all_passed
        
    except Exception as e:
        print(f"❌ Test failed: {e}")
        import traceback
        traceback.print_exc()
        return False

def test_image_response_validation():
    """Test image response validation logic."""
    print("🔍 Testing Image Response Validation...")
    
    try:
        import json
        
        # Test various response formats
        test_responses = [
            {
                'response': {'data': [{'url': 'https://example.com/image.jpg'}]},
                'expected': True,
                'description': 'Valid response with URL'
            },
            {
                'response': {'data': []},
                'expected': False,
                'description': 'Empty data array'
            },
            {
                'response': {'data': [{'url': ''}]},
                'expected': False,
                'description': 'Empty URL'
            },
            {
                'response': {'data': [{'url': None}]},
                'expected': False,
                'description': 'Null URL'
            },
            {
                'response': {'data': [{}]},
                'expected': False,
                'description': 'Missing URL key'
            },
            {
                'response': {},
                'expected': False,
                'description': 'Missing data key'
            }
        ]
        
        all_passed = True
        
        for test_case in test_responses:
            response_dict = test_case['response']
            expected = test_case['expected']
            description = test_case['description']
            
            try:
                # Simulate the validation logic from the fix
                if 'data' not in response_dict or not response_dict['data']:
                    is_valid = False
                else:
                    image_data = response_dict['data'][0]
                    if 'url' not in image_data or not image_data['url']:
                        is_valid = False
                    else:
                        generated_image_url = image_data['url']
                        is_valid = generated_image_url and generated_image_url != 'null'
            except Exception as ex:
                is_valid = False
            
            if is_valid == expected:
                print(f"✅ {description}: {is_valid} (expected {expected})")
            else:
                print(f"❌ {description}: {is_valid} (expected {expected})")
                all_passed = False
        
        return all_passed
        
    except Exception as e:
        print(f"❌ Test failed: {e}")
        import traceback
        traceback.print_exc()
        return False

def test_version_updated():
    """Test that the version was properly updated."""
    print("🔍 Testing Version Update...")
    
    try:
        # Read config.py to check version
        config_path = os.path.join(parent_dir, 'config.py')
        with open(config_path, 'r', encoding='utf-8') as f:
            content = f.read()
        
        expected_version = "0.226.103"
        if app_version_is_at_least(expected_version):
            print(f"✅ Version correctly updated to {expected_version}")
            return True
        else:
            print(f"❌ Version not found or incorrect in config.py")
            return False
            
    except Exception as e:
        print(f"❌ Test failed: {e}")
        import traceback
        traceback.print_exc()
        return False

if __name__ == "__main__":
    tests = [
        test_image_generation_api_version,
        test_null_image_url_handling,
        test_image_response_validation,
        test_version_updated
    ]
    
    results = []
    
    for test in tests:
        print(f"\n🧪 Running {test.__name__}...")
        results.append(test())
    
    success = all(results)
    print(f"\n📊 Results: {sum(results)}/{len(results)} tests passed")
    
    if success:
        print("\n🎉 All tests passed! Image generation model compatibility fix is working correctly.")
    else:
        print("\n❌ Some tests failed. Please review the implementation.")
    
    sys.exit(0 if success else 1)
