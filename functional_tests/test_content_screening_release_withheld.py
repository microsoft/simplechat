#!/usr/bin/env python3
# test_content_screening_release_withheld.py
"""
Functional test for withholding Content Screening from the 1.0 release.
Version: 0.261.513
Implemented in: 0.261.513

This test ensures that Content Screening cannot be turned on while the release
withholds it: stored settings load with it off, a save that turns it on is
refused with a typed error, the admin navigation and panes leave it out, and
the chat check behavior settings it shared with Content Safety stay editable
under Content Safety.
"""

import ast
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(APP))

from content_screening import contracts
from content_screening.contracts import (
    CONTENT_SCREENING_AVAILABLE,
    ScreeningError,
    ScreeningUnavailableError,
    ScreeningValidationError,
)
from functional_tests.test_support.app_stubs import import_app_module


def _settings_functions(available=CONTENT_SCREENING_AVAILABLE):
    """Load the two settings functions under test without config.py's Azure clients."""
    tree = ast.parse((APP / "functions_settings.py").read_text(encoding="utf-8-sig"))
    names = {"normalize_content_screening_availability", "validate_content_screening_settings"}
    nodes = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
    assert {node.name for node in nodes} == names
    namespace = {
        "CONTENT_SCREENING_AVAILABLE": available,
        "ScreeningError": ScreeningError,
        "ScreeningUnavailableError": ScreeningUnavailableError,
        "ScreeningValidationError": ScreeningValidationError,
        "ScreeningCitationsRequiredError": contracts.ScreeningCitationsRequiredError,
        "ScreeningConfigurationError": contracts.ScreeningConfigurationError,
    }
    exec(compile(ast.Module(body=nodes, type_ignores=[]), "functions_settings.py", "exec"), namespace)
    return namespace


def _read(relative):
    return (APP / relative).read_text(encoding="utf-8")


def test_release_withholds_content_screening():
    assert CONTENT_SCREENING_AVAILABLE is False


def test_stored_settings_load_with_screening_off():
    normalize = _settings_functions()["normalize_content_screening_availability"]
    stored = {"enable_content_screening": True, "enable_content_screening_chat_input": True}
    assert normalize(stored) is True
    assert stored["enable_content_screening"] is False
    # Sub-switches are kept so the stored choices return with the capability.
    assert stored["enable_content_screening_chat_input"] is True
    assert normalize(stored) is False
    assert normalize({"enable_content_screening": False}) is False
    assert normalize({}) is False


def test_turning_screening_on_is_refused():
    validate = _settings_functions()["validate_content_screening_settings"]
    with pytest.raises(ScreeningUnavailableError) as raised:
        validate({"enable_content_screening": True}, {"enable_content_screening": False})
    assert raised.value.status_code == 400
    assert raised.value.code == "content_screening_unavailable"


def test_other_content_check_saves_still_validate():
    validate = _settings_functions()["validate_content_screening_settings"]
    # Saving screening off, Content Safety switches and the shared behavior settings
    # needs neither a screening policy nor Enhanced Citations.
    validate({"enable_content_screening": False}, {"enable_content_screening": True})
    validate(
        {
            "enable_content_safety_chat_input": True,
            "chat_content_output_mode": "check_before_display",
            "chat_content_scan_failure_action": "block",
        },
        {"enable_enhanced_citations": False},
    )
    with pytest.raises(ScreeningValidationError):
        validate({"chat_content_output_mode": "sometimes"}, {})
    with pytest.raises(ScreeningValidationError):
        validate({"enable_content_screening": "yes"}, {})


def test_available_build_keeps_the_original_activation_checks():
    validate = _settings_functions(available=True)["validate_content_screening_settings"]
    with pytest.raises(contracts.ScreeningCitationsRequiredError):
        validate({"enable_content_screening": True}, {"enable_enhanced_citations": False})


def test_admin_navigation_leaves_screening_out():
    nav = import_app_module("admin_settings_nav")
    assert "content-screening" in nav.WITHHELD_TAB_IDS
    assert "content-screening" not in nav.get_tab_ids()
    assert "content-screening-section" not in nav.get_section_ids()
    assert "content-safety-section" in nav.get_section_ids()


def test_shared_chat_behavior_lives_under_content_safety():
    fields = import_app_module("admin_settings_fields").get_admin_settings_fields()
    safety_keys = [field.get("key") for field in fields["content-safety-section"]]
    screening_keys = [field.get("key") for field in fields["content-screening-section"]]
    for key in ("chat_content_output_mode", "chat_content_scan_failure_action"):
        assert key in safety_keys
        assert key not in screening_keys


def test_classic_admin_page_renders_no_screening_pane():
    page = _read("templates/admin_settings.html")
    assert '{% if content_screening_available %}\n                {% include "admin/_panes/content-screening.html" %}' in page.replace("\r\n", "\n")
    safety = _read("templates/admin/_panes/content-safety.html")
    screening = _read("templates/admin/_panes/content-screening.html")
    # The form marker gates every chat content setting on save, so it must render with Content Safety.
    assert 'name="chat_content_settings_present"' in safety
    assert 'name="chat_content_settings_present"' not in screening
    assert 'id="chat_content_output_mode"' in safety
    assert 'id="chat_content_output_mode"' not in screening
    assert 'href="#content-screening"' not in safety
    extraction = _read("templates/admin/_panes/extraction.html")
    assert "{% if content_screening_available %}" in extraction
    assert "content_screening_available=CONTENT_SCREENING_AVAILABLE" in _read("app.py")


def test_workspace_screening_controls_follow_the_capability():
    toolbar = _read("templates/_content_screening_toolbar.html")
    assert "{% if app_settings and app_settings.enable_content_screening %}" in toolbar
    controls = (ROOT / "application" / "v2_ui" / "src" / "components" / "screening"
                / "ScreeningWorkspaceControls.tsx").read_text(encoding="utf-8")
    assert "features?.enable_content_screening === true" in controls
    assert "if (!screeningEnabled) return null;" in controls


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
