#!/usr/bin/env python3
# test_orchestration_harness_defaults.py
"""
Functional test for the orchestration harness defaults and the 30 November 2026 run findings.
Version: 0.261.506
Implemented in: 0.261.506

This test ensures that the harness behaviors are on by default and are turned on once for a
settings document saved before, that a plan refused for its answer outputs is returned to the
planner, and that the turn ledger records an empty value as no value and keeps its log codes.
"""

import os
import sys

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_orchestration_dependency_planner import planner  # noqa: E402,F401 (fixture)
from test_orchestration_dependency_runtime import compose, runtime  # noqa: E402,F401 (fixture)
from test_support.app_stubs import APP_ROOT  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

from functions_orchestration_turn_ledger import TurnLedger  # noqa: E402

HARNESS_KEYS = (
    "enable_chat_orchestration_reactive_loop", "enable_chat_orchestration_one_turn",
    "enable_chat_orchestration_turn_ledger", "enable_chat_orchestration_sources_by_name",
)


def _source(*parts):
    with open(os.path.join(str(APP_ROOT), *parts), encoding="utf-8") as handle:
        return handle.read()


def _settings_functions():
    """The upgrade and its constants, taken from the settings module's source.

    The module itself needs a database to import, and the upgrade is a pure function.
    """
    source = _source("functions_settings.py")
    start = source.index("ORCHESTRATION_HARNESS_SETTINGS_VERSION_KEY = ")
    constants = source[start:source.index("\n\n", start)]
    begin = source.index("def normalize_orchestration_harness_settings_upgrade(")
    function = source[begin:source.index("\n\n\n", begin)]
    scope = {}
    exec(constants + "\n\n" + function, scope)  # noqa: S102 - this repository's own source
    return scope


def test_the_harness_behaviors_are_on_by_default():
    settings = _source("functions_settings.py")
    fields = _source("admin_settings_fields.py")
    for key in HARNESS_KEYS:
        assert f"'{key}': True," in settings and f"'{key}': False" not in settings, key
        start = fields.index(f'"key": "{key}",')
        entry = fields[start:fields.index("},", start)]
        assert '"default": True,' in entry and '"default": False' not in entry, key
    assert "normalize_orchestration_harness_settings_upgrade(merged)" in settings
    assert tuple(_settings_functions()["ORCHESTRATION_HARNESS_SETTING_KEYS"]) == HARNESS_KEYS


def test_a_saved_off_from_before_is_turned_on_once_and_a_later_choice_is_kept():
    scope = _settings_functions()
    upgrade = scope["normalize_orchestration_harness_settings_upgrade"]
    marker = scope["ORCHESTRATION_HARNESS_SETTINGS_VERSION_KEY"]
    saved = {key: False for key in HARNESS_KEYS}
    saved["enable_chat_orchestration"] = False
    assert upgrade(saved) is True
    assert all(saved[key] is True for key in HARNESS_KEYS)
    assert saved[marker] == scope["ORCHESTRATION_HARNESS_SETTINGS_VERSION"]
    # Orchestration itself is the administrator's switch and is not touched.
    assert saved["enable_chat_orchestration"] is False
    # An administrator turns one off afterwards: it stays off.
    saved["enable_chat_orchestration_one_turn"] = False
    assert upgrade(saved) is False and saved["enable_chat_orchestration_one_turn"] is False
    # A new document, and anything that is not a settings document.
    fresh = {}
    assert upgrade(fresh) is True and all(fresh[key] is True for key in HARNESS_KEYS)
    assert upgrade(None) is False


def test_a_plan_refused_for_its_answer_outputs_is_returned_to_the_planner(planner):  # noqa: F811
    schema = sys.modules["functions_orchestration_schema"]
    registry = next(
        module for name, module in list(sys.modules.items())
        if name.startswith("functions_orchestration") and hasattr(module, "CAPABILITY_REGISTRY")
    )
    capability = next(item for item in registry.CAPABILITY_REGISTRY if item["id"] == "compose")
    step = compose(outputs=[
        {"name": "answer", "kind": "markdown-v1"},
        {"name": "rows", "kind": "records-v1", "columns": [{"name": "item", "value_type": "string", "nullable": False}]},
    ])
    step["arguments"]["response_policy"] = schema.AVAILABLE_INFORMATION_POLICY
    with pytest.raises(schema.PlanValidationError, match="require narrative outputs") as caught:
        schema._dependency_outputs(step, capability, None, step["arguments"])
    error = caught.value
    assert (error.code, error.rule) == ("plan_outputs_invalid", "available_information_outputs_must_be_narrative")
    assert error.feedback["outputs_that_are_not_narrative"] == [{"name": "rows", "kind": "records-v1"}]
    assert error.diagnostics["capability_id"] == "compose"
    # The planner is asked to correct every refusal but the closed list (from 1.0.148).
    assert planner.plan_refusal_correctable(error.code, error.rule)
    message = planner.plan_repair_message(error)
    assert "available_information_outputs_must_be_narrative" in message and '"rows"' in message
    # Narrative outputs alone are accepted as before.
    step["outputs"] = [{"name": "answer", "kind": "markdown-v1"}]
    assert schema._dependency_outputs(step, capability, None, step["arguments"]) == step["outputs"]


def test_an_empty_value_is_no_value_and_raises_no_warning(monkeypatch):
    ledger_module = sys.modules[TurnLedger.__module__]
    records = []
    monkeypatch.setattr(
        ledger_module, "log_event", lambda message, **kwargs: records.append((message, kwargs.get("extra") or {})),
    )
    ledger = TurnLedger()
    entry = ledger.append("answer", "checker", "ended", outcome="complete", code="", calls=1, count=0)
    assert entry["outcome"] == "complete" and (entry["calls"], entry["count"]) == (1, 0)
    assert "code" not in entry and "unrecorded" not in entry
    assert records == []
    # A value that does not fit its field is still left out, counted, and logged with where.
    entry = ledger.append("plan", "planner", "finding", code="Not A Code", rule="a_rule")
    assert entry["unrecorded"] == 1 and "code" not in entry and entry["rule"] == "a_rule"
    message, extra = records[0]
    assert "without a fact" in message
    assert (extra["ledger_phase"], extra["ledger_author"], extra["ledger_kind"]) == ("plan", "planner", "finding")


def test_the_logger_keeps_the_ledgers_codes():
    appinsights = sys.modules.get("functions_appinsights") or __import__("functions_appinsights")
    kept = appinsights._build_logger_extra("[ORCHESTRATION_LEDGER] Turn recorded.", {
        "stage": "turn_ledger", "turn_outcome": "failed", "last_attempt_outcome": "failed",
        "last_attempt_code": "result_invalid", "ledger_phase": "plan", "ledger_author": "planner",
        "ledger_kind": "finding", "entry_count": 3,
    })
    for key, value in (
        ("sc_turn_outcome", "failed"), ("sc_last_attempt_outcome", "failed"),
        ("sc_last_attempt_code", "result_invalid"), ("sc_ledger_phase", "plan"),
        ("sc_ledger_author", "planner"), ("sc_ledger_kind", "finding"), ("sc_entry_count", 3),
    ):
        assert kept.get(key) == value, key
    # Only a code is kept under these names: other text stays a length.
    dropped = appinsights._build_logger_extra("x", {"turn_outcome": "Not a code, some text"})
    assert "sc_turn_outcome" not in dropped and dropped["sc_turn_outcome_length"] == 21


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
