# test_v2_identity_editor_auth_method.py
"""
The identity editor opens with an authentication method it offers, so a fast first keystroke keeps it.
Version: 1.0.336
Implemented in: 1.0.336

A new identity's draft used to start with the API key method and be corrected by an effect after the
first render. In a public workspace, which feeds only File Sync, a name typed before that effect
committed was written from the earlier draft and put API key back: the method list then showed
Username/password (its first option) while the form had no username field. The editor now picks the
method when it opens, and a capability change re-picks it in the same change.

Covers: a name typed the instant the public editor appears; a group draft that drops Actions for
File Sync showing the username fields at once; a group draft still starting with API key; and a
saved identity keeping its saved method and username.
"""

import re

import pytest
from playwright.sync_api import expect

from ui_tests.fixtures.workspace_authoring import ORIGIN  # noqa: F401
from ui_tests.fixtures.public_identities import public_identities_ui  # noqa: F401
from ui_tests.fixtures.group_identities import group_identities_ui  # noqa: F401


pytestmark = pytest.mark.ui

TYPED_NAME = "Typed at once"

# Types the name into the editor's Name field in the same task that renders it, before React runs
# the effects of that render: the moment a person's first keystroke could land on a fast machine.
TYPE_NAME_ON_FIRST_RENDER = """(name) => {
    const observer = new MutationObserver(() => {
        const dialog = document.querySelector('[role=dialog]');
        const label = dialog && [...dialog.querySelectorAll('label')]
            .find((item) => item.textContent.trim().startsWith('Name'));
        const input = label && label.querySelector('input');
        if (!input) return;
        observer.disconnect();
        const setValue = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
        setValue.call(input, name);
        input.dispatchEvent(new Event('input', { bubbles: true }));
    });
    observer.observe(document.body, { childList: true, subtree: true });
}"""


def open_manager(ui, path):
    ui.open(path)
    expect(ui.page.get_by_role("heading", name="Identities", exact=True)).to_be_visible()
    expect(ui.page.get_by_role("button", name="New identity", exact=True)).to_be_visible()


def method(page):
    # The select sits inside its label, so its accessible name also carries the chosen option.
    return page.get_by_label(re.compile(r"^Authentication method"))


def test_a_name_typed_as_the_public_editor_opens_keeps_the_username_fields(public_identities_ui):
    """The public editor's method is Username/password from its first render, so an instant keystroke keeps it."""
    ui, page = public_identities_ui, public_identities_ui.page
    open_manager(ui, "/public/pub-a/identities")
    page.evaluate(TYPE_NAME_ON_FIRST_RENDER, TYPED_NAME)
    page.get_by_role("button", name="New identity", exact=True).click()
    expect(page.get_by_label("Name", exact=True)).to_have_value(TYPED_NAME)
    expect(method(page)).to_have_value("username_password")
    expect(page.get_by_label("Username", exact=True)).to_be_visible()
    page.get_by_label("Username", exact=True).fill("svc-user")
    expect(page.get_by_label("Name", exact=True)).to_have_value(TYPED_NAME)


def test_a_group_draft_switched_to_file_sync_shows_the_username_fields_at_once(group_identities_ui):
    """A capability change that removes the selected method re-picks it in that same change."""
    ui, page = group_identities_ui, group_identities_ui.page
    open_manager(ui, "/groups/group-a/identities")
    page.get_by_role("button", name="New identity", exact=True).click()
    # A group draft still starts as an action identity with an API key.
    expect(method(page)).to_have_value("api_key")
    expect(page.get_by_label("Username", exact=True)).to_have_count(0)
    page.get_by_role("checkbox", name=re.compile(r"^File Sync")).check()
    page.get_by_role("checkbox", name=re.compile(r"^Actions")).uncheck()
    # Typed straight after the change, from the draft that change produced.
    page.get_by_label("Name", exact=True).fill(TYPED_NAME)
    expect(method(page)).to_have_value("username_password")
    expect(page.get_by_label("Username", exact=True)).to_be_visible()
    expect(page.get_by_label("Name", exact=True)).to_have_value(TYPED_NAME)


def test_a_saved_identity_keeps_its_method_and_username(group_identities_ui):
    """Editing a saved identity opens with its saved method, not the first one offered."""
    ui, page = group_identities_ui, group_identities_ui.page
    open_manager(ui, "/groups/group-a/identities")
    row = page.get_by_role("listitem").filter(has_text="Archive file share")
    row.get_by_role("button", name="Edit Archive file share", exact=True).click()
    expect(method(page)).to_have_value("username_password")
    expect(page.get_by_label("Username", exact=True)).to_have_value("svc-archive")
    page.get_by_role("button", name="Cancel", exact=True).click()
    row = page.get_by_role("listitem").filter(has_text="Reporting service account")
    row.get_by_role("button", name="Edit Reporting service account", exact=True).click()
    expect(method(page)).to_have_value("api_key")
