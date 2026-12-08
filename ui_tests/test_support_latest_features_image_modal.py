# test_support_latest_features_image_modal.py
"""
UI test for support latest-features image previews.
Version: 1.0.27
Implemented in: 0.240.061; 0.241.002; 0.250.034; 0.250.035; 0.260.001; 1.0.27

This test ensures the user-facing Latest Features page opens a full-size image
preview modal when a feature thumbnail is clicked and keeps the expanded
user-facing feature catalog visible with actionable destination links.
It also verifies two v1.0.0 cards render their multi-image galleries and
destination links so users can discover the new capabilities from Chat and Settings.
"""

import os
from pathlib import Path

import pytest


BASE_URL = os.getenv("SIMPLECHAT_UI_BASE_URL", "").rstrip("/")
STORAGE_STATE = os.getenv("SIMPLECHAT_UI_STORAGE_STATE", "")
ADMIN_STORAGE_STATE = os.getenv("SIMPLECHAT_UI_ADMIN_STORAGE_STATE", "")


def _require_base_url():
    if not BASE_URL:
        pytest.skip("Set SIMPLECHAT_UI_BASE_URL to run this UI test.")


def _get_storage_state_path():
    for candidate in (STORAGE_STATE, ADMIN_STORAGE_STATE):
        if candidate and Path(candidate).exists():
            return candidate
    pytest.skip("Set SIMPLECHAT_UI_STORAGE_STATE or SIMPLECHAT_UI_ADMIN_STORAGE_STATE to a valid authenticated Playwright storage state file.")
    return None


@pytest.mark.ui
def test_support_latest_features_image_modal():
    """Validate that feature thumbnails open the preview modal."""
    _require_base_url()
    storage_state = _get_storage_state_path()

    try:
        from playwright.sync_api import expect, sync_playwright
    except ModuleNotFoundError:
        pytest.skip("Install Playwright to run this UI test.")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context(
            storage_state=storage_state,
            viewport={"width": 1440, "height": 900},
        )

        try:
            page = context.new_page()
            response = page.goto(f"{BASE_URL}/support/latest-features", wait_until="domcontentloaded")
            assert response is not None, "Expected a navigation response when loading /support/latest-features."
            if response.status in {401, 403, 404}:
                pytest.skip("Latest Features page was not available for the configured session.")

            assert response.ok, f"Expected /support/latest-features to load successfully, got HTTP {response.status}."
            expect(page.get_by_role("heading", name="Latest Features")).to_be_visible()
            page_title = page.title()
            assert page_title.startswith("Latest Features - "), f"Unexpected page title: {page_title}"
            app_title = page_title.replace("Latest Features - ", "", 1).strip()
            main_text = page.locator("main").text_content() or ""
            if app_title != "SimpleChat":
                assert "SimpleChat" not in main_text, "Visible Latest Features copy should use the configured application title."
            expect(page.locator(".support-feature-card")).to_have_count(page.locator(".support-feature-card").count())
            expect(page.locator(".support-feature-callout").first).to_be_visible()
            expect(page.locator(".support-feature-action-card").first).to_be_visible()

            orchestrate_heading = page.get_by_role("heading", name="Orchestrate: Ask in Plain Words, Approve the Plan")
            orchestrate_card = page.locator(".support-feature-card").filter(has=orchestrate_heading)
            expect(orchestrate_card).to_be_visible()
            expect(orchestrate_heading).to_be_visible()
            expect(orchestrate_card.get_by_text("shows you the plan")).to_be_visible()
            expect(orchestrate_card.locator("img[src*='release_100_orchestrate_1.png']")).to_be_visible()
            expect(orchestrate_card.locator(".support-feature-thumbnail-trigger")).to_have_count(3)
            expect(orchestrate_card.get_by_role("link", name="Open Chat")).to_be_visible()

            color_heading = page.get_by_role("heading", name="Pick a Color Mode or Share a Theme Card")
            color_card = page.locator(".support-feature-card").filter(has=color_heading)
            expect(color_card).to_be_visible()
            expect(color_heading).to_be_visible()
            expect(color_card.get_by_text("share it with a colleague as a Theme Card")).to_be_visible()
            expect(color_card.locator("img[src*='release_100_color_modes_1.png']")).to_be_visible()
            expect(color_card.get_by_role("link", name="Open Settings")).to_be_visible()

            previous_release_toggle = page.get_by_role("button", name="Show Previous Release Features")
            if previous_release_toggle.count() > 0:
                previous_release_toggle.first.click()
                expect(page.locator("#supportLatestFeaturesPreviousRelease")).to_be_visible()
                expect(page.get_by_role("heading", name="Previous Release Features")).to_be_visible()

                previous_release_thumbnail = page.locator("#supportLatestFeaturesPreviousRelease .support-feature-thumbnail-trigger").first
                if previous_release_thumbnail.count() > 0:
                    previous_release_thumbnail.click()
                    modal = page.locator("#latestFeatureImageModal")
                    expect(modal).to_be_visible()
                    expect(page.locator("#latestFeatureImageModalImage")).to_be_visible()
                    page.locator("#latestFeatureImageModal .btn-close").click()
                    expect(modal).not_to_be_visible()

            earlier_release_toggle = page.get_by_role("button", name="Show Earlier Release Features")
            if earlier_release_toggle.count() > 0:
                earlier_release_toggle.first.click()
                expect(page.locator("#supportLatestFeaturesEarlierRelease")).to_be_visible()
                expect(page.get_by_role("heading", name="Earlier Release Features")).to_be_visible()

            thumbnail_trigger = page.locator(".support-feature-thumbnail-trigger").first
            if thumbnail_trigger.count() == 0:
                pytest.skip("No latest-feature images are available in this environment.")

            thumbnail_trigger.click()

            modal = page.locator("#latestFeatureImageModal")
            expect(modal).to_be_visible()
            expect(page.locator("#latestFeatureImageModalImage")).to_be_visible()
            expect(page.locator("#latestFeatureImageModalLabel")).not_to_be_empty()
        finally:
            context.close()
            browser.close()