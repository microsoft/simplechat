# test_chat_follow_up_prompt_actions.py
"""
Functional test for chat follow-up prompt actions.
Version: 1.0.344
Implemented in: 0.241.050
Updated in 1.0.344: follow-ups come from the server's follow-through pass

This test ensures the classic chat renders follow-up pills from the assistant
message's metadata.follow_through.follow_ups (not from regex parsing of the
answer text), sends a clicked pill immediately with no countdown, keeps pills
under the last assistant message only, and posts memory decisions to the
memory-changes endpoint.
"""

import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
CHAT_JS_DIR = REPO_ROOT / "application" / "single_app" / "static" / "js" / "chat"
CHAT_MESSAGES_JS = CHAT_JS_DIR / "chat-messages.js"
CHAT_STREAMING_JS = CHAT_JS_DIR / "chat-streaming.js"
CHATS_CSS = REPO_ROOT / "application" / "single_app" / "static" / "css" / "chats.css"


def _function_body(source, signature):
    """Return the source of one top-level function, from its signature to the next one."""
    start = source.index(signature)
    next_function = source.find("\nfunction ", start + len(signature))
    next_export = source.find("\nexport function ", start + len(signature))
    ends = [index for index in (next_function, next_export) if index >= 0]
    return source[start:min(ends) if ends else len(source)]


def test_text_parsed_follow_ups_and_countdown_are_gone():
    """Validate the regex extraction, tail stripping and countdown were removed."""
    print("Testing that text-parsed follow-ups are removed...")

    source = CHAT_MESSAGES_JS.read_text(encoding="utf-8")
    removed_names = [
        "extractSuggestedFollowUpPrompts",
        "buildFollowUpRenderModel",
        "stripSuggestedFollowUpSourceText",
        "findTrailingFollowUpTriggerLineIndex",
        "extractFollowUpSuggestionCandidates",
        "extractQuestionFollowUpCandidates",
        "normalizeFollowUpQuestionCandidate",
        "MAX_SUGGESTED_FOLLOW_UP_ACTIONS",
        "FOLLOW_UP_TRIGGER_PATTERNS",
        "renderSuggestedFollowUpButtons",
        "stageFollowUpPrompt",
        "startFollowUpAutoSendCountdown",
        "clearFollowUpAutoSendCountdown",
        "followUpAutoSendCancel",
        "followUpSuggestions",
    ]
    for name in removed_names:
        assert name not in source, f"{name} should be removed from chat-messages.js"

    # The answer text is rendered as written.
    assert "const parsedMath = parseMath(String(messageContent || ''));" in source
    assert "do\\s+you\\s+want\\s+me\\s+to" not in source

    css_source = CHATS_CSS.read_text(encoding="utf-8")
    assert "follow-up-send-progress" not in css_source
    assert "follow-up-auto-send-active" not in css_source
    assert ".assistant-follow-up-action {" in css_source


def test_follow_ups_come_from_follow_through_metadata():
    """Validate pills are built from metadata.follow_through.follow_ups."""
    print("Testing follow-ups from follow-through metadata...")

    source = CHAT_MESSAGES_JS.read_text(encoding="utf-8")

    assert "followThrough?.follow_ups" in source
    assert "fullMessageObject?.metadata?.follow_through" in source

    pills = _function_body(source, "function renderFollowUpPills(")
    assert "button.className = 'btn btn-sm btn-outline-primary assistant-follow-up-action'" in pills
    assert "followUp.basis === 'memory'" in pills
    assert "'bi-bookmark'" in pills and "'bi-arrow-return-right'" in pills
    assert "'Suggested from your saved memories'" in pills
    assert "document.createTextNode(followUpText)" in pills
    assert "innerHTML" not in pills
    assert "button.disabled = isStreaming" in pills

    send = _function_body(source, "function sendFollowUpPrompt(")
    assert "userInput.value = followUpText" in send
    assert "sendMessage();" in send
    assert "isAssistantResponseStreaming()" in send
    assert "requestAnimationFrame" not in send and "setTimeout" not in send


