# test_v2_public_directory.py
"""
Production-SPA coverage for the native V2 public workspace directory page.
Version: 0.261.373
Implemented in: 0.261.175
The Create dialog holds keyboard focus and hands it back on close: 0.261.188
V2 curation removed and classic preferences preserved in: 0.261.373
Updated for the current chat composer: 1.0.309 (Documents is offered once the deployment reports
documents ready, and the Document sources picker replaced the "Search in" select).

Exercises the real public directory surface -- the browse page built on the My Workspace
design system and driven by the public directory adapter -- against closed synthetic HTTP. The
fixture serves only the native routes the page reads and writes (`GET /api/public_workspaces/
directory`, the public `GET /api/public_workspaces/<id>/logo`, and the shared `/api/user/settings`
store) and models the server's own rules, so a page that read a
personal resource, loaded a public workspace context from the directory, activated a workspace,
called the retired bare public list, or rendered a shape it could not verify would fail the run
rather than pass.

It pins the route reservation (no public context load and no `setActive` for `/public/directory`),
the view/search/paging URL state, Open deep-linking by immutable id, the public logo entitlement --
which, unlike a group, follows storage alone and is served to any caller regardless of membership --
a malformed envelope surfacing as a hard error rather than an empty directory, availability
status, a graceful deep link into a section a public workspace does not offer, no V2 curation
controls or writes, the all-public native-chat hand-off, and both themes at both breakpoints.
"""

from copy import deepcopy
from pathlib import Path
import re

import pytest
from playwright.sync_api import expect

from ui_tests.fixtures.v2_documents_ready import documents_ready_bootstrap  # noqa: F401
from ui_tests.fixtures.workspace_authoring import ORIGIN  # noqa: F401
from ui_tests.fixtures.public_directory import (  # noqa: F401
    PublicDirectoryFixture, public_directory_ui,
    MEMBER_WORKSPACE, LOGO_WORKSPACE, INACTIVE_WORKSPACE, UNKNOWN_WORKSPACE,
    MEMBER_WORKSPACE_NAME, LOGO_WORKSPACE_NAME, INACTIVE_WORKSPACE_NAME, UNKNOWN_WORKSPACE_NAME,
    LONG_WORKSPACE_NAME,
    REQUESTABLE_WORKSPACE, PENDING_WORKSPACE,
    REQUESTABLE_WORKSPACE_NAME, PENDING_WORKSPACE_NAME,
)


pytestmark = pytest.mark.ui

LAYOUTS = [
    pytest.param("light", 1440, 900, id="desktop-light"),
    pytest.param("dark", 1440, 900, id="desktop-dark"),
    pytest.param("light", 390, 844, id="mobile-light"),
    pytest.param("dark", 390, 844, id="mobile-dark"),
]

FIRST_FILLER = "Directory workspace 01"   # a page-1 none row with no stored logo.


# --------------------------------------------------------------------------
# Helpers.
# --------------------------------------------------------------------------

def open_directory(ui, **options):
    ui.open("/public/directory", **options)
    expect(ui.page.get_by_role("heading", name="Public directory", exact=True)).to_be_visible()


def row(ui, name):
    return ui.page.get_by_role("listitem").filter(has_text=name)


def search_for(ui, term):
    ui.page.get_by_placeholder("Search public workspaces by name or description").fill(term)


def directory_gets(ui):
    return [
        entry for entry in ui.requests
        if entry.path == "/api/public_workspaces/directory" and entry.method == "GET"
    ]


def logo_requests(ui, workspace_id):
    return [entry for entry in ui.requests if entry.path == f"/api/public_workspaces/{workspace_id}/logo"]


def visibility_writes(ui):
    return [entry for entry in ui.requests if entry.path == "/api/user/settings" and entry.method == "POST"]


def classic_preferences(ui):
    return {key: deepcopy(ui.preferences[key]) for key in (
        "publicDirectorySettings", "publicDirectorySavedLists", "visiblePublicWorkspaceIds",
    ) if key in ui.preferences}


