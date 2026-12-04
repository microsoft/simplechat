#!/usr/bin/env python3
# test_personal_agent_dropdown_in_chats_fix.py
"""
Functional test for personal agent dropdown visibility in chats.
Version: 0.261.543
Implemented in: 0.236.061

This test ensures that chat agent dropdown logic treats invalid active group IDs
("None", "null", "undefined") as empty so personal agents are included.
"""

import os
import sys

sys.path.append(os.path.dirname(os.path.abspath(__file__)))


def _read_file(path):
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read()


def _assert_normalization_guard(js_text, file_label):
    required_snippets = [
        "rawGroupId",
        "activeGroupId",
        "['none', 'null', 'undefined']",
    ]
    missing = [snippet for snippet in required_snippets if snippet not in js_text]
    if missing:
        raise AssertionError(
            f"Missing normalization guard in {file_label}: {', '.join(missing)}"
        )


def test_personal_agent_dropdown_guard():
    """Verify chat dropdown guards against bogus active group ids."""
    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    chat_agents_path = os.path.join(
        repo_root,
        "application",
        "single_app",
        "static",
        "js",
        "chat",
        "chat-agents.js",
    )
    chat_retry_path = os.path.join(
        repo_root,
        "application",
        "single_app",
        "static",
        "js",
        "chat",
        "chat-retry.js",
    )

    chat_agents_js = _read_file(chat_agents_path)
    chat_retry_js = _read_file(chat_retry_path)

    # Since #812 the main picker takes the conversation's group id from
    # chat-conversation-scope.js, which treats the same strings as empty.
    scope_js = _read_file(os.path.join(
        repo_root, "application", "single_app", "static", "js", "chat", "chat-conversation-scope.js",
    ))
    assert "loweredValue === 'none' || loweredValue === 'null' || loweredValue === 'undefined'" in scope_js
    assert "const groupId = sanitizeScopeId(activeItem?.getAttribute('data-group-id'));" in scope_js
    assert "getConversationFilteringContext()" in chat_agents_js
    assert "return !agent.is_group;" in chat_agents_js, "personal chats must keep personal agents"
    _assert_normalization_guard(chat_retry_js, "chat-retry.js")

    print("✅ Personal agent dropdown guard is present in chat JS files")
    return True


if __name__ == "__main__":
    success = test_personal_agent_dropdown_guard()
    sys.exit(0 if success else 1)
