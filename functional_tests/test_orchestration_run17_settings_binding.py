#!/usr/bin/env python3
# test_orchestration_run17_settings_binding.py
"""
Functional test for the run 17 settings binding, next-attempt and SDK logging fixes.
Version: 1.0.423
Implemented in: 1.0.61

This test ensures that:
1. The settings an orchestration run is bound to leave out the Admin Settings that only shape
   what the pages show (the Appearance group), so saving one of them mid-run no longer refuses
   the next attempt of every turn in flight, while a change to policy still does. In run 17 an
   administrator turned off the app title on public pages at 18:53:08 and two turns lost
   their next attempt (TRE-10, FDA-10).
2. The list of those settings is the one the Admin Settings registry declares, and no
   orchestration module reads any of them.
3. An attempt the server prepared, and execution admission refused because its saved context no
   longer matches, ends as a failed attempt instead of waiting for an approval no page asks
   for (TRE-10's page showed it working for 50 minutes). A refusal that can pass later is
   still handed back to the person.
4. The Azure SDK's per-request loggers stay at WARNING once Application Insights is set up:
   in run 17 they wrote 5.3 million records against the application's 26,000.
"""

import ast
import importlib
import importlib.util
import logging
import os
import sys
from pathlib import Path

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_orchestration_dependency_runtime import compose, runtime  # noqa: E402,F401 (fixture)
from test_orchestration_harness_routes import modules, real_http_harness  # noqa: E402,F401 (fixtures)
from test_orchestration_server_continuation_approval import (  # noqa: E402
    CONVERSATION, _attempts, _run, _wait_for,
)
from test_orchestration_server_continuation import _check_unavailable  # noqa: E402
from test_support.orchestration_attempt_modules import attempt_source
from test_support.app_stubs import import_app_module  # noqa: E402
from test_support.orchestration_harness_execution import compose_step, input_binding  # noqa: E402
from test_support.versioning import assert_app_version_at_least  # noqa: E402

APP = Path(__file__).resolve().parents[1] / "application" / "single_app"
# The modules that plan, run, check and answer an orchestration turn.
ORCHESTRATION_MODULES = (
    "functions_orchestration_*.py", "functions_claim_check.py", "functions_task_completeness.py",
    "functions_workflow_runner.py", "route_backend_orchestration.py",
)


def _bindings(runtime, case, settings):
    checkpoints = runtime.checkpoints
    binding = checkpoints.context_binding(case.context, case.plan, settings)
    step = checkpoints.step_input_fingerprint(case.plan["steps"][0], case.context, binding, settings=settings)
    return binding, step


def _nav_sections(node):
    for key in ("tabs", "sections"):
        for child in node.get(key) or []:
            if isinstance(child, dict):
                yield child
                yield from _nav_sections(child)


def test_version_includes_the_run17_settings_binding_fix():
    assert_app_version_at_least("1.0.61")


def test_presentation_settings_are_the_ones_the_appearance_group_declares():
    print("Testing the presentation settings list matches the Admin Settings registry...")
    registry = importlib.import_module("functions_settings_runtime_state")
    nav = import_app_module("admin_settings_nav")
    fields = import_app_module("admin_settings_fields").get_admin_settings_fields()
    group = next(item for item in nav.ADMIN_NAV if item["id"] == registry.PRESENTATION_NAV_GROUP)
    declared = {
        field["key"]
        for section in _nav_sections(group)
        for field in fields.get(section["id"], [])
        if field.get("key")
    }
    assert declared, "The Appearance group declares no settings; update this test."
    assert registry.PRESENTATION_SETTING_KEYS == frozenset(declared)
    # None of them is storage metadata or runtime state, and policy stays configuration.
    assert not any(registry.is_settings_runtime_state_key(key) for key in declared)
    for policy in ("chat_orchestration_max_steps", "enable_user_workspace", "gpt_model"):
        assert policy not in registry.PRESENTATION_SETTING_KEYS
    print("Test passed!")


def test_no_orchestration_module_reads_a_presentation_setting():
    print("Testing no orchestration module names a presentation setting...")
    registry = importlib.import_module("functions_settings_runtime_state")
    found = []
    for pattern in ORCHESTRATION_MODULES:
        for path in sorted(APP.glob(pattern)):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and node.value in registry.PRESENTATION_SETTING_KEYS:
                    found.append((path.name, node.value))
    assert found == []
    print("Test passed!")


@pytest.mark.parametrize("change", [
    {"show_app_title_on_public_pages": False},
    {"app_title": "Exercise Desk", "classification_banner_enabled": True},
    {"v2_color_scheme": {"name": "harbor"}, "external_links": [{"label": "Help", "url": "https://example.test"}]},
])
def test_a_presentation_change_leaves_saved_bindings_unchanged(runtime, change):  # noqa: F811
    print("Testing a presentation setting change keeps a saved binding...")
    case = runtime.make([compose()])
    before = {**case.settings, "show_app_title_on_public_pages": True}
    assert _bindings(runtime, case, {**before, **change}) == _bindings(runtime, case, before)
    print("Test passed!")


@pytest.mark.parametrize("change", [
    {"chat_orchestration_max_steps": 4},
    {"enable_user_workspace": False},
])
def test_a_policy_change_beside_a_presentation_change_still_changes_bindings(runtime, change):  # noqa: F811
    print("Testing a policy change still changes a saved binding...")
    case = runtime.make([compose()])
    before = {**case.settings, "show_app_title_on_public_pages": True}
    after = {**before, "show_app_title_on_public_pages": False, **change}
    original_binding, original_step = _bindings(runtime, case, before)
    changed_binding, changed_step = _bindings(runtime, case, after)
    assert changed_binding != original_binding and changed_step != original_step
    print("Test passed!")


