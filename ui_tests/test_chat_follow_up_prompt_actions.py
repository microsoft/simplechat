# test_chat_follow_up_prompt_actions.py
"""
UI test for chat follow-up prompt actions.
Version: 1.0.344
Implemented in: 0.241.050
Updated in 1.0.344: follow-ups come from the server's follow-through pass

This test ensures follow-up pills render from metadata.follow_through.follow_ups
under the last assistant message only, that the answer text is shown as written,
that clicking a pill sends it immediately (no countdown), and that a suggested
memory change posts to the memory-changes decision endpoint.
"""

import json
import os
from pathlib import Path

import pytest


BASE_URL = os.getenv("SIMPLECHAT_UI_BASE_URL", "").rstrip("/")
CHAT_STORAGE_STATE = os.getenv("SIMPLECHAT_UI_STORAGE_STATE", "")


@pytest.mark.ui
def test_chat_follow_up_pills_and_memory_lines_from_follow_through():
    """Validate follow-through pills and memory lines on a configured chat page."""
    if not BASE_URL:
        pytest.skip("Set SIMPLECHAT_UI_BASE_URL to run this UI test.")
    if CHAT_STORAGE_STATE and not Path(CHAT_STORAGE_STATE).exists():
        pytest.skip("Set SIMPLECHAT_UI_STORAGE_STATE to a valid authenticated storage state file.")
    try:
        from playwright.sync_api import expect, sync_playwright
    except ModuleNotFoundError:
        pytest.skip("Install ui_tests requirements to run Playwright UI tests.")

    playwright = sync_playwright().start()
    browser = playwright.chromium.launch()
    context_kwargs = {"viewport": {"width": 1440, "height": 1000}}
    if CHAT_STORAGE_STATE:
        context_kwargs["storage_state"] = CHAT_STORAGE_STATE
    context = browser.new_context(**context_kwargs)
    page = context.new_page()

    decision_requests = []

    def handle_decision(route, request):
        decision_requests.append({"url": request.url, "body": request.post_data_json})
        saved_entry = {
            "id": "mem-1", "action": "add", "memory_type": "fact",
            "value": "Prefers short decks", "memory_id": "fact-1",
            "requested": False, "status": "saved",
        }
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({
                "entry": saved_entry,
                "follow_through": {"version": 1, "follow_ups": [], "memory": [saved_entry]},
            }),
        )

    page.route("**/memory-changes/**", handle_decision)
    # The turn-off is checked against a fulfilled save, so the account's own preference is untouched.
    setting_saves = []

    def handle_settings(route, request):
        if request.method != "POST":
            route.continue_()
            return
        setting_saves.append(request.post_data_json)
        route.fulfill(status=200, content_type="application/json", body=json.dumps({"message": "saved"}))

    page.route("**/api/user/settings", handle_settings)
    # Keep the pill click from reaching the model: the send itself is what is checked.
    page.route("**/api/chat/stream", lambda route, request: route.abort())

    try:
        response = page.goto(f"{BASE_URL}/chats", wait_until="domcontentloaded")
        assert response is not None, "Expected a navigation response for chat."
        if response.status in {401, 403, 404}:
            pytest.skip("Configured storage state cannot access chat.")
        assert response.ok, f"Expected chat to load, got HTTP {response.status}."
        page.wait_for_function("() => window.chatMessages && typeof window.chatMessages.appendMessage === 'function'")

        page.evaluate(
            """
            () => {
                window.chatSuggestions = { followUps: true, memoryChanges: true, memoryOffers: true };
                const markdown = `Bottom line

Would you like me to make a shorter deck?`;
                const followThrough = (followUps, memory) => ({ version: 1, follow_ups: followUps, memory });
                const append = (id, followUps, memory) => window.chatMessages.appendMessage(
                    'AI', markdown, null, id, false, [], [], [], null, null,
                    {
                        id, role: 'assistant', content: markdown, conversation_id: 'conv-ui-test',
                        metadata: { follow_through: followThrough(followUps, memory) },
                    },
                    true
                );
                document.querySelectorAll('[data-message-id^="test-follow-through-"]').forEach(el => el.remove());
                append('test-follow-through-older', [{ id: 'f0', text: 'Older follow-up', basis: 'answer' }], []);
                append(
                    'test-follow-through-latest',
                    [
                        { id: 'f1', text: 'Make a five-slide version', basis: 'answer' },
                        { id: 'f2', text: 'Use my usual deck template', basis: 'memory' },
                    ],
                    [{
                        id: 'mem-1', action: 'add', memory_type: 'fact', value: 'Prefers short decks',
                        memory_id: null, requested: false, status: 'suggested',
                    }]
                );
            }
            """
        )

        older_pills = page.locator('[data-message-id="test-follow-through-older"] .assistant-follow-up-action')
        expect(older_pills).to_have_count(0)

        latest = page.locator('[data-message-id="test-follow-through-latest"]')
        pills = latest.locator('.assistant-follow-up-action')
        expect(pills).to_have_count(2)
        expect(pills.nth(0)).to_contain_text("Make a five-slide version")
        expect(pills.nth(0).locator('.bi-arrow-return-right')).to_have_count(1)
        expect(pills.nth(1).locator('.bi-bookmark')).to_have_count(1)
        assert pills.nth(1).get_attribute("title") == "Suggested from your saved memories"

        # The answer text is shown as written; nothing is stripped from it.
        assert "Would you like me to make a shorter deck?" in latest.locator('.message-text').inner_text()

        memory_line = latest.locator('.assistant-memory-change')
        expect(memory_line).to_contain_text('Remember "Prefers short decks"?')
        memory_line.get_by_role("button", name="Save").click()
        expect(latest.locator('.assistant-memory-change')).to_contain_text("Saved to memory: Prefers short decks")
        assert len(decision_requests) == 1
        assert "/api/conversations/conv-ui-test/messages/test-follow-through-latest/memory-changes/mem-1" in decision_requests[0]["url"]
        assert decision_requests[0]["body"] == {"decision": "save"}

        # Turning suggestions off hides the pills at once and saves the person's setting.
        latest.get_by_role("button", name="Turn off suggestions").click()
        expect(pills).to_have_count(0)
        assert {"settings": {"suggestedFollowUpsEnabled": False}} in setting_saves
        page.evaluate(
            """
            () => {
                window.chatSuggestions = { ...window.chatSuggestions, followUps: true };
                const message = document.querySelector('[data-message-id="test-follow-through-latest"]');
                window.chatMessages.renderAssistantFollowThrough(message, {
                    version: 1, memory: [],
                    follow_ups: [{ id: 'f1', text: 'Make a five-slide version', basis: 'answer' }],
                });
            }
            """
        )

        # A pill click sends immediately: the input is used and cleared, with no countdown.
        pills.nth(0).click()
        expect(page.locator('#send-btn .follow-up-send-progress')).to_have_count(0)
        expect(page.locator('#chatbox .user-message').last).to_contain_text("Make a five-slide version")
    finally:
        context.close()
        browser.close()
        playwright.stop()
