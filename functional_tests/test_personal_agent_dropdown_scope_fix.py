#!/usr/bin/env python3
# test_personal_agent_dropdown_scope_fix.py
"""
Functional test for personal agent dropdown scope in chats.
Version: 0.261.543
Implemented in: 0.236.062

This test ensures the chat agent dropdown only treats group agents as active
when the group chat tab is explicitly selected.
"""

import os
import sys

sys.path.append(os.path.dirname(os.path.abspath(__file__)))


def _read_file(path):
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read()


def _assert_group_chat_guard(js_text, file_label):
    # 0.236.063 replaced the active-tab check (activeChatTabType/isGroupChat) with the
    # conversation's own data-chat-type: group agents count only in a group conversation.
    required_snippets = [
        "chatType.startsWith('group') ? 'group' : 'personal'",
        "} else if (conversationScope === 'group') {",
        "activeGroupId",
    ]
    missing = [snippet for snippet in required_snippets if snippet not in js_text]
    if missing:
        raise AssertionError(
            f"Missing group chat scope guard in {file_label}: {', '.join(missing)}"
        )


def test_personal_agent_dropdown_scope_guard():
    """Verify agent dropdown uses explicit group chat tab selection."""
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

    # Since #812 the main picker reads the group scope from the conversation's
    # data-chat-type (chat-conversation-scope.js) instead of the active tab.
    scope_js = _read_file(os.path.join(
        repo_root, "application", "single_app", "static", "js", "chat", "chat-conversation-scope.js",
    ))
    assert "if (chatType.startsWith('group')) {" in scope_js
    assert ("if (shouldUseConversationScopeGuard(filteringContext) && filteringContext.conversationScope === 'group') {\n"
            "        return agent.is_global || String(agent.group_id || '') === String(filteringContext.groupId || '');") in chat_agents_js
    _assert_group_chat_guard(chat_retry_js, "chat-retry.js")

    print("✅ Agent dropdown scope guard present for group chat only")
    return True


if __name__ == "__main__":
    success = test_personal_agent_dropdown_scope_guard()
    sys.exit(0 if success else 1)
