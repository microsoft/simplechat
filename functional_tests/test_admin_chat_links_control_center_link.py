#!/usr/bin/env python3
# test_admin_chat_links_control_center_link.py
"""
Functional test for the Control Center link beside the Enable Chat Links switch.
Version: 0.261.541
Implemented in: 0.261.541

This test ensures that both Admin Settings pages point an administrator who turns chat
links on to Control Center's Chat Links section, where global links are created and every
link is reviewed and revoked, and that the link shows only while the switch is on.
"""

import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parent))

from test_support.app_stubs import import_app_module
from test_support.versioning import assert_app_version_at_least


ROOT_DIR = Path(__file__).resolve().parents[1]
APP_DIR = ROOT_DIR / "application" / "single_app"
V2_SRC = ROOT_DIR / "application" / "v2_ui" / "src"
CONTROL_CENTER_PATH = "/v2/control-center/chat-links"
COMPONENT = "chat-links-control-center-link"


def _read(path):
    return path.read_text(encoding="utf-8")


def test_v2_field_links_to_control_center_only_while_links_are_on():
    """The V2 schema declares the link under the switch, gated on it."""
    assert_app_version_at_least("0.261.541")
    fields = import_app_module("admin_settings_fields")
    section = fields.ADMIN_SETTINGS_FIELDS["chat-links-section"]
    keys = [field.get("key") or field.get("component") for field in section]
    assert keys == ["enable_chat_links", COMPONENT], keys

    link_field = section[1]
    assert link_field["type"] == "component"
    assert link_field["depends_on"] == {"key": "enable_chat_links", "equals": True}

    page = _read(V2_SRC / "pages" / "AdminSettingsPage.tsx")
    assert f"case '{COMPONENT}':" in page
    component = _read(V2_SRC / "components" / "admin" / "ChatLinksControlCenterLink.tsx")
    # The V2 router's basename is /v2, so the in-app route drops that prefix.
    assert 'to="/control-center/chat-links"' in component
    assert 'target="_blank"' in component


def test_classic_card_links_to_control_center_only_while_links_are_on():
    """The classic card shows the same link, hidden with d-none while the switch is off."""
    pane = _read(APP_DIR / "templates" / "admin" / "_panes" / "chat-experience.html")
    card = pane.split('id="chat-links-section"', 1)[1].split('id="workspace-scope-lock-section"', 1)[0]
    assert f'href="{CONTROL_CENTER_PATH}"' in card
    assert 'id="chat_links_control_center_link"' in card
    assert "{% if not settings.enable_chat_links %} d-none{% endif %}" in card

    script = _read(APP_DIR / "static" / "js" / "admin" / "admin_settings.js")
    assert "chatLinksControlCenterLink.classList.toggle('d-none', !enableChatLinksToggle.checked)" in script


if __name__ == "__main__":
    success = True
    for test in (
        test_v2_field_links_to_control_center_only_while_links_are_on,
        test_classic_card_links_to_control_center_only_while_links_are_on,
    ):
        try:
            test()
            print(f"{test.__name__} passed")
        except Exception as error:
            import traceback

            print(f"{test.__name__} failed: {error}")
            traceback.print_exc()
            success = False
    sys.exit(0 if success else 1)