def assert_no_public_context_or_activation(ui):
    assert not [entry for entry in ui.requests if entry.path.startswith("/api/v2/workspaces/public/")], (
        "The directory page must not load any public workspace context."
    )
    assert not [entry for entry in ui.requests if entry.path == "/api/public_workspaces/setActive"], (
        "The directory page must never set an active public workspace."
    )


def assert_no_legacy_list(ui):
    assert not [
        entry for entry in ui.requests
        if entry.path == "/api/public_workspaces" and entry.method == "GET"
    ], "The directory page must never call the retired bare public list."


def assert_no_personal_reads(ui):
    assert not [
        entry for entry in ui.requests
        if entry.path.startswith("/api/documents") or entry.path.startswith("/api/public-workspaces/")
    ], "The directory page must not read any personal or per-workspace document resource."


# --------------------------------------------------------------------------
# Layout.
# --------------------------------------------------------------------------

@pytest.mark.parametrize("theme,width,height", LAYOUTS)
def test_directory_layout(public_directory_ui, theme, width, height):
    """The page matches the shell in both themes and both breakpoints, with no classic hand-off."""
    ui = public_directory_ui
    open_directory(ui, theme=theme, width=width, height=height)
    expect(ui.page.get_by_placeholder("Search public workspaces by name or description")).to_be_visible()
    expect(ui.page.get_by_role("group", name="Directory view")).to_be_visible()
    expect(row(ui, LOGO_WORKSPACE_NAME)).to_be_visible()
    ui.assert_no_overflow()
    artifacts = Path(__file__).resolve().parent / "artifacts" / "v2-public-directory"
    artifacts.mkdir(parents=True, exist_ok=True)
    ui.page.screenshot(path=str(artifacts / f"directory-{theme}-{width}.png"))


# --------------------------------------------------------------------------
# Route reservation and scope.
# --------------------------------------------------------------------------

def test_directory_reserves_its_route(public_directory_ui):
    """`/public/directory` reads only the directory route; it is never treated as a workspace id."""
    ui = public_directory_ui
    open_directory(ui)
    expect(row(ui, LOGO_WORKSPACE_NAME)).to_be_visible()
    assert directory_gets(ui), "The page must load from the public directory route."
    assert_no_public_context_or_activation(ui)
    assert_no_legacy_list(ui)
    assert_no_personal_reads(ui)


# --------------------------------------------------------------------------
# Views, search and paging, all held in the URL.
# --------------------------------------------------------------------------

def test_views_filter_and_update_the_url(public_directory_ui):
    """Switching views filters to the server's membership and records the view in the URL."""
    ui, page = public_directory_ui, public_directory_ui.page
    open_directory(ui)
    page.get_by_role("button", name="My workspaces", exact=True).click()
    expect(row(ui, MEMBER_WORKSPACE_NAME)).to_be_visible()
    expect(row(ui, FIRST_FILLER)).to_have_count(0)
    assert "view=mine" in page.url

    page.get_by_role("button", name="All", exact=True).click()
    expect(row(ui, FIRST_FILLER)).to_be_visible()
    assert "view=all" in page.url


def test_search_filters_and_resets_paging(public_directory_ui):
    """A search narrows the list, records the term in the URL and returns to the first page."""
    ui, page = public_directory_ui, public_directory_ui.page
    open_directory(ui)
    search_for(ui, LOGO_WORKSPACE_NAME)
    expect(row(ui, LOGO_WORKSPACE_NAME)).to_be_visible()
    expect(row(ui, FIRST_FILLER)).to_have_count(0)
    assert "search=Atlas+library" in page.url or "search=Atlas%20library" in page.url
    assert "page=1" in page.url


