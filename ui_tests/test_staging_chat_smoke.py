# test_staging_chat_smoke.py
"""
UI smoke test for staging chat deployment.
Version: 1.0.126
Implemented in: 0.241.014; 0.241.018
Modern interface in: 1.0.126

This test ensures that a deployed staging SimpleChat environment can load the
Modern chat page (the default since 1.0) with authenticated browser state,
accept the pinned Terms of Use if they are shown, create a conversation,
submit a message, receive the model's unique marker as the reply, and clean
up the created conversation.
"""

import os
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
import uuid

import pytest
from playwright.sync_api import expect

from staging_auth import complete_staging_terms_onboarding, is_staging_terms_path, prepare_staging_browser


BASE_URL = os.getenv("SIMPLECHAT_UI_BASE_URL", "").rstrip("/")
STORAGE_STATE = (
    os.getenv("SIMPLECHAT_UI_STORAGE_STATE", "")
    or os.getenv("SIMPLECHAT_UI_ADMIN_STORAGE_STATE", "")
)
ACCESS_TOKEN = os.getenv("SIMPLECHAT_UI_ACCESS_TOKEN", "")
TERMS_SHA256 = os.getenv("SIMPLECHAT_UI_TERMS_SHA256", "")
ARTIFACT_DIR = Path(os.getenv("SIMPLECHAT_UI_ARTIFACT_DIR", Path(__file__).parent / "artifacts"))
CUSTOM_PROMPT = os.getenv("SIMPLECHAT_UI_SMOKE_PROMPT", "")
EXPECTED_RESPONSE = "" if CUSTOM_PROMPT else f"SIMPLECHAT_CI_{uuid.uuid4().hex}"
SMOKE_PROMPT = CUSTOM_PROMPT or f"CI smoke test. Reply with exactly this text: {EXPECTED_RESPONSE}"
RESPONSE_TIMEOUT_MS = int(os.getenv("SIMPLECHAT_UI_SMOKE_RESPONSE_TIMEOUT_MS", "180000"))
CHAT_PATH = "/v2/chat"


def _require_staging_settings():
    """Skip when the staging URL or authenticated browser state is not configured."""
    if not BASE_URL:
        pytest.skip("Set SIMPLECHAT_UI_BASE_URL to run this staging UI smoke test.")
    if not ACCESS_TOKEN and (not STORAGE_STATE or not Path(STORAGE_STATE).exists()):
        pytest.skip("Set SIMPLECHAT_UI_ACCESS_TOKEN or a valid SIMPLECHAT_UI_STORAGE_STATE/SIMPLECHAT_UI_ADMIN_STORAGE_STATE file.")


def _conversation_id(url):
    return (parse_qs(urlsplit(url).query).get("conversationId") or [""])[0]


@pytest.mark.ui
def test_staging_chat_can_create_conversation_and_receive_response(playwright):
    """Validate the basic staging chat loop against a deployed environment."""
    _require_staging_settings()
    ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)

    browser = playwright.chromium.launch()
    context_options = {"viewport": {"width": 1440, "height": 900}}
    auth_headers = {}
    if ACCESS_TOKEN:
        auth_headers["Authorization"] = f"Bearer {ACCESS_TOKEN}"
        context_options["extra_http_headers"] = auth_headers
    else:
        context_options["storage_state"] = STORAGE_STATE

    context = browser.new_context(**context_options)
    prepare_staging_browser(context, BASE_URL)
    trace_path = ARTIFACT_DIR / "staging_chat_smoke_trace.zip"
    screenshot_path = ARTIFACT_DIR / "staging_chat_smoke_failure.png"
    context.tracing.start(screenshots=True, snapshots=True, sources=True)
    page = context.new_page()
    conversation_id = None
    composer = page.get_by_role("textbox", name="Message", exact=True)
    # The Modern app opens its terms page in the browser after it loads, so the test waits for
    # whichever comes first, the terms or the composer, instead of reading the address once.
    terms_text = page.locator('[data-testid="v2-terms-of-use-message"], .terms-message, .ms-terms-message')

    try:
        if ACCESS_TOKEN:
            session_response = context.request.post(f"{BASE_URL}/ci-auth/session", headers=auth_headers, timeout=30000)
            assert session_response.ok, f"Expected CI bearer session setup to succeed, got HTTP {session_response.status}."

        response = page.goto(f"{BASE_URL}{CHAT_PATH}", wait_until="load", timeout=60000)
        assert response is not None, f"Expected a navigation response when loading {CHAT_PATH}."
        if response.status in (401, 403):
            pytest.fail("Authenticated storage state was rejected by the staging chat page.")
        assert response.ok, f"Expected {CHAT_PATH} to load successfully, got HTTP {response.status}."

        expect(composer.or_(terms_text).first).to_be_visible(timeout=60000)
        if is_staging_terms_path(urlsplit(page.url).path):
            complete_staging_terms_onboarding(
                page, BASE_URL, access_token=ACCESS_TOKEN, terms_sha256=TERMS_SHA256,
            )
            if urlsplit(page.url).path != CHAT_PATH:
                page.goto(f"{BASE_URL}{CHAT_PATH}", wait_until="load", timeout=60000)
        expect(composer).to_be_visible(timeout=30000)

        # A chat page opened from elsewhere starts empty; New chat makes sure of it.
        new_chat = page.get_by_title("Start a new chat", exact=True)
        if new_chat.is_visible():
            new_chat.click()

        composer.fill(SMOKE_PROMPT)
        page.get_by_role("button", name="Send message", exact=True).click()

        messages = page.locator('[aria-label="Conversation messages"]')
        expect(messages.get_by_text(SMOKE_PROMPT, exact=True)).to_be_visible(timeout=15000)

        # The page writes the new conversation's id into the address bar once it exists.
        page.wait_for_url(lambda value: bool(_conversation_id(value)), timeout=30000)
        conversation_id = _conversation_id(page.url)
        assert conversation_id, "Expected the staging smoke test to create a conversation."

        if EXPECTED_RESPONSE:
            # The prompt holds the marker too, but only the reply is exactly the marker.
            expect(messages.get_by_text(EXPECTED_RESPONSE, exact=True).first).to_be_visible(timeout=RESPONSE_TIMEOUT_MS)
        expect(page.get_by_role("button", name="Stop generating", exact=True)).to_have_count(0, timeout=RESPONSE_TIMEOUT_MS)
        expect(messages.get_by_role("alert")).to_have_count(0)
    except Exception:
        page.screenshot(path=screenshot_path, full_page=True)
        raise
    finally:
        try:
            if conversation_id:
                cleanup = context.request.delete(f"{BASE_URL}/api/conversations/{conversation_id}", timeout=30000)
                assert cleanup.ok or cleanup.status == 404, f"CI conversation cleanup failed with HTTP {cleanup.status}."
        finally:
            context.tracing.stop(path=trace_path)
            context.close()
            browser.close()
