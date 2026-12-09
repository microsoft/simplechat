# test_docs_showcase_pages.py
"""
UI test for docs showcase pages.
Version: 1.0.140
Implemented in: 0.241.012
Updated in: 1.0.140

This test ensures that the documentation home page, section landing pages,
guides, references, and explanations render the shared shell at desktop and
phone sizes: the top bar with its sections and search, one page title, the
sidebar with the page's own section open (beside the page from 1200px on doc
pages, and as a menu drawer below that), breadcrumbs that name the section,
page-specific content, and search results. It also checks that the old URLs
the redesign replaced still send readers to the new pages.
"""

import os
import re
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect


DOCS_BASE_URL = os.getenv("SIMPLECHAT_DOCS_BASE_URL", "").rstrip("/")
PERSISTENT_SIDEBAR_WIDTH = 1200
TOP_BAR_SEARCH_WIDTH = 768

VIEWPORTS = [
    pytest.param({"width": 1440, "height": 960}, id="desktop"),
    pytest.param({"width": 390, "height": 844}, id="mobile"),
]

# Home and section landing pages use the wide layout; every other page is a doc page.
WIDE = "wide"
DOC = "doc"

PAGES = [
    pytest.param("/", "Deploy, configure, and use SimpleChat", "h2:has-text('Start from what you want to get done')", WIDE, None, id="home"),
    pytest.param("/start/", "Get started", "h2:has-text('A path through your first day')", WIDE, "Get started", id="start-hub"),
    pytest.param("/use/", "Use SimpleChat", "h2:has-text('Documents and workspaces')", WIDE, "Use", id="use-hub"),
    pytest.param("/scenarios/", "Scenarios", ".docs-scenario-grid", WIDE, "Scenarios", id="scenarios-hub"),
    pytest.param("/admin/", "Administer SimpleChat", "h2:has-text('Which settings to configure first')", WIDE, "Administer", id="admin-hub"),
    pytest.param("/deploy/", "Deploy and operate", "h2:has-text('Which path to take')", WIDE, "Deploy and operate", id="deploy-hub"),
    pytest.param("/reference/", "Reference", ".docs-hub-groups", WIDE, "Reference", id="reference-hub"),
    pytest.param("/community/", "Community", "h2:has-text('Community calls')", WIDE, "Community", id="community-hub"),
    pytest.param("/community/calls/", "Community calls", ".docs-video-grid", DOC, "Community", id="community-calls"),
    pytest.param("/start/deployment-options/", "Choose a deployment path", "h2:has-text('Deployment options in recommended order')", DOC, "Get started", id="deployment-options"),
    pytest.param("/features/", "Features", "a[href$='/features/workflows/']", DOC, "Reference", id="features"),
    pytest.param("/start/faqs/", "Frequently asked questions", ".docs-faq-topics", DOC, "Get started", id="faq"),
    pytest.param("/start/about/", "About SimpleChat", "h2:has-text('Built as an open repo')", DOC, "Get started", id="about"),
    pytest.param("/contributing/", "Contributing to SimpleChat", "h2:has-text('Contribution Flow')", DOC, "Community", id="contributing"),
    pytest.param("/contributing/media-status/", "Media status", "h2:has-text('Videos still needed')", DOC, "Community", id="media-status"),
    pytest.param("/admin/chat/", "Chat settings", "img[src*='admin-settings/citation.png']", DOC, "Administer", id="admin-chat"),
    pytest.param("/admin_configuration/", "Admin configuration", "h2:has-text('Start with the tab guide')", DOC, "Reference", id="admin-config"),
    pytest.param("/guides/scale-simplechat-on-azure/", "Scale SimpleChat on Azure", "img[src*='scale-cosmos.png']", DOC, "Deploy and operate", id="scaling"),
    pytest.param("/reference/application-workflows/", "Application workflows", "h2:has-text('Grounded chat request walkthrough')", DOC, "Reference", id="workflows"),
    pytest.param("/guides/solution-demos/", "Solution demonstrations", "img[src*='UploadDocumentDemo.gif']", DOC, "Scenarios", id="demos"),
    pytest.param("/reference/external-applications/", "External applications", "h2:has-text('Bulk Uploader Utility')", DOC, "Reference", id="external-apps"),
    pytest.param("/setup_instructions_manual/", "Manual setup", "h2:has-text('Manual setup sections')", DOC, "Deploy and operate", id="manual-setup"),
    pytest.param("/deploy/special-scenarios/", "Special setup scenarios", "img[src*='architecture-private-endpoints-commercial.png']", DOC, "Deploy and operate", id="special-setup"),
    pytest.param("/guides/", "Guides", "h2:has-text('Start with a task')", DOC, "Use", id="guides-index"),
    pytest.param("/guides/getting-started/", "Getting started with SimpleChat", "h2:has-text('Step 1: Deploy SimpleChat')", DOC, "Get started", id="tutorial-getting-started"),
    pytest.param("/guides/create-your-first-agent/", "Create your first agent", "h2:has-text('What Are Agents?')", DOC, "Use", id="tutorial-first-agent"),
    pytest.param("/guides/upload-and-manage-documents/", "Upload and manage documents", "h2:has-text('Understanding Workspaces')", DOC, "Use", id="tutorial-uploading"),
    pytest.param("/guides/classify-documents/", "Classify documents", "h2:has-text('What Is Document Classification?')", DOC, "Use", id="tutorial-classifying"),
    pytest.param("/troubleshooting/", "Troubleshooting", "text=DISABLE_FLASK_INSTRUMENTATION", DOC, "Deploy and operate", id="troubleshooting"),
    pytest.param("/reference/api_reference/", "API reference", "h2:has-text('Documentation endpoints')", DOC, "Reference", id="reference-api"),
    pytest.param("/reference/features/", "Features reference", "h2:has-text('Feature map by operating area')", DOC, "Reference", id="reference-features"),
    pytest.param("/reference/deploy/", "Deployment reference", "h2:has-text('Recommended order')", DOC, "Deploy and operate", id="reference-deploy"),
    pytest.param("/reference/deploy/azd-cli_deploy/", "Azure Developer CLI deployment", "h2:has-text('Startup command rule for this path')", DOC, "Deploy and operate", id="reference-azd"),
    pytest.param("/reference/deploy/azurecli_powershell_deploy/", "Azure CLI with PowerShell deployment", "h2:has-text('When to choose this path')", DOC, "Deploy and operate", id="reference-azurecli"),
    pytest.param("/reference/deploy/bicep_deploy/", "Bicep deployment", "h2:has-text('Recommended workflow')", DOC, "Deploy and operate", id="reference-bicep"),
    pytest.param("/reference/deploy/manual_deploy/", "Manual deployment notes", "h2:has-text('Native Python App Service Startup Command')", DOC, "Deploy and operate", id="reference-manual"),
    pytest.param("/reference/deploy/terraform_deploy/", "Terraform deployment", "h2:has-text('Current behavior')", DOC, "Deploy and operate", id="reference-terraform"),
    pytest.param("/guides/configure-branding-and-support-settings/", "Configure branding, home page, and support settings", "h2:has-text('Health Checks')", DOC, "Administer", id="branding-settings"),
    pytest.param("/guides/add-documents/", "Add documents", "h2:has-text('Recommended upload flow')", DOC, "Use", id="add-documents"),
    pytest.param("/guides/create-agents/", "Create agents", "h2:has-text('Minimum viable agent setup')", DOC, "Use", id="create-agents"),
    pytest.param("/guides/docker-customization/", "Docker customization", "h2:has-text('Custom Certificate Authorities')", DOC, "Deploy and operate", id="docker"),
    pytest.param("/guides/enterprise-networking/", "Enterprise networking", "img[src*='architecture-private-endpoints-commercial.png']", DOC, "Deploy and operate", id="enterprise-networking"),
    pytest.param("/guides/upgrade-paths/", "Upgrade paths", "h2:has-text('Choose the Right Upgrade Path')", DOC, "Deploy and operate", id="upgrade-paths"),
    pytest.param("/guides/use-managed-identity/", "Use managed identity", "h2:has-text('What is Managed Identity?')", DOC, "Deploy and operate", id="managed-identity"),
    pytest.param("/guides/azure-speech-managed-identity-setup/", "Azure Speech managed identity setup", "h2:has-text('Grant RBAC on the Speech resource')", DOC, "Deploy and operate", id="speech-managed-identity"),
    pytest.param("/guides/servicenow/", "ServiceNow agent guides", "a[href$='/guides/servicenow/oauth-setup/']", DOC, "Scenarios", id="servicenow-index"),
    pytest.param("/guides/servicenow/integration/", "ServiceNow integration", "h2:has-text('Integration Architecture')", DOC, "Scenarios", id="servicenow-integration"),
    pytest.param("/guides/servicenow/oauth-setup/", "ServiceNow OAuth 2.0 setup", "h2:has-text('Part 1: Configure OAuth in ServiceNow')", DOC, "Scenarios", id="servicenow-oauth"),
    pytest.param("/guides/servicenow/two-agent-setup/", "ServiceNow two-agent setup", "h2:has-text('Agent 1: ServiceNow Support Agent')", DOC, "Scenarios", id="servicenow-two-agent"),
    pytest.param("/guides/servicenow/asset-management-setup/", "ServiceNow asset management setup", "h2:has-text('Step 1: Create ServiceNow Actions')", DOC, "Scenarios", id="servicenow-asset"),
    pytest.param("/explanation/", "Explanation", "h2:has-text('Continue into deeper references')", DOC, "Reference", id="explanation-index"),
    pytest.param("/explanation/architecture/", "Architecture", "h2:has-text('How a question becomes a cited answer')", DOC, "Get started", id="explanation-architecture"),
    pytest.param("/explanation/design_principles/", "Design principles", "h2:has-text('Core Philosophy')", DOC, "Get started", id="explanation-design-principles"),
    pytest.param("/explanation/feature_guidance/", "Feature guidance", "h2:has-text('Rollout groups')", DOC, "Scenarios", id="explanation-feature-guidance"),
    pytest.param("/explanation/running_simplechat_locally/", "Running SimpleChat locally", "h2:has-text('VS Code Python 3.12 Setup')", DOC, "Deploy and operate", id="explanation-running-locally"),
    pytest.param("/explanation/running_simplechat_azure_production/", "Running SimpleChat in Azure production", "h2:has-text('Default Azure Production Model in This Repo')", DOC, "Deploy and operate", id="explanation-running-azure"),
]