def test_paging_walks_pages_via_the_url(public_directory_ui):
    """Paging moves through the filtered set and reflects the page in the URL and the controls."""
    ui, page = public_directory_ui, public_directory_ui.page
    open_directory(ui)
    expect(page.get_by_text("Page 1 of 2", exact=True)).to_be_visible()
    expect(row(ui, LOGO_WORKSPACE_NAME)).to_be_visible()

    page.get_by_role("button", name="Next workspaces", exact=True).click()
    expect(page.get_by_text("Page 2 of 2", exact=True)).to_be_visible()
    assert "page=2" in page.url
    expect(row(ui, UNKNOWN_WORKSPACE_NAME)).to_be_visible()
    expect(row(ui, LOGO_WORKSPACE_NAME)).to_have_count(0)
    expect(page.get_by_role("button", name="Next workspaces", exact=True)).to_be_disabled()


def test_an_out_of_range_url_page_is_clamped(public_directory_ui):
    """A hand-edited page far beyond the maximum is clamped into range, not sent as a repeatable 400."""
    ui, page = public_directory_ui, public_directory_ui.page
    ui.open("/public/directory?page=25000")
    expect(page.get_by_role("heading", name="Public directory", exact=True)).to_be_visible()
    gets = directory_gets(ui)
    assert gets, "The page must load from the public directory route."
    assert gets[-1].query.get("page") == ["10000"], (
        "An out-of-range URL page must be clamped to the server maximum before the request."
    )
    expect(page.get_by_role("alert").filter(has_text="The public directory could not be read")).to_have_count(0)


def test_a_search_over_the_limit_is_held_client_side(public_directory_ui):
    """A search past 200 code points shows the server's message, keeps the list and sends nothing."""
    ui, page = public_directory_ui, public_directory_ui.page
    open_directory(ui)
    expect(row(ui, LOGO_WORKSPACE_NAME)).to_be_visible()
    search_for(ui, "x" * 201)
    expect(page.get_by_role("alert").filter(has_text="Search terms can be at most 200 characters.")).to_be_visible()
    expect(row(ui, LOGO_WORKSPACE_NAME)).to_be_visible()
    assert not any("search" in entry.query for entry in directory_gets(ui)), (
        "A search over the code-point limit must never be sent to the server."
    )


# --------------------------------------------------------------------------
# Open.
# --------------------------------------------------------------------------

def test_open_navigates_by_id(public_directory_ui):
    """Open on a member row deep-links to the workspace by immutable id, not the picker's activate."""
    ui, page = public_directory_ui, public_directory_ui.page
    open_directory(ui)
    page.get_by_role("button", name="My workspaces", exact=True).click()
    row(ui, MEMBER_WORKSPACE_NAME).get_by_role("button", name=f"Open {MEMBER_WORKSPACE_NAME}", exact=True).click()
    expect(page).to_have_url(re.compile(rf"/v2/public/{re.escape(MEMBER_WORKSPACE)}(?:[/?#]|$)"))
    # The directory itself never activated a workspace; the shell it lands on owns any courtesy write.
    assert not [entry for entry in ui.requests if entry.path == "/api/public_workspaces/setActive"], (
        "Opening from the directory must not activate a workspace from the directory page."
    )


# --------------------------------------------------------------------------
# Logo entitlement: public logos follow storage alone, served to any caller.
# --------------------------------------------------------------------------

def test_a_public_logo_loads_for_any_caller_when_stored(public_directory_ui):
    """A stored public logo loads even for a non-member row; a row with none is never fetched."""
    ui, page = public_directory_ui, public_directory_ui.page
    open_directory(ui)
    expect(row(ui, LOGO_WORKSPACE_NAME)).to_be_visible()
    # LOGO_WORKSPACE is a non-member row whose logo the public directory still serves -- the public
    # difference from a group, where a stored logo on a non-member row is withheld.
    assert logo_requests(ui, LOGO_WORKSPACE), "A stored public logo must load regardless of membership."
    assert not logo_requests(ui, "pub-fill-01"), "A row with no stored logo must never request one."


# --------------------------------------------------------------------------
# Hard error.
# --------------------------------------------------------------------------

def test_a_malformed_list_is_a_hard_error(public_directory_ui):
    """A malformed envelope surfaces as a load error, never an empty directory."""
    ui, page = public_directory_ui, public_directory_ui.page
    ui.malformed_list = True
    open_directory(ui)
    expect(page.get_by_role("alert").filter(has_text="The public directory could not be read")).to_be_visible()
    expect(row(ui, LOGO_WORKSPACE_NAME)).to_have_count(0)
    expect(row(ui, FIRST_FILLER)).to_have_count(0)
    assert_no_public_context_or_activation(ui)


