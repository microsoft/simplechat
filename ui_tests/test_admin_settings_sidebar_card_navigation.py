# test_admin_settings_sidebar_card_navigation.py
"""
UI tests for Admin Settings sidebar card navigation.
Version: 0.250.195
Implemented in: 0.250.195

These tests ensure newly linked configuration cards are searchable and open
the matching tab and section from the Admin Settings left sidebar.
Updated for the current Admin Settings navigation: 1.0.415 (sidebar renders
from admin_settings_nav, cards moved to the reworked tabs, two labels renamed).
"""

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "functional_tests"))
from test_support.templates import read_composed_template  # noqa: E402  (Admin Settings panes)
from test_support.nav import iter_tabs  # noqa: E402  (Admin Settings navigation map)


REPO_ROOT = Path(__file__).resolve().parents[1]
ADMIN_TEMPLATE = (
    REPO_ROOT / "application" / "single_app" / "templates" / "admin_settings.html"
)
SIDEBAR_TEMPLATE = (
    REPO_ROOT / "application" / "single_app" / "templates" / "_sidebar_nav.html"
)
SIDEBAR_SCRIPT = (
    REPO_ROOT
    / "application"
    / "single_app"
    / "static"
    / "js"
    / "admin"
    / "admin_sidebar_nav.js"
)
BASE_URL = os.getenv("SIMPLECHAT_UI_BASE_URL", "").rstrip("/")
ADMIN_STORAGE_STATE = (
    os.getenv("SIMPLECHAT_UI_ADMIN_STORAGE_STATE", "")
    or os.getenv("SIMPLECHAT_UI_STORAGE_STATE", "")
)
EXPECTED_DESTINATIONS = [
    (
        "Document Actions",
        "actions",
        "document-action-capabilities-card",
    ),
    (
        "Agent Template Approvals",
        "agents",
        "agent-template-approvals-section",
    ),
    (
        "Governance Feature Toggles",
        "feature-governance",
        "governance-feature-toggles-section",
    ),
    (
        "MCP Action Destination Governance",
        "mcp-governance",
        "governance-mcp-destination-section",
    ),
    (
        "Inbound MCP Source Governance",
        "mcp-governance",
        "governance-inbound-mcp-section",
    ),
    (
        "Feature Policies",
        "governance-policies",
        "governance-feature-policies-section",
    ),
    (
        "Delegated Item Policies",
        "governance-policies",
        "governance-item-policies-section",
    ),
    ("Chat AI Notice", "notices", "ai-notice-section"),
    ("Terms of Use", "notices", "terms-of-use-section"),
    ("AI Connections", "model-endpoints", "multi-endpoint-configuration"),
    (
        "Automatic Data Refresh",
        "control-center-config",
        "control-center-auto-refresh-section",
    ),
    (
        "Control Center Access",
        "control-center-config",
        "control-center-overview-section",
    ),
    ("Conversation Cache", "redis-caching", "conversation-cache-section"),
    ("File Downloads", "files-sharing", "file-download-settings-section"),
    ("Chat File Uploads", "chat-experience", "chat-file-uploads-section"),
    (
        "Multi-Modal Vision Analysis",
        "extraction",
        "multimodal-vision-section",
    ),
    ("Workspace Scope Lock", "chat-experience", "workspace-scope-lock-section"),
    (
        "Desktop Conversation Notifications",
        "feedback-alerts",
        "desktop-notifications-section",
    ),
    ("URL Access", "web-research", "url-access-section"),
    ("Deep Research", "web-research", "source-review-section"),
    ("Chunk Sizes", "extraction", "chunk-size-section"),
    (
        "AI Video Intelligence",
        "audio-video",
        "video-intelligence-section",
    ),
    (
        "AI Voice Conversations",
        "audio-video",
        "ai-voice-chat-section",
    ),
]


def _require_ui_environment():
    """Skip authenticated browser coverage unless its environment is ready."""
    if not BASE_URL:
        pytest.skip("Set SIMPLECHAT_UI_BASE_URL to run this UI test.")
    if not ADMIN_STORAGE_STATE or not Path(ADMIN_STORAGE_STATE).exists():
        pytest.skip(
            "Set SIMPLECHAT_UI_ADMIN_STORAGE_STATE or "
            "SIMPLECHAT_UI_STORAGE_STATE to a valid admin storage state file."
        )


@pytest.mark.ui
def test_admin_sidebar_exposes_every_new_card_destination():
    """Validate the navigation map, sidebar template and script contract.

    The sidebar renders every tab and section from ``admin_settings_nav``, so
    each destination is checked in the map, the sidebar must render the map's
    tab and section ids, and the script must resolve unaliased section ids to
    the card with the same id.
    """
    admin_source = read_composed_template(ADMIN_TEMPLATE)
    sidebar_source = SIDEBAR_TEMPLATE.read_text(encoding="utf-8")
    script_source = SIDEBAR_SCRIPT.read_text(encoding="utf-8")
    nav_sections = {
        section["id"]: (tab["id"], section["label"])
        for _, tab in iter_tabs()
        for section in tab["sections"]
    }

    assert (
        'data-tab="{{ admin_tab.id }}" data-section="{{ admin_section.id }}"'
        in sidebar_source
    )
    assert '<span class="nav-text">{{ admin_section.label }}</span>' in sidebar_source
    assert "sectionMap[sectionId] || sectionId" in script_source

    for label, tab_id, section_id in EXPECTED_DESTINATIONS:
        assert f'id="{section_id}"' in admin_source
        assert nav_sections.get(section_id) == (tab_id, label)

    assert "multimedia-support-section" not in nav_sections
    assert "noResultsDiv.innerHTML" not in script_source
    assert "message.textContent" in script_source


@pytest.mark.ui
def test_admin_sidebar_search_opens_every_new_card_destination():
    """Search for and open each new destination in an authenticated browser."""
    _require_ui_environment()

    # Keep Playwright optional so the source-contract test runs without UI deps.
    try:
        from playwright.sync_api import expect, sync_playwright
    except ModuleNotFoundError:
        pytest.skip("Install ui_tests requirements to run Playwright UI tests.")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context(storage_state=ADMIN_STORAGE_STATE)
        page = context.new_page()
        response = page.goto(
            f"{BASE_URL}/admin/settings",
            wait_until="domcontentloaded",
        )
        assert response is not None and response.ok

        page.locator("#admin-search-btn").click()
        search_input = page.locator("#admin-search-input")
        expect(search_input).to_be_visible()

        for label, tab_id, section_id in EXPECTED_DESTINATIONS:
            search_input.fill(label)
            link = page.locator(
                ".admin-nav-section"
                f'[data-tab="{tab_id}"]'
                f'[data-section="{section_id}"]'
            )
            target = page.locator(f"#{section_id}")

            if section_id == "agent-template-approvals-section":
                if link.count() == 0:
                    expect(target).to_have_count(0)
                    continue

            expect(link).to_be_visible()
            expect(link.locator(".nav-text")).to_have_text(label)
            link.click()
            expect(target).to_be_visible()
            expect(target).to_be_in_viewport()

        search_input.fill("sidebar-card-parity-no-result")
        expect(page.locator("#admin-search-no-results")).to_have_text(
            'No settings found for "sidebar-card-parity-no-result"'
        )

        context.close()
        browser.close()