# Old URLs that readers, bookmarks, and the application may still use.
REDIRECTS = [
    pytest.param("/setup_instructions/", "/start/deployment-options/", id="setup-instructions"),
    pytest.param("/faqs/", "/start/faqs/", id="faqs"),
    pytest.param("/application_scaling/", "/guides/scale-simplechat-on-azure/", id="application-scaling"),
    pytest.param("/demos/", "/guides/solution-demos/", id="demos"),
    pytest.param("/external_apps_overview/", "/reference/external-applications/", id="external-apps"),
    pytest.param("/setup_instructions_special/", "/deploy/special-scenarios/", id="special-setup"),
    pytest.param("/tutorials/getting_started/", "/guides/getting-started/", id="tutorial-getting-started"),
    pytest.param("/tutorials/first_agent/", "/guides/create-your-first-agent/", id="tutorial-first-agent"),
    pytest.param("/tutorials/uploading_documents/", "/guides/upload-and-manage-documents/", id="tutorial-uploading"),
    pytest.param("/tutorials/classifying_documents/", "/guides/classify-documents/", id="tutorial-classifying"),
    pytest.param("/reference/admin_configuration/", "/admin_configuration/", id="reference-admin-config"),
    pytest.param("/how-to/admin_ui_settings/", "/guides/configure-branding-and-support-settings/", id="howto-admin-ui"),
    pytest.param("/how-to/add_documents/", "/guides/add-documents/", id="howto-add-documents"),
    pytest.param("/how-to/scaling_on_azure/", "/guides/scale-simplechat-on-azure/", id="howto-scaling"),
    pytest.param("/how-to/agents/ServiceNow/servicenow_oauth_setup/", "/guides/servicenow/oauth-setup/", id="howto-servicenow-oauth"),
    pytest.param("/explanation/scenarios/", "/scenarios/", id="old-scenarios"),
]


