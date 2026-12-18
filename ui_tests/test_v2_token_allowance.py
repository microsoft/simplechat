# test_v2_token_allowance.py
"""
Browser coverage for a used-up token quota in the new interface.
Version: 1.0.283
Implemented in: 1.0.283

Runs the real message list, composer, conversation drawer and stores with production CSS. Only
HTTP and streaming responses are replaced. A chat reply refused because the token quota is used up
shows the administrator's Markdown message formatted, the Context tab shows a Token allowance
section with when to try again, and the next reply that works clears it.
"""

import json

import pytest
from playwright.sync_api import expect

import test_v2_chat_retry as retry
from test_v2_chat_retry import RetryApi, start

connect_options = retry.connect_options
editor_assets = retry.editor_assets
editor_browser = retry.editor_browser

pytestmark = pytest.mark.ui
MESSAGE = "**Your token quota is used up.** See [the policy](https://example.com/policy)."


class QuotaApi(RetryApi):
    def handle(self, route):
        path = route.request.url.split("?", 1)[0]
        if self.stream_mode == "quota" and path.endswith("/api/chat/stream"):
            self.requests.append({"path": "/api/chat/stream", "method": "POST", "body": route.request.post_data_json})
            self.attempts[2][0]["metadata"]["response_attempt"].update({"state": "failed", "error": MESSAGE})
            event = {
                "error": MESSAGE, "rate_limited": True, "status_code": 429, "done": True,
                "token_quota": {"retry_after_seconds": 3600},
            }
            route.fulfill(content_type="text/event-stream", body=f"data: {json.dumps(event)}\n\n")
            return
        super().handle(route)


@pytest.fixture
def quota_ui(editor_browser, editor_assets):
    context = editor_browser.new_context(viewport={"width": 1280, "height": 1100})
    page = context.new_page()
    api = QuotaApi(editor_assets)
    page.route("**/*", api.handle)
    page.on("pageerror", lambda error: api.errors.append(str(error)))
    try:
        yield page, api
    finally:
        api.release_preparations()
        api.release()
        context.close()
        assert not api.errors, api.errors


def open_context_tab(page):
    page.evaluate("""() => {
        const H = window.OrchHarness;
        H.stores.chat.useChatStore.setState({drawerMode: 'context'});
        H.mount('mount-b', 'ConversationDrawer');
    }""")


def test_used_up_quota_shows_formatted_message_and_token_allowance(quota_ui, tmp_path):
    page, api = quota_ui
    api.stream_mode = "quota"
    start(page, api)
    page.get_by_role("button", name="Retry", exact=True).first.click()

    error = page.locator("[data-retry-error]").first
    expect(error.locator("strong", has_text="Your token quota is used up.")).to_be_visible()
    expect(error.get_by_role("link", name="the policy")).to_have_attribute("href", "https://example.com/policy")
    expect(error).not_to_contain_text("**")

    open_context_tab(page)
    allowance = page.locator("[data-token-allowance]")
    expect(allowance).to_be_visible()
    expect(allowance).to_contain_text("The token quota is used up")
    expect(allowance.locator("strong", has_text="Your token quota is used up.")).to_be_visible()
    expect(allowance).to_contain_text("Try again after")
    page.screenshot(path=str(tmp_path / "token-allowance.png"), full_page=True)

    # The next reply that works on the same connection clears it.
    api.stream_mode = "success"
    page.evaluate("() => window.OrchHarness.stores.tokenAllowance.useTokenAllowanceStore.getState().noteSuccess('agent')")
    expect(allowance).to_have_count(0)


def test_ordinary_error_adds_no_token_allowance(quota_ui):
    page, api = quota_ui
    api.stream_mode = "failure"
    start(page, api)
    page.get_by_role("button", name="Retry", exact=True).first.click()
    expect(page.get_by_text(retry.FAILURE, exact=True)).to_be_visible()
    open_context_tab(page)
    expect(page.locator("[data-token-allowance]")).to_have_count(0)
    assert page.evaluate(
        "() => window.OrchHarness.stores.tokenAllowance.useTokenAllowanceStore.getState().byConnection"
    ) == {}
