#!/usr/bin/env python3
# test_modern_ui_not_installed.py
"""
Functional test for a deployment that was packaged without the modern UI.
Version: 1.0.424
Implemented in: 1.0.424

This test ensures that a site without the compiled modern UI says so, that the
message links to setup steps which exist in the documentation, and that every
native Python deployment page sends the reader to those steps.
"""

import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
DOCS = ROOT / "docs"
SETUP_PAGE = DOCS / "deploy" / "manual" / "installing-and-deploying-application-code.md"
SITE = "https://microsoft.github.io/simplechat"

for entry in (str(APP), str(Path(__file__).resolve().parent)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from functions_v2_bundle import MODERN_UI_SETUP_URL  # noqa: E402
from test_orchestration_result_imports import run_probe  # noqa: E402


PROBE = r'''
import sys
from unittest.mock import patch
sys.path[:0] = sys.argv[1:3]
from test_support.offline_bootstrap import offline_app_imports

def check(value, message):
    if not value:
        raise AssertionError(message)

with offline_app_imports():
    import app as web
    import functions_appinsights
    import functions_ui_pages as pages
    import functions_v2_bundle as bundle
    import route_frontend_v2 as shell

    with web.app.test_request_context("/chats"):
        for installed in (True, False):
            with patch.object(web, "get_request_settings", return_value={}), \
                    patch.object(bundle, "is_v2_bundle_available", return_value=installed):
                context = web.inject_settings()
            check(context["modern_ui_installed"] is installed, "Templates were told the wrong install state")
            check(context["modern_ui_setup_url"] == bundle.MODERN_UI_SETUP_URL, "Templates lost the setup link")

        with patch.object(shell, "is_v2_bundle_available", return_value=False), patch.object(shell, "log_event"):
            response = shell._serve_v2_shell()
        body = response.get_data(as_text=True)
        check(response.status_code == 503, "A missing modern UI must not look like a working page")
        check("The modern UI isn't installed" in body, "The page does not say what is missing")
        check('href="' + bundle.MODERN_UI_SETUP_URL + '"' in body, "The page does not link to the setup steps")
        check('href="/chats?ui=classic"' in body, "The page has no way back to the classic UI")

    with patch.object(functions_appinsights, "log_event") as logged:
        pages._log_bundle_missing()
    check(bundle.MODERN_UI_SETUP_URL in logged.call_args.args[0], "The warning does not link to the setup steps")
    print("PASS: missing modern UI is explained with a link to the setup steps")
'''


@pytest.mark.parametrize("optimized", [False, True])
def test_the_application_explains_a_missing_modern_ui(optimized):
    run_probe(PROBE, (), optimized, timeout=300)


def test_the_setup_link_opens_a_section_that_exists():
    page = SETUP_PAGE.read_text(encoding="utf-8")
    permalink = re.search(r"^permalink:\s*(\S+)", page, re.MULTILINE).group(1)
    address, _, anchor = MODERN_UI_SETUP_URL.partition("#")
    assert address == SITE + permalink
    headings = {
        re.sub(r"[^a-z0-9 -]", "", title.strip().lower()).replace(" ", "-")
        for title in re.findall(r"^#{2,4} (.+)$", page, re.MULTILINE)
    }
    assert anchor in headings


def test_the_setup_section_gives_the_build_commands_and_the_file_to_check():
    page = SETUP_PAGE.read_text(encoding="utf-8")
    section = page.split("### Build the modern UI", 1)[1].split("\n### ", 1)[0]
    for text in (
        "npm --prefix application/v2_ui ci",
        "npm --prefix application/v2_ui run build",
        "application/single_app/static/v2/index.html",
    ):
        assert text in section, text


@pytest.mark.parametrize("name", [
    "deploy/manual/upgrading-the-application.md",
    "explanation/running_simplechat_azure_production.md",
    "guides/admin-deploy-simplechat.md",
    "guides/admin-update-simplechat.md",
    "guides/upgrade-paths.md",
    "reference/deploy/manual_deploy.md",
])
def test_native_python_pages_send_the_reader_to_the_build_step(name):
    link = MODERN_UI_SETUP_URL.removeprefix(SITE)
    assert "{{ '" + link + "' | relative_url }}" in (DOCS / name).read_text(encoding="utf-8")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