# --------------------------------------------------------------------------
# Long content: an 80-char name and a 500-char description stay contained.
# --------------------------------------------------------------------------

@pytest.mark.parametrize("theme,width,height", LAYOUTS)
def test_a_long_content_row_never_overflows(public_directory_ui, theme, width, height):
    """A maximal name and description stay inside the row at both breakpoints and themes."""
    ui, page = public_directory_ui, public_directory_ui.page
    open_directory(ui, theme=theme, width=width, height=height)
    search_for(ui, LONG_WORKSPACE_NAME)
    long_row = row(ui, LONG_WORKSPACE_NAME)
    expect(long_row).to_be_visible()
    # The visible Open label stays short; the full name rides in the accessible name via aria-label,
    # so an 80-character name can never stretch the shrink-0 action container.
    action = long_row.get_by_role("button", name=f"Open {LONG_WORKSPACE_NAME}", exact=True)
    expect(action).to_be_visible()
    assert action.inner_text().strip() == "Open"
    ui.assert_no_overflow()


# --------------------------------------------------------------------------
# Membership badges share the header's role labels.
# --------------------------------------------------------------------------

def test_membership_badges_use_the_shared_role_labels(public_directory_ui):
    """A member row's badge reads the friendly role label, not the raw stored role string."""
    ui, page = public_directory_ui, public_directory_ui.page
    # DocumentManager -> "Document manager". Mutating the seeded member row proves the badge shares
    # the header's mapping rather than printing the raw stored role.
    ui.directory_workspaces[MEMBER_WORKSPACE]["user_role"] = "DocumentManager"
    open_directory(ui)
    page.get_by_role("button", name="My workspaces", exact=True).click()
    expect(row(ui, MEMBER_WORKSPACE_NAME).get_by_text("Document manager", exact=True)).to_be_visible()
    expect(row(ui, MEMBER_WORKSPACE_NAME).get_by_text("DocumentManager", exact=True)).to_have_count(0)


# --------------------------------------------------------------------------
# V2 ignores classic visibility preferences without changing their stored values.
# --------------------------------------------------------------------------

@pytest.mark.parametrize("preferences", [
    {}, {"publicDirectorySettings": {}},
    {"publicDirectorySettings": {LOGO_WORKSPACE: True}},
    {"publicDirectorySettings": {LOGO_WORKSPACE: False}},
    {"publicDirectorySettings": {"another-workspace": True}},
    {"visiblePublicWorkspaceIds": [MEMBER_WORKSPACE]},
])
def test_directory_has_no_curation_and_preserves_classic_preferences(public_directory_ui, preferences):
    ui, page = public_directory_ui, public_directory_ui.page
    ui.preferences.update(deepcopy(preferences))
    ui.preferences["publicDirectorySavedLists"] = {"Classic list": [MEMBER_WORKSPACE]}
    before = classic_preferences(ui)
    open_directory(ui)
    expect(row(ui, LOGO_WORKSPACE_NAME)).to_be_visible()
    expect(page.get_by_role("checkbox", name=re.compile("in public chat"))).to_have_count(0)
    for label in ("Chat with visible", "Show all in chat", "Hide all from chat", "Save current", "Use this list"):
        expect(page.get_by_role("button", name=label, exact=True)).to_have_count(0)
    expect(page.get_by_label("Saved list", exact=True)).to_have_count(0)
    page.reload(wait_until="networkidle")
    expect(row(ui, LOGO_WORKSPACE_NAME)).to_be_visible()
    assert classic_preferences(ui) == before
    assert not visibility_writes(ui)


