# test_yamcs_parameter_name_refusal.py
#!/usr/bin/env python3
"""
Functional test for the Yamcs refusal of parameter names it cannot address.
Version: 1.0.44
Implemented in: 1.0.44

This test ensures that a Yamcs function given a parameter name that is neither a qualified
name nor a NAMESPACE/NAME alias refuses that argument before anything is read, with a typed
refusal (error_type invalid_argument, code parameter_name_not_qualified, the argument and
the names it refused) that the orchestration ledger records as a call the model may make
again; and that qualified names and aliases are read as before.
"""

import os
import sys

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

# The instance test's fixture builds the plugin over a client that records every read.
from test_yamcs_no_instance_argument import (  # noqa: E402,F401 (fixture)
    CONFIGURED_INSTANCE, RecordingYamcsClient, _kernel, _model_call, plugin,
)


QUALIFIED = "/YSS/SIMULATOR/BatteryVoltage1"
ALIAS = "MDB:OPS Name/SIMULATOR_BatteryVoltage2"
# Run 16 (AGT-02): the agent's first call named the parameter in words.
IN_WORDS = "Orbit-1 battery voltage"


def _assert_refused(result, argument, names):
    assert result["success"] is False
    assert result["error_type"] == "invalid_argument"
    assert result["code"] == "parameter_name_not_qualified"
    assert result["argument"] == argument
    assert result["names"] == names
    assert result["instance"] == CONFIGURED_INSTANCE
    assert "Nothing was read" in result["error"]
    assert RecordingYamcsClient.reads == [], "a refused argument reads nothing"


def test_the_run16_first_call_is_refused_as_its_argument(plugin):
    result = _model_call(_kernel(plugin), "get_parameter_values", {"parameters": IN_WORDS})
    _assert_refused(result, "parameters", [IN_WORDS])


def test_every_function_that_takes_a_parameter_name_refuses_one_it_cannot_address(plugin):
    _assert_refused(plugin.describe_parameter("BatteryVoltage1"), "parameter", ["BatteryVoltage1"])
    _assert_refused(plugin.list_parameter_history("battery voltage"), "parameter", ["battery voltage"])
    # One unaddressable name refuses the whole call and names only that one.
    _assert_refused(
        plugin.get_parameter_values(f"{QUALIFIED}, battery voltage"), "parameters", ["battery voltage"],
    )


def test_qualified_names_and_aliases_are_read(plugin):
    result = plugin.get_parameter_values(f"{QUALIFIED}, {ALIAS}")
    assert result["success"] is True
    assert [row["requested_name"] for row in result["rows"]] == [QUALIFIED, ALIAS]
    assert plugin.describe_parameter(ALIAS)["success"] is True
    assert plugin.list_parameter_history(QUALIFIED)["success"] is True
    assert RecordingYamcsClient.reads == [
        ("processor", CONFIGURED_INSTANCE), ("mdb", CONFIGURED_INSTANCE), ("archive", CONFIGURED_INSTANCE),
    ]


def test_a_missing_name_is_still_reported_as_required(plugin):
    result = plugin.describe_parameter("")
    assert result["success"] is False and result["error_type"] == "validation"
    assert "required" in result["error"]


def test_the_orchestration_ledger_records_the_refusal_as_one_the_model_may_correct(plugin):
    # The action step's ledger asks the model again only for this error type.
    path = os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "..", "application", "single_app",
        "functions_orchestration_actions.py",
    )
    with open(path, encoding="utf-8") as handle:
        source = handle.read()
    assert "FUNCTION_REFUSED_ARGUMENTS = 'invalid_argument'" in source
    assert plugin.get_parameter_values(IN_WORDS)["error_type"] == "invalid_argument"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