def _require_docs_base_url():
    if not DOCS_BASE_URL:
        pytest.skip("Set SIMPLECHAT_DOCS_BASE_URL to run this docs UI test.")


def _check_navigation(page, viewport, layout, section):
    """Check the top bar, the sidebar, and the breadcrumb for one page."""
    width = viewport["width"]
    sidebar = page.locator("#sidebar-nav")
    current = sidebar.locator(".docs-sidebar-section.is-current")

    if width >= TOP_BAR_SEARCH_WIDTH:
        expect(page.locator(".docs-topbar-search [data-docs-search='true']")).to_be_visible()

    if section:
        expect(current).to_have_count(1)
        expect(current.locator(".docs-sidebar-section-toggle")).to_have_attribute("aria-expanded", "true")
        expect(current.locator(".docs-sidebar-section-toggle span")).to_have_text(section)

    if width >= PERSISTENT_SIDEBAR_WIDTH:
        expect(page.locator(".docs-topbar-nav")).to_be_visible()
        if section:
            expect(page.locator(".docs-topbar-nav a[aria-current='page']")).to_have_text(section)
        if layout == DOC:
            expect(sidebar).to_be_visible()
            expect(current.locator(".docs-sidebar-list")).to_be_visible()
        else:
            expect(sidebar).to_be_hidden()
    else:
        expect(page.locator(".docs-topbar-nav")).to_be_hidden()
        expect(sidebar).to_be_hidden()
        page.get_by_role("button", name="Open the documentation menu").click()
        expect(sidebar).to_be_visible()
        if section:
            expect(current.locator(".docs-sidebar-list")).to_be_visible()
        page.locator("#docs-sidebar-close").click()
        expect(sidebar).to_be_hidden()

    if layout == DOC and section:
        expect(page.locator("nav.docs-crumbs a").nth(1)).to_have_text(section)