def test_unavailable_workspaces_still_explain_status(public_directory_ui):
    ui, page = public_directory_ui, public_directory_ui.page
    open_directory(ui)
    search_for(ui, INACTIVE_WORKSPACE_NAME)
    expect(row(ui, INACTIVE_WORKSPACE_NAME).get_by_text("Not available for chat right now.", exact=True)).to_be_visible()
    expect(page.get_by_text("You can still hide it from your list.", exact=False)).to_have_count(0)
    assert not visibility_writes(ui)
    expect(page.get_by_role("alert")).to_have_count(0)


# --------------------------------------------------------------------------
# A deep link into a section a public workspace does not offer lands gracefully.
# --------------------------------------------------------------------------

def test_a_deep_link_into_an_unavailable_section_lands_gracefully(public_directory_ui):
    """`/public/<id>/agents` shows the workspace's graceful empty state, never a crash or a leak."""
    ui, page = public_directory_ui, public_directory_ui.page
    ui.open(f"/public/{MEMBER_WORKSPACE}/agents")
    expect(page.get_by_role("heading", name="Public Workspaces", exact=True)).to_be_visible()
    # A public workspace never offers agents: the section leaves the public registry (R5), so a deep
    # link to it lands on the shell's graceful "Section not found" empty state rather than a crash.
    expect(page.get_by_text("Section not found", exact=False)).to_be_visible()
    # The workspace context loads, but no document read fires for a section that never mounts them.
    assert not [entry for entry in ui.requests if entry.path.startswith("/api/public-workspaces/")], (
        "A section that a public workspace does not offer must not trigger a document read."
    )


def create_posts(ui):
    return [
        entry for entry in ui.requests
        if entry.path == "/api/public_workspaces" and entry.method == "POST"
    ]


# --------------------------------------------------------------------------
# Create: the M10A affordance over the classic POST /api/public_workspaces, gated on the hint.
# --------------------------------------------------------------------------

def test_create_is_gated_on_the_server_hint(public_directory_ui):
    """Create is offered only when the directory hint allows it, never on the feature flag alone."""
    ui, page = public_directory_ui, public_directory_ui.page
    open_directory(ui)
    expect(page.get_by_role("button", name="Create public workspace", exact=True)).to_be_visible()


def test_create_is_hidden_when_the_hint_refuses(public_directory_ui):
    """With the feature on but the hint refusing (the classic create gate would 403), Create is gone."""
    ui, page = public_directory_ui, public_directory_ui.page
    ui.set_hints(can_create=False)
    open_directory(ui)
    expect(row(ui, LOGO_WORKSPACE_NAME)).to_be_visible()
    expect(page.get_by_role("button", name="Create public workspace", exact=True)).to_have_count(0)


def test_create_requires_a_name_before_calling_the_server(public_directory_ui):
    """The one client rule is a form nicety: a blank name never reaches the classic route."""
    ui, page = public_directory_ui, public_directory_ui.page
    open_directory(ui)
    page.get_by_role("button", name="Create public workspace", exact=True).click()
    dialog = page.get_by_role("dialog")
    expect(dialog).to_be_visible()
    dialog.get_by_role("button", name="Create public workspace", exact=True).click()
    expect(dialog.get_by_role("alert").filter(has_text="Enter a public workspace name.")).to_be_visible()
    assert not create_posts(ui), "A name the client rejects must never reach the classic create route."


def test_create_navigates_to_the_new_workspace_by_id(public_directory_ui):
    """A successful create deep-links to the new public workspace by its immutable id."""
    ui, page = public_directory_ui, public_directory_ui.page
    open_directory(ui)
    page.get_by_role("button", name="Create public workspace", exact=True).click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_label("Public Workspace name", exact=True).fill("Open science library")
    with page.expect_response(
        lambda response: response.request.method == "POST"
        and response.url.endswith("/api/public_workspaces")
    ) as created:
        dialog.get_by_role("button", name="Create public workspace", exact=True).click()
    assert created.value.status == 201
    # The reuse is the classic create route, not a native directory POST, and it carries no active
    # handshake: the created workspace's own shell owns activation once we land on it by id.
    expect(page).to_have_url(re.compile(r"/v2/public/pub-created-1(?:[/?#]|$)"))


