#!/usr/bin/env python3
# test_content_safety_error_handling.py
"""
Functional Test: Content Safety Error Handling for Image Generation
Tests improved error handling for content moderation blocks.
Since 7a5f8b53b (#1467) the classification lives in functions_image_generation.

Author: GitHub Copilot Assistant  
Date: 2025-09-08
Version: 0.261.524
Implemented in: 0.229.001
"""

import sys
import os

# Add the parent directory to sys.path to import application modules
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Application files are read from application/single_app, resolved from this file; the
# old paths pointed at the repository root.
APP_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'application', 'single_app')

def _provider_error(message, status_code, code):
    """An OpenAI-style error: status code plus a structured error body."""
    error = Exception(message)
    error.status_code = status_code
    error.body = {"error": {"code": code, "message": message}}
    return error


def _normalize(error):
    # Since 7a5f8b53b (#1467) every image path (chat, approvals, editing, admin test)
    # classifies provider failures with functions_image_generation; the chat route no
    # longer has its own content-safety check.
    sys.path.insert(0, APP_DIR)
    from functions_image_generation import image_generation_error_response
    return image_generation_error_response(error)


def test_backend_content_safety_error_handling():
    """Test that backend properly handles and categorizes content safety errors"""
    print("🔍 Testing backend content safety error handling...")
    refusal = "Image generation was blocked by content safety policies. Please edit the prompt and try again."
    blocked = [
        # Azure OpenAI content filter
        _provider_error("The response was filtered due to the prompt triggering content management policy.", 400, "content_filter"),
        # OpenAI image models refuse with code moderation_blocked: "Your request was
        # rejected by the safety system."
        _provider_error("Your request was rejected as a result of our safety system.", 400, "moderation_blocked"),
    ]
    for error in blocked:
        payload, status_code = _normalize(error)
        assert status_code == 400, f"{error.body['error']['code']} should be a 400 refusal, got {status_code}: {payload}"
        assert payload["error"] == refusal, payload
        assert payload.get("error_code") == "image_content_refused", payload
    print("✅ Backend properly handles content safety errors")
    return True

def test_frontend_content_safety_error_display():
    """Test that frontend properly displays content safety errors"""
    print("🔍 Testing frontend content safety error display...")
    # The chat shows the server's own message for a failed request (streaming became the
    # primary path, 54e37c870, and the client-side safety wording was removed in #835),
    # so the refusal text comes from the backend and safety messages keep their styling.
    with open(os.path.join(APP_DIR, 'static', 'js', 'chat', 'chat-streaming.js'), 'r', encoding='utf-8') as f:
        streaming = f.read()
    with open(os.path.join(APP_DIR, 'static', 'js', 'chat', 'chat-messages.js'), 'r', encoding='utf-8') as f:
        messages = f.read()
    assert "String(streamErrorData.error || `HTTP error! status: ${status}`)" in streaming, (
        "The chat should show the server's error message"
    )
    assert 'appendMessage("safety", msg.content' in messages, "Saved safety messages should use the safety sender"
    assert 'messageClass = "safety-message";' in messages and 'senderLabel = "Content Safety";' in messages
    print("✅ Frontend properly displays content safety errors")
    return True

def test_error_differentiation():
    """Test that different error types are handled appropriately"""
    print("🔍 Testing error type differentiation...")
    refused, refused_status = _normalize(_provider_error("Filtered by content management policy.", 400, "content_filter"))
    busy, busy_status = _normalize(_provider_error("Too many requests.", 429, "rate_limit_exceeded"))
    failed, failed_status = _normalize(_provider_error("Internal server error.", 500, "server_error"))
    assert (refused_status, refused["error_code"]) == (400, "image_content_refused"), refused
    assert (busy_status, busy["error_code"]) == (429, "image_rate_limited"), busy
    assert failed_status >= 500 and failed["error_code"] == "image_generation_failed", failed
    assert "technical error" in failed["error"], failed
    # Provider text is never echoed back to the user.
    assert "Internal server error" not in failed["error"]
    print("✅ Backend properly differentiates error types")
    return True

def test_user_experience_improvements():
    """Test that user experience is improved with better error messages"""
    print("🔍 Testing user experience improvements...")
    refused, _ = _normalize(_provider_error("Filtered by content management policy.", 400, "content_filter"))
    assert "Please edit the prompt and try again" in refused["error"], "Refusals should tell the user what to do"
    with open(os.path.join(APP_DIR, 'static', 'js', 'chat', 'chat-streaming.js'), 'r', encoding='utf-8') as f:
        streaming = f.read()
    assert "streamErrorData.error" in streaming, "The chat should show that guidance as sent"
    print("✅ User experience properly improved")
    return True

def main():
    """Run all tests"""
    print("🚀 Testing Content Safety Error Handling Improvements\n")
    print("Background: Improve user experience when image generation is blocked by content safety")
    print("The system should distinguish between technical errors and content policy violations.\n")
    
    tests = [
        ("Backend Content Safety Error Handling", test_backend_content_safety_error_handling),
        ("Frontend Content Safety Error Display", test_frontend_content_safety_error_display),
        ("Error Type Differentiation", test_error_differentiation),
        ("User Experience Improvements", test_user_experience_improvements)
    ]
    
    results = []
    
    for test_name, test_func in tests:
        print(f"\n📋 {test_name}")
        print("-" * 60)
        result = test_func()
        results.append(result)
        print()
    
    # Summary
    passed = sum(results)
    total = len(results)
    
    print("=" * 70)
    print(f"📊 Results: {passed}/{total} tests passed")
    
    if passed == total:
        print("🎉 All tests passed! Content safety error handling is working correctly.")
        print("\n📝 The improvements provide:")
        print("   🔸 Clear distinction between technical and content policy errors")
        print("   🔸 User-friendly messages explaining what went wrong")
        print("   🔸 Actionable guidance on how to fix content issues")
        print("   🔸 Appropriate HTTP status codes for different error types")
        print("\n💡 Users will now get helpful guidance when content is blocked!")
        return 0
    else:
        print(f"❌ {total - passed} test(s) failed. Please review the issues above.")
        return 1

if __name__ == "__main__":
    exit_code = main()
    sys.exit(exit_code)