@pytest.mark.ui
@pytest.mark.parametrize("viewport", VIEWPORTS)
@pytest.mark.parametrize("path, heading, specific_selector, layout, section", PAGES)
def test_docs_showcase_pages(playwright, viewport, path, heading, specific_selector, layout, section):
    """Validate the docs pages at desktop and phone sizes."""
    _require_docs_base_url()

    browser = playwright.chromium.launch()
    context = browser.new_context(viewport=viewport)

    try:
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        response = page.goto(
            f"{DOCS_BASE_URL}{path}",
            wait_until="domcontentloaded",
            timeout=60000,
        )
        assert response is not None, f"Expected a navigation response when loading {path}."
        assert response.ok, f"Expected {path} to load successfully, got HTTP {response.status}."

        expect(page.locator(".docs-topbar")).to_be_visible()
        expect(page.locator("h1")).to_have_count(1)
        expect(page.get_by_role("heading", level=1, name=heading, exact=True)).to_be_visible()
        expect(page.locator(specific_selector).first).to_be_visible()
        overflow = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
        assert overflow <= 1, f"{path} overflows horizontally by {overflow}px."

        _check_navigation(page, viewport, layout, section)

        if path == "/":
            if viewport["width"] >= TOP_BAR_SEARCH_WIDTH:
                search = page.locator(".docs-topbar-search [data-docs-search='true']")
            else:
                page.goto(f"{DOCS_BASE_URL}/search/", wait_until="networkidle")
                search = page.locator("[data-docs-search-page-input='true']")
            search.fill("features")
            expect(page.locator(".docs-search-result-title", has_text="Features").first).to_be_visible()
            search.fill("workspace scope lock")
            expect(page.locator("a[href$='/features/workspace-scope-lock/']").first).to_be_visible()
        assert not errors, errors
    finally:
        context.close()
        browser.close()


@pytest.mark.ui
@pytest.mark.parametrize("old_path, new_path", REDIRECTS)
def test_old_docs_urls_redirect_to_their_new_pages(playwright, old_path, new_path):
    """An old URL serves a redirect page that names its replacement."""
    _require_docs_base_url()

    request = playwright.request.new_context()
    try:
        response = request.get(f"{DOCS_BASE_URL}{old_path}")
        assert response.ok, f"Expected {old_path} to load, got HTTP {response.status}."
        match = re.search(r'http-equiv="refresh" content="0; url=([^"]+)"', response.text())
        assert match, f"{old_path} is not a redirect page."
        base_path = urlsplit(DOCS_BASE_URL).path.rstrip("/")
        assert urlsplit(match.group(1)).path == f"{base_path}{new_path}", match.group(1)
    finally:
        request.dispose()