# The document's focus is inside the open dialog, never on the page behind it.
FOCUS_IN_DIALOG = "() => Boolean(document.activeElement && document.activeElement.closest('[role=\"dialog\"]'))"


def test_the_create_dialog_holds_and_returns_keyboard_focus(public_directory_ui):
    """Opened from the keyboard, Create takes focus into the dialog, Tab and Shift+Tab stay inside it
    past both ends, and Escape hands focus back to the Create button (M11, WCAG 2.4.3)."""
    ui, page = public_directory_ui, public_directory_ui.page
    open_directory(ui)
    create = page.get_by_role("button", name="Create public workspace", exact=True)
    create.focus()
    page.keyboard.press("Enter")
    dialog = page.get_by_role("dialog")
    expect(dialog).to_be_visible()
    page.wait_for_function(FOCUS_IN_DIALOG)
    stops = dialog.locator("button:visible, input:visible, select:visible, textarea:visible").count()
    assert stops >= 3, "The Create dialog should offer its fields and its buttons."
    for key in ["Tab"] * (stops + 2) + ["Shift+Tab"] * (stops + 2):
        page.keyboard.press(key)
        assert page.evaluate(FOCUS_IN_DIALOG), f"{key} moved focus out of the open dialog."
    page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    expect(create).to_be_focused()


def test_a_role_refusal_shows_a_safe_message_keeps_the_draft_and_re_reads_the_hint(public_directory_ui):
    """A stale Create that the classic gate now 403s shows a safe message, keeps the draft, reloads."""
    ui, page = public_directory_ui, public_directory_ui.page
    open_directory(ui)
    before = len(directory_gets(ui))
    ui.create_refusal = "role"
    page.get_by_role("button", name="Create public workspace", exact=True).click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_label("Public Workspace name", exact=True).fill("Denied library")
    with page.expect_response(
        lambda response: response.request.method == "POST"
        and response.url.endswith("/api/public_workspaces")
    ) as answered:
        dialog.get_by_role("button", name="Create public workspace", exact=True).click()
    assert answered.value.status == 403
    # The classic 403 body is never echoed (it can carry an internal message); a safe, status-derived
    # sentence is shown instead, and the reviewed permission wording names the surface.
    expect(dialog.get_by_role("alert").filter(has_text="You do not have permission to create a public workspace.")).to_be_visible()
    # The typed name survives the refusal, so a policy answer never eats the draft.
    expect(dialog.get_by_label("Public Workspace name", exact=True)).to_have_value("Denied library")
    # A refusal can only mean the hint went stale, so the directory is re-read.
    expect(page.get_by_role("button", name="Create public workspace", exact=True).first).to_be_visible()
    assert len(directory_gets(ui)) > before, "A create refusal must re-read the directory hint."


# --------------------------------------------------------------------------
# The self-service document-manager request, driven by the server's returned rows.
# --------------------------------------------------------------------------

def request_button(ui, name):
    return row(ui, name).get_by_role("button", name=f"Ask to manage documents in {name}", exact=True)


def cancel_button(ui, name):
    return row(ui, name).get_by_role("button", name=f"Cancel request for {name}", exact=True)


def test_request_then_cancel_follow_the_server_rows(public_directory_ui):
    """A request turns the row to Requested, a cancel turns it back, each from the server's `{workspace}`."""
    ui, page = public_directory_ui, public_directory_ui.page
    open_directory(ui)
    search_for(ui, REQUESTABLE_WORKSPACE_NAME)
    target = row(ui, REQUESTABLE_WORKSPACE_NAME)
    expect(request_button(ui, REQUESTABLE_WORKSPACE_NAME)).to_be_visible()

    with page.expect_response(
        lambda response: response.request.method == "POST"
        and response.url.endswith(f"/api/public-workspaces/{REQUESTABLE_WORKSPACE}/membership/requests")
    ) as requested:
        request_button(ui, REQUESTABLE_WORKSPACE_NAME).click()
    assert requested.value.status == 201
    expect(target.get_by_text("Requested", exact=True)).to_be_visible()
    expect(cancel_button(ui, REQUESTABLE_WORKSPACE_NAME)).to_be_visible()
    expect(page.get_by_role("status").filter(has_text="was sent")).to_be_visible()

    with page.expect_response(
        lambda response: response.request.method == "DELETE"
        and response.url.endswith(f"/api/public-workspaces/{REQUESTABLE_WORKSPACE}/membership/requests")
    ) as cancelled:
        cancel_button(ui, REQUESTABLE_WORKSPACE_NAME).click()
    assert cancelled.value.status == 200
    expect(request_button(ui, REQUESTABLE_WORKSPACE_NAME)).to_be_visible()
    expect(target.get_by_text("Requested", exact=True)).to_have_count(0)
    # The request family never activates a workspace or loads a public context from the directory.
    assert_no_public_context_or_activation(ui)


