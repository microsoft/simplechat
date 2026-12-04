# test_streaming_only_chat_path.py
#!/usr/bin/env python3
"""
Functional test for streaming-only chat path migration.
Version: 0.261.516
Implemented in: 0.239.137

This test ensures that first-party chat clients use the streaming chat path,
that the legacy non-streaming fallback is not called directly from chat UI
entry points, and that obsolete streaming toggle scaffolding is removed from
the frontend now that streaming is the only supported chat mode.
"""

import sys
from pathlib import Path
from test_support.versioning import assert_app_version_at_least  # noqa: E402


ROOT = Path(__file__).resolve().parents[1]


def assert_contains(file_path: Path, expected: str) -> None:
    content = file_path.read_text(encoding="utf-8")
    if expected not in content:
        raise AssertionError(f"Expected to find {expected!r} in {file_path}")


def assert_not_contains(file_path: Path, forbidden: str) -> None:
    content = file_path.read_text(encoding="utf-8")
    if forbidden in content:
        raise AssertionError(f"Did not expect to find {forbidden!r} in {file_path}")


def test_streaming_only_chat_path() -> None:
    print("Testing streaming-only chat path migration...")

    chat_messages = ROOT / "application" / "single_app" / "static" / "js" / "chat" / "chat-messages.js"
    chat_retry = ROOT / "application" / "single_app" / "static" / "js" / "chat" / "chat-retry.js"
    chat_edit = ROOT / "application" / "single_app" / "static" / "js" / "chat" / "chat-edit.js"
    chat_streaming = ROOT / "application" / "single_app" / "static" / "js" / "chat" / "chat-streaming.js"
    route_backend_chats = ROOT / "application" / "single_app" / "route_backend_chats.py"
    chats_template = ROOT / "application" / "single_app" / "templates" / "chats.html"
    config_file = ROOT / "application" / "single_app" / "config.py"

    assert_contains(chat_messages, "sendMessageWithStreaming(")
    assert_not_contains(chat_messages, 'fetch("/api/chat"')
    assert_not_contains(chat_retry, "fetch('/api/chat'")
    assert_not_contains(chat_edit, "fetch('/api/chat'")

    assert_contains(chat_streaming, "const { endpoint = '/api/chat/stream' } = options;")
    assert_contains(chat_streaming, "return fetch(endpoint, {")
    assert_contains(chat_streaming, "finalData.image_url")
    assert_contains(chat_streaming, "finalData.reload_messages")
    assert_not_contains(chat_streaming, "initializeStreamingToggle")
    assert_not_contains(chat_streaming, "isStreamingEnabled")
    assert_not_contains(chat_streaming, "streaming-toggle-btn")

    assert_contains(route_backend_chats, "compatibility_mode = bool(data.get('image_generation'))")
    assert_contains(route_backend_chats, "generate_compatibility_response")
    assert_contains(route_backend_chats, "'user_message_id': user_message_id")
    assert_contains(route_backend_chats, 'Generating image based on')
    assert_contains(route_backend_chats, 'Preparing image model request')
    assert_contains(route_backend_chats, 'Image generated and ready to display')

    assert_not_contains(chats_template, "streaming-toggle-btn")
    assert_not_contains(chats_template, "streaming-badge")
    assert_contains(
        route_backend_chats,
        "return build_background_stream_response(\n"
        "                generate_compatibility_response, stream_session=stream_session, content_check_settings=settings,\n",
    )
    assert_contains(
        route_backend_chats,
        "return build_background_stream_response(\n"
        "            generate, stream_session=stream_session, content_check_settings=settings,\n",
    )
    assert_app_version_at_least("0.239.185")

    print("Streaming-only chat path checks passed!")


if __name__ == "__main__":
    try:
        test_streaming_only_chat_path()
        success = True
    except Exception as exc:
        print(f"Test failed: {exc}")
        import traceback
        traceback.print_exc()
        success = False

    sys.exit(0 if success else 1)
