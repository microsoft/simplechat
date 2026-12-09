# test_docs_capability_slides.py
"""
Browser coverage for screenshots on documentation pages.
Version: 1.0.134
Implemented in: 0.261.398
Updated in: 1.0.134

Docs pages show application screenshots, videos, and diagrams drawn in the
site's style. The presentation slide screenshots stay in the repository as a
record, but no page shows them. This test checks that the pages that used to
show a slide no longer do, and that a screenshot loads at its own proportions,
enlarges in the lightbox, and hands focus back when the lightbox closes, in the
light and dark themes at desktop and phone sizes. It also checks that search
finds a generated feature page.

Run against a built, served docs site via SIMPLECHAT_DOCS_BASE_URL. The shared
Azure Playwright fixture uses DefaultAzureCredential and azure-mgmt-playwright
when configured, or the existing local-browser path without provisioning.
"""

import os
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect

from fixtures.playwright_connection import connect_options  # noqa: F401


ROOT = Path(__file__).resolve().parents[1]
BASE_URL = os.getenv("SIMPLECHAT_DOCS_BASE_URL", "").rstrip("/")
FORMER_SLIDE_PAGES = [
    "/features/agents/",
    "/features/workflows/",
    "/features/workspace-scope-lock/",
    "/features/conversation-details/",
    "/guides/use-prompts-in-chat/",
    "/explanation/architecture/",
    "/reference/application-workflows/",
]
SCREENSHOT_CASES = [
    ("/", "simplechat-1-0-cited-answer"),
    ("/admin/chat/", "admin-settings/citation.png"),
    ("/guides/create-an-agent/", "create-an-agent-step-3.png"),
    ("/reference/chat-controls/", "chat-controls-conversation-list.png"),
]
VIEWPORTS = [
    pytest.param({"width": 1440, "height": 960}, id="desktop"),
    pytest.param({"width": 390, "height": 844}, id="mobile"),
]


def _require_base_url():
    if not BASE_URL:
        pytest.skip("Set SIMPLECHAT_DOCS_BASE_URL to the served Jekyll site.")


@pytest.mark.ui
@pytest.mark.parametrize("route", FORMER_SLIDE_PAGES)
def test_pages_show_no_presentation_slides(page, route):
    _require_base_url()
    response = page.goto(f"{BASE_URL}{route}", wait_until="domcontentloaded")
    assert response is not None and response.ok
    expect(page.locator("h1").first).to_be_visible()
    assert page.locator("img[src*='/images/slides/']").count() == 0
    assert page.locator("[data-docs-media-src*='/images/slides/']").count() == 0


@pytest.mark.ui
@pytest.mark.parametrize("route, image_name", SCREENSHOT_CASES)
@pytest.mark.parametrize("viewport", VIEWPORTS)
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_screenshots_load_and_enlarge_without_cropping(page, route, image_name, viewport, theme):
    _require_base_url()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.set_viewport_size(viewport)
    response = page.goto(f"{BASE_URL}{route}", wait_until="networkidle")
    assert response is not None and response.ok
    page.evaluate("(theme) => document.documentElement.setAttribute('data-bs-theme', theme)", theme)

    trigger = page.locator(f"button[data-docs-media-zoom='true'][data-docs-media-src*='{image_name}']:visible").first
    image = trigger.locator("img.docs-media-image")
    expect(image).to_be_visible()
    image.scroll_into_view_if_needed()
    page.wait_for_function(
        "(image) => image.complete && image.naturalWidth > 0",
        arg=image.element_handle(),
    )
    details = image.evaluate(
        """(image) => {
            const box = image.getBoundingClientRect();
            return {
                width: image.naturalWidth, height: image.naturalHeight,
                renderedWidth: box.width, renderedHeight: box.height,
                fit: getComputedStyle(image).objectFit,
                src: image.currentSrc,
                alt: image.alt
            };
        }"""
    )
    natural_ratio = details["width"] / details["height"]
    rendered_ratio = details["renderedWidth"] / details["renderedHeight"]
    assert abs(rendered_ratio - natural_ratio) / natural_ratio < 0.01, details
    assert details["fit"] != "cover"
    assert details["alt"].strip()
    assert urlsplit(details["src"]).netloc == urlsplit(BASE_URL).netloc
    overflow = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
    assert overflow <= 1, f"Page overflows horizontally by {overflow}px: {route}"

    trigger.focus()
    trigger.press("Enter")
    dialog = page.get_by_role("dialog", name="Enlarged screenshot", exact=True)
    expect(dialog).to_be_visible()
    expanded = dialog.locator("img")
    expect(expanded).to_have_attribute("alt", details["alt"])
    expect(expanded).to_have_attribute("src", details["src"])
    expect(page.get_by_role("button", name="Close enlarged screenshot", exact=True)).to_be_focused()
    bounds = expanded.bounding_box()
    assert bounds is not None
    assert bounds["x"] >= 0 and bounds["y"] >= 0
    assert bounds["width"] <= viewport["width"] and bounds["height"] <= viewport["height"]
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(trigger).to_be_focused()
    assert not errors, errors

    if os.getenv("SIMPLECHAT_DOCS_CAPTURE", "") == "1":
        directory = ROOT / "ui_tests" / "artifacts" / "docs-screenshots"
        directory.mkdir(parents=True, exist_ok=True)
        stem = image_name.rsplit("/", 1)[-1].removesuffix(".png")
        page.screenshot(path=str(directory / f"{stem}-{viewport['width']}-{theme}.png"), full_page=False)


@pytest.mark.ui
def test_search_can_find_a_generated_capability_page(page):
    _require_base_url()
    response = page.goto(f"{BASE_URL}/search/", wait_until="networkidle")
    assert response is not None and response.ok
    search = page.locator("[data-docs-search-page-input='true']")
    search.fill("workspace scope lock")
    target = page.locator("a[href$='/features/workspace-scope-lock/']").first
    expect(target).to_be_visible(timeout=15000)