def test_a_pending_row_starts_on_cancel_and_hides_the_request(public_directory_ui):
    """A row the server already reports pending shows the Requested pill and only a Cancel action."""
    ui = public_directory_ui
    open_directory(ui)
    search_for(ui, PENDING_WORKSPACE_NAME)
    pending = row(ui, PENDING_WORKSPACE_NAME)
    expect(pending.get_by_text("Requested", exact=True)).to_be_visible()
    expect(cancel_button(ui, PENDING_WORKSPACE_NAME)).to_be_visible()
    expect(pending.get_by_role("button", name=f"Ask to manage documents in {PENDING_WORKSPACE_NAME}", exact=True)).to_have_count(0)


def test_a_member_row_offers_no_request_control(public_directory_ui):
    """A member sees neither Ask nor Cancel: the affordance is gated on server membership, not a role check."""
    ui = public_directory_ui
    open_directory(ui)
    search_for(ui, MEMBER_WORKSPACE_NAME)
    member = row(ui, MEMBER_WORKSPACE_NAME)
    expect(member.get_by_role("button", name=f"Ask to manage documents in {MEMBER_WORKSPACE_NAME}", exact=True)).to_have_count(0)
    expect(member.get_by_role("button", name=f"Cancel request for {MEMBER_WORKSPACE_NAME}", exact=True)).to_have_count(0)


@pytest.mark.parametrize("workspace_id,workspace_name,code,action,message,expected", [
    (REQUESTABLE_WORKSPACE, REQUESTABLE_WORKSPACE_NAME, "already_member",
     "Ask to manage documents in", "You already manage this public workspace's documents.", "Open"),
    (REQUESTABLE_WORKSPACE, REQUESTABLE_WORKSPACE_NAME, "request_pending",
     "Ask to manage documents in", "You've already asked to manage this public workspace's documents.", "Cancel request for"),
    (PENDING_WORKSPACE, PENDING_WORKSPACE_NAME, "no_pending_request",
     "Cancel request for", "You don't have a pending request to manage this public workspace's documents.", "Ask to manage documents in"),
])
def test_request_conflict_codes_reload_the_row(public_directory_ui, workspace_id, workspace_name, code, action, message, expected):
    """A stale-state 409 shows the server message and reloads, so the row settles on the truth."""
    ui, page = public_directory_ui, public_directory_ui.page
    ui.force_request_conflict(workspace_id, code)
    open_directory(ui)
    search_for(ui, workspace_name)
    row(ui, workspace_name).get_by_role("button", name=f"{action} {workspace_name}", exact=True).click()
    expect(page.get_by_role("status").filter(has_text=message)).to_be_visible()
    expect(row(ui, workspace_name).get_by_role("button", name=f"{expected} {workspace_name}", exact=False)).to_be_visible()


def test_a_write_conflict_keeps_the_row_for_a_plain_retry(public_directory_ui):
    """A public_workspace_write_conflict shows its message but keeps the row unchanged, no reload."""
    ui, page = public_directory_ui, public_directory_ui.page
    ui.force_request_conflict(REQUESTABLE_WORKSPACE, "public_workspace_write_conflict")
    open_directory(ui)
    search_for(ui, REQUESTABLE_WORKSPACE_NAME)
    request_button(ui, REQUESTABLE_WORKSPACE_NAME).click()
    expect(page.get_by_role("status").filter(has_text="The public workspace changed while your request was being saved")).to_be_visible()
    # No reconciliation, no reload: the request is still on offer for a plain retry.
    expect(request_button(ui, REQUESTABLE_WORKSPACE_NAME)).to_be_visible()


