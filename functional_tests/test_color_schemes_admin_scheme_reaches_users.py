#!/usr/bin/env python3
# test_color_schemes_admin_scheme_reaches_users.py
"""
Functional test for the admin color scheme reaching every user's browser.
Version: 0.261.542
Implemented in: 0.261.542

This test ensures that sanitize_settings_for_user passes the administrator's V2 color scheme
through unchanged. It used to add the top-level `public_workspace_labels` field to every
nested dict, including each palette, and the V2 client rejects a palette with any key besides
its colors, so the whole scheme was dropped and users saw the default colors.
"""

import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parent))
# The real functions_settings, not the stubbed copy test_support.app_stubs provides, whose
# sanitize_settings_for_user is a pass-through.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "application" / "single_app"))

import functions_color_schemes as color_module  # noqa: E402
import functions_settings as settings_module  # noqa: E402
from test_support.versioning import assert_app_version_at_least  # noqa: E402

LIGHT = {
    "accent": "#BF0005",
    "onAccent": "#FFFFFF",
    "backdrop": "#EEF2FB",
    "panel": "#FFFFFF",
    "border": "#DCE3EE",
    "text1": "#0F172A",
    "text2": "#475569",
    "ok": "#059669",
    "warn": "#D97706",
    "danger": "#DC2626",
    "info": "#0E7490",
}
DARK = {
    **LIGHT,
    "accent": "#7EA0FF",
    "onAccent": "#0B1020",
    "backdrop": "#070B18",
    "panel": "#101728",
    "border": "#2B3550",
    "text1": "#F1F5F9",
    "text2": "#B3C0D4",
}


def test_version_is_at_least_implementation_version():
    """The app version includes this fix."""
    assert_app_version_at_least("0.261.542")


def test_color_scheme_is_sent_exactly_as_stored():
    """The scheme a user receives is the stored scheme, palette for palette."""
    scheme = {"light": dict(LIGHT), "dark": dict(DARK)}
    sanitized = settings_module.sanitize_settings_for_user({"v2_color_scheme": scheme})

    assert sanitized["v2_color_scheme"] == scheme
    # The same shape check the V2 client applies: exactly the palette tokens, no extras.
    assert color_module.normalize_color_scheme(sanitized["v2_color_scheme"]) == scheme


def test_top_level_fields_stay_at_the_top_level():
    """Derived fields describe the whole settings document, not the dicts inside it."""
    sanitized = settings_module.sanitize_settings_for_user(
        {"v2_color_scheme": {"light": dict(LIGHT), "dark": dict(DARK)}, "nested": {"a": 1}}
    )

    assert "public_workspace_labels" in sanitized
    assert sanitized["nested"] == {"a": 1}
    assert "public_workspace_labels" not in sanitized["v2_color_scheme"]


def test_nested_secrets_are_still_stripped():
    """Splitting the recursion keeps the secret filtering at every level."""
    sanitized = settings_module.sanitize_settings_for_user(
        {"outer": {"api_key": "x", "inner": {"client_secret": "y", "label": "ok"}}}
    )

    assert sanitized["outer"] == {"inner": {"label": "ok"}}


if __name__ == "__main__":
    tests = [
        test_version_is_at_least_implementation_version,
        test_color_scheme_is_sent_exactly_as_stored,
        test_top_level_fields_stay_at_the_top_level,
        test_nested_secrets_are_still_stripped,
    ]
    failed = 0
    for test in tests:
        try:
            test()
            print(f"PASS {test.__name__}")
        except Exception as error:  # noqa: BLE001 - report every failure, then exit non-zero
            failed += 1
            print(f"FAIL {test.__name__}: {error}")
    sys.exit(1 if failed else 0)