def _failing_turn(harness):
    harness.settings.update({
        "enable_chat_orchestration_completeness_check": True,
        "enable_chat_orchestration_reactive_loop": True,
        "chat_orchestration_max_recovery_rounds": 1,
    })
    return harness.create(
        steps=[compose_step()],
        # The check is unavailable, and again in the one round inside the run; the attempt the
        # server starts by itself checks the retained answer again, and it passes.
        replies=["Evaluation"], claim_replies=_check_unavailable(2),
        final_response=input_binding("prepare"),
    )


def _refuse_admission(modules, monkeypatch, reason):
    """Admission of the server's own attempt is refused with ``reason``; preparing it is not."""
    route = modules.route
    validate = route._validate_retry_context
    refused = []

    def refuse(record, user_id, settings, *, preparing=False):
        if not preparing and record.get("server_continuation") is True:
            refused.append(record["id"])
            raise route.CheckpointError(reason)
        return validate(record, user_id, settings, preparing=preparing)

    monkeypatch.setattr(route, "_validate_retry_context", refuse)
    return refused


@pytest.mark.parametrize("reason", [
    "recovery_changed", "model_changed", "agent_changed", "action_changed", "settings_changed",
])
def test_an_attempt_whose_saved_context_changed_ends_instead_of_waiting(
    real_http_harness, modules, monkeypatch, reason,  # noqa: F811
):
    print("Testing an attempt admission refuses for a changed context ends as a failure...")
    runtime = real_http_harness
    harness = runtime.harness
    record = _failing_turn(harness)
    refused = _refuse_admission(modules, monkeypatch, reason)
    _run(runtime, record["id"])

    def ended():
        attempts = _attempts(harness)
        if len(attempts) == 2 and attempts[1].get("status") == "failed":
            return attempts
        return None

    first, child = _wait_for(ended, what="the end of the attempt it could not start")
    assert refused == [child["id"]]
    assert first["status"] == "failed" and first["latest_attempt_run_id"] == child["id"]
    # Ended, never started, and not the server's to start or anyone's to approve.
    assert child["started_at"] is None and child["completed_at"]
    assert child["server_continuation"] is False and child["outcome"] == "failed"
    assert child["failure"]["code"] == "context_unavailable"
    assert child["status"] != "awaiting_approval"
    # No reader counts the turn as going on through it.
    assert modules.route._server_start_pending(child) is False
    assert modules.route._turn_in_progress(CONVERSATION, "owner", harness.settings, "another-turn") is None
    print("Test passed!")


def test_a_refusal_that_can_pass_later_still_goes_back_to_the_person(real_http_harness, modules, monkeypatch):  # noqa: F811
    print("Testing a refusal that can pass later still hands the attempt back...")
    runtime = real_http_harness
    harness = runtime.harness
    record = _failing_turn(harness)
    refused = _refuse_admission(modules, monkeypatch, "checkpoint_storage_unavailable")
    _run(runtime, record["id"])

    def handed_back():
        attempts = _attempts(harness)
        if len(attempts) == 2 and attempts[1].get("server_continuation") is False:
            return attempts
        return None

    _first, child = _wait_for(handed_back, what="the hand-back of the attempt it could not start")
    assert refused == [child["id"]]
    assert child["status"] == "awaiting_approval" and child["started_at"] is None
    assert not child.get("failure")
    print("Test passed!")


def test_the_admission_refusal_names_its_checkpoint_reason():
    route = attempt_source()
    assert "'reason_code': exc.code," in route
    # And, from 1.0.423, each code for something the run held that changed.
    assert """ADMISSION_REFUSALS_THAT_END_AN_ATTEMPT = frozenset({
    ('recovery_unavailable', 'recovery_changed'),
    *(('recovery_unavailable', code) for code in HOLDING_FAILURE_CODES.values()),
})""" in route
    assert "An attempt the server could not start was ended." in route


def test_azure_sdk_request_loggers_stay_at_warning(monkeypatch):
    print("Testing the Azure SDK request loggers are quieted when Application Insights is set up...")
    # Loaded from its file under its own name: other fixtures of this file stub the module.
    spec = importlib.util.spec_from_file_location("functions_appinsights_run17", APP / "functions_appinsights.py")
    appinsights = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(appinsights)
    for name in appinsights.AZURE_SDK_REQUEST_LOGGERS:
        logging.getLogger(name).setLevel(logging.NOTSET)
    configured = []
    monkeypatch.setattr(appinsights, "configure_azure_monitor", lambda **kwargs: configured.append(kwargs))
    monkeypatch.setenv("APPLICATIONINSIGHTS_CONNECTION_STRING", "InstrumentationKey=test")
    root_level = logging.getLogger().level
    try:
        appinsights.setup_appinsights_logging({"enable_appinsights_global_logging": True})
        assert configured
        for name in appinsights.AZURE_SDK_REQUEST_LOGGERS:
            logger = logging.getLogger(name)
            assert logger.getEffectiveLevel() == logging.WARNING, name
            assert not logger.isEnabledFor(logging.INFO)
        # Their warnings still reach the handlers; the application's own INFO records still flow.
        assert logging.getLogger("azure.core.pipeline.policies.http_logging_policy").isEnabledFor(logging.WARNING)
        assert logging.getLogger("root").isEnabledFor(logging.INFO)
    finally:
        logging.getLogger().setLevel(root_level)
    print("Test passed!")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