def test_a_workspace_not_found_reports_and_drops_the_row(public_directory_ui):
    """A 404 says the workspace is gone and reloads, so the vanished row leaves the list."""
    ui, page = public_directory_ui, public_directory_ui.page
    ui.force_request_conflict(REQUESTABLE_WORKSPACE, "workspace_not_found")
    open_directory(ui)
    search_for(ui, REQUESTABLE_WORKSPACE_NAME)
    request_button(ui, REQUESTABLE_WORKSPACE_NAME).click()
    expect(page.get_by_role("status").filter(has_text="Public workspace not found.")).to_be_visible()
    expect(row(ui, REQUESTABLE_WORKSPACE_NAME)).to_have_count(0)


# --------------------------------------------------------------------------
# The native all-public chat hand-off never writes classic preferences.
# --------------------------------------------------------------------------

@pytest.mark.parametrize("theme,width,height", LAYOUTS)
def test_chat_with_all_public_opens_chat_and_writes_nothing(
        documents_ready_bootstrap, public_directory_ui, theme, width, height):
    """Native public chat works without a legacy navigation or preference mutation."""
    ui, page = public_directory_ui, public_directory_ui.page
    ui.seed_visibility({LOGO_WORKSPACE: False, "stale-workspace": True})
    ui.preferences["publicDirectorySavedLists"] = {"Classic list": [MEMBER_WORKSPACE]}
    before = classic_preferences(ui)
    # The chat composer reads its Document sources directory; this test only needs it answered.
    page.route("**/api/v2/document-sources?*", lambda route: route.fulfill(json={
        "browsed_workspace": None, "workspaces": [], "eligible_workspace_count": 0,
        "matching_workspace_count": 0, "workspace_next": None, "documents": [], "tags": [],
        "source_total": 0, "source_next": None, "complete": True,
    }))
    page.set_viewport_size({"width": width, "height": height})
    open_directory(ui, theme=theme)
    launch = page.get_by_role("button", name="Chat with all public", exact=True)
    expect(launch).to_be_visible()
    launch.focus()
    launch.press("Enter")
    expect(page.get_by_label("Document search scope", exact=True)).to_have_count(0)
    expect(page.get_by_label("Search in", exact=True)).to_have_count(0)
    expect(page).to_have_url(re.compile(r"/v2/chat$"))
    documents = page.get_by_title(re.compile(r"^Documents · All"))
    if not documents.is_visible():
        page.get_by_title("Manual controls", exact=True).click()
    expect(documents).to_have_attribute("aria-pressed", "true")
    documents.click()
    # The composer's Document sources picker replaced the "Search in" select; the all-public selection
    # is the Documents control's own "All public workspaces" scope, and there is no curated "visible"
    # choice anywhere.
    sources = page.get_by_role("region", name="Document sources", exact=True)
    expect(sources).to_be_visible()
    expect(page.get_by_title("Documents · All public workspaces", exact=True)).to_have_attribute(
        "aria-pressed", "true")
    expect(page.get_by_label("Search in", exact=True)).to_have_count(0)
    expect(page.locator('option[value="visible"]')).to_have_count(0)
    assert not ui.classic_visits
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert classic_preferences(ui) == before
    assert not visibility_writes(ui), "Starting public chat must not write classic preferences."


def test_empty_directory_still_has_no_curation(public_directory_ui):
    """An empty directory has an honest empty state and no curation controls."""
    ui, page = public_directory_ui, public_directory_ui.page
    ui.directory_workspaces = {}
    open_directory(ui)
    expect(page.get_by_text("No public workspaces to show", exact=True)).to_be_visible()
    expect(page.get_by_role("group", name="Chat visibility for public workspaces", exact=True)).to_have_count(0)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
