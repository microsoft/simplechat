# staging_auth.py
"""Pinned, CI-identity-only onboarding for staging browser tests.

Version: 1.0.126
Implemented in: 0.261.401
Modern interface terms pages added in: 1.0.126
"""

import hashlib
import json
import re
from urllib.parse import urlsplit


# The terms pages a signed-in browser can be sent to. The server renders /terms-of-use with the
# classic or the Modern template, depending on the interface the user is on; the Modern
# interface's own app shows it at /v2/terms-of-use. The accept button's text is an admin
# setting, so the Modern app's button is found by its test id rather than by its words.
# Kept identical to the Node helper, ui_tests/playwright-workspaces/staging-auth.js.
TERMS_PAGES = {
    "/terms-of-use": {
        "message": lambda page: page.locator(".terms-message, .ms-terms-message"),
        "accept": lambda page: page.get_by_role("button", name="Accept and continue", exact=True),
    },
    "/v2/terms-of-use": {
        "message": lambda page: page.get_by_test_id("v2-terms-of-use-message"),
        "accept": lambda page: page.get_by_test_id("v2-terms-accept"),
    },
}


def is_staging_terms_path(path):
    """Whether a page path is one of the terms pages above."""
    return path in TERMS_PAGES


def _origin(value):
    parsed = urlsplit(value)
    if parsed.scheme not in {"https", "http"} or not parsed.hostname or parsed.username or parsed.password:
        raise AssertionError("Terms onboarding requires a valid HTTP(S) origin without credentials.")
    port = parsed.port if parsed.port is not None else (443 if parsed.scheme == "https" else 80)
    return parsed.scheme, parsed.hostname.lower(), port


def prepare_staging_browser(context, base_url):
    """Keep the ordinary tutorial preference scoped to this test browser/origin."""
    _origin(base_url)
    encoded_url = json.dumps(base_url)
    context.add_init_script(
        "(() => {"
        f"const origin = new URL({encoded_url}).origin;"
        "if (window.location.origin === origin) {"
        "window.localStorage.setItem('chatTutorialDismissed', 'dismissed');"
        "}"
        "})();"
    )


def complete_staging_terms_onboarding(page, base_url, *, access_token="", terms_sha256=""):
    """Accept only explicitly pinned content in an authenticated CI session."""
    current = urlsplit(page.url)
    if not is_staging_terms_path(current.path):
        return False
    terms_page = TERMS_PAGES[current.path]

    target_origin = _origin(base_url)
    if _origin(page.url) != target_origin:
        raise AssertionError("Terms onboarding must remain on the configured staging origin.")
    if not access_token:
        raise AssertionError("Automatic terms onboarding is limited to the dedicated CI bearer identity.")

    expected_hash = terms_sha256.strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", expected_hash):
        raise AssertionError("The CI identity needs a reviewed SIMPLECHAT_UI_TERMS_SHA256 before onboarding.")

    message = terms_page["message"](page)
    message.wait_for(state="visible", timeout=30000)
    # Keep the canonicalization identical to the Node smoke helper.
    text = re.sub(r"[ \t\r\n\f\v]+", " ", message.inner_text()).strip(" ")
    actual_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()
    if actual_hash != expected_hash:
        raise AssertionError("Staging terms changed; review and pin their content before CI accepts them.")
    active_content_count = message.locator("a,script,iframe,form").count()
    if active_content_count:
        raise AssertionError("Terms with links or active content require manual review.")

    terms_page["accept"](page).click()
    page.wait_for_url(lambda value: not is_staging_terms_path(urlsplit(value).path), timeout=30000)
    if _origin(page.url) != target_origin:
        raise AssertionError("Terms onboarding returned outside the configured staging origin.")
    return True