def test_pills_only_show_under_last_assistant_message():
    """Validate pills are cleared on every append and rendered only on the last message."""
    print("Testing pills only under the last assistant message...")

    source = CHAT_MESSAGES_JS.read_text(encoding="utf-8")

    append_message = _function_body(source, "export function appendMessage(")
    guard = 'if (!chatbox || sender === "System") return;'
    assert guard in append_message
    assert "clearFollowUpPills();" in append_message
    assert append_message.index("clearFollowUpPills();") < append_message.index("document.createElement(\"div\")")

    pills = _function_body(source, "function renderFollowUpPills(")
    assert "getMostRecentRenderedMessage() !== messageDiv" in pills

    # The follow-through renders once the AI message is in the chatbox, with no
    # other message appended in between.
    append_call = "chatbox.appendChild(messageDiv); // Append AI message"
    render_call = "renderAssistantFollowThrough("
    assert append_call in source and render_call in append_message
    between = source[source.index(append_call) + len(append_call):source.index(render_call, source.index(append_call))]
    assert "appendChild(messageDiv)" not in between and "function " not in between, between

    streaming_source = CHAT_STREAMING_JS.read_text(encoding="utf-8")
    assert "renderAssistantFollowThrough(existingFinalMessage, finalData.metadata.follow_through" in streaming_source


def test_memory_lines_use_decision_endpoint_and_safe_dom():
    """Validate memory lines post decisions to the memory-changes endpoint and use textContent."""
    print("Testing memory change lines...")

    source = CHAT_MESSAGES_JS.read_text(encoding="utf-8")

    assert "/memory-changes/${encodeURIComponent(changeId)}" in source
    assert "/api/conversations/${encodeURIComponent(conversationId)}/messages/${encodeURIComponent(messageId)}" in source

    post = _function_body(source, "async function postMemoryChangeDecision(")
    assert "method: 'POST'" in post
    assert "const requestBody = { decision };" in post
    assert "requestBody.value = value;" in post
    assert "responseData.follow_through" in post
    assert "renderMemoryChangeLines(messageDiv, messageDiv.followThroughState)" in post

    line = _function_body(source, "function buildMemoryChangeLine(")
    for wording in ('`Remember "${value}"?`', '`Update memory "${previousValue}" → "${value}"?`',
                    '`Forget "${previousValue}"?`', "'Memory change undone.'"):
        assert wording in line, wording
    for decision in ("'save'", "'dismiss'", "'undo'"):
        assert decision in line, decision
    assert "status === 'dismissed'" in line
    assert "innerHTML" not in line

    assert "Saved to memory: " in source and "Updated memory: " in source and "Removed from memory: " in source
    assert "text-danger" in _function_body(source, "function showMemoryChangeError(")


def test_suggestions_can_be_turned_off_from_the_chat():
    """Validate rendering follows the switches and the in-chat turn-off saves the person's setting."""
    source = CHAT_MESSAGES_JS.read_text(encoding="utf-8")

    pills = _function_body(source, "function renderFollowUpPills(")
    assert "!isChatSuggestionOn('followUps')" in pills
    assert "turnOffChatSuggestion('followUps', 'suggestedFollowUpsEnabled'" in pills
    line = _function_body(source, "function buildMemoryChangeLine(")
    assert "status !== 'suggested' || !isChatSuggestionOn('memoryOffers')" in line
    assert "entry.requested" not in line, "an offer is an offer, whoever started it (from 1.0.425)"
    assert "turnOffChatSuggestion('memoryOffers', 'memorySuggestionsEnabled'" in line
    turn_off = _function_body(source, "async function turnOffChatSuggestion(")
    assert "await saveUserSetting({ [settingKey]: false })" in turn_off
    assert "[kind]: true" in turn_off, "a failed save brings the suggestions back"


def test_chat_inline_export_prompt_variants_are_recognized():
    """Validate natural presentation/deck wording is included in export intent detection."""
    print("Testing chat inline export prompt variants...")

    source = CHAT_MESSAGES_JS.read_text(encoding="utf-8")

    assert "create|make|generate|draft|write|prepare|compose|build|send|export|provide|turn|convert" in source
    assert "slide deck|presentation deck|executive deck|board deck|deck|slides?" in source
    assert "hasPresentationIntent && !hasPowerPointIntent" in source


if __name__ == "__main__":
    tests = [
        test_text_parsed_follow_ups_and_countdown_are_gone,
        test_follow_ups_come_from_follow_through_metadata,
        test_pills_only_show_under_last_assistant_message,
        test_memory_lines_use_decision_endpoint_and_safe_dom,
        test_suggestions_can_be_turned_off_from_the_chat,
        test_chat_inline_export_prompt_variants_are_recognized,
    ]
    results = []
    for test in tests:
        try:
            test()
            print(f"Test passed: {test.__name__}")
            results.append(True)
        except Exception as test_error:
            print(f"Test failed: {test.__name__}: {test_error}")
            import traceback
            traceback.print_exc()
            results.append(False)

    passed = sum(results)
    print(f"Results: {passed}/{len(results)} tests passed")
    sys.exit(0 if all(results) else 1)
