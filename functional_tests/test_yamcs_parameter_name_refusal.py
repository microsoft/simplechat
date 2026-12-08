# test_yamcs_parameter_name_refusal.py
#!/usr/bin/env python3
"""
Functional test for the Yamcs refusal of parameter names it cannot address.
Version: 1.0.102
Implemented in: 1.0.48; the page of qualified names in 1.0.90; the shared refusal shape in 1.0.102

This test ensures that a Yamcs function given a parameter name that is neither a qualified
name nor a NAMESPACE/NAME alias refuses that argument before the named parameters are read,
with a typed refusal (error_type invalid_argument, code parameter_name_not_qualified, the
argument and the names it refused) that the orchestration ledger records as a call the
model may make again; that the refusal carries a bounded page of the instance's qualified
names, read as list_parameters reads them, with whether more remain, or says, typed, that
the list could not be read; and that qualified names and aliases are read as before.
"""

import os
import sys

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

# The instance test's fixture builds the plugin over a client that records every read.
from test_yamcs_no_instance_argument import (  # noqa: E402,F401 (fixture)
    CONFIGURED_INSTANCE, RecordingYamcsClient, _kernel, _model_call, plugin,
)
from test_yamcs_action_plugin import FakeMdbClient, FakeYamcsObject  # noqa: E402


QUALIFIED = "/YSS/SIMULATOR/BatteryVoltage1"
ALIAS = "MDB:OPS Name/SIMULATOR_BatteryVoltage2"
# Run 16 (AGT-02): the agent's first call named the parameter in words.
IN_WORDS = "Orbit-1 battery voltage"
# The offline mission database's parameters, as list_parameters reads them.
LISTED_NAMES = ["/YSS/SIMULATOR/BatteryVoltage1", "/YSS/SIMULATOR/PrimaryBusCurrent"]


def _assert_refused(result, argument, names):
    assert result["success"] is False
    assert result["error_type"] == "invalid_argument"
    assert result["code"] == "parameter_name_not_qualified"
    assert result["argument"] == argument
    assert result["names"] == names
    assert result["instance"] == CONFIGURED_INSTANCE
    assert "The named parameters were not read" in result["error"]
    # Run 18 (AGT-02): the refusal carries the names the call can use.
    assert result["qualified_names_listed"] is True
    assert result["qualified_names"] == LISTED_NAMES
    assert result["qualified_names_has_more"] is False
    assert result["qualified_names_page_size"] == 50
    # Only the instance's parameter list is read; no named parameter is.
    assert RecordingYamcsClient.reads == [("mdb", CONFIGURED_INSTANCE)], "a refusal reads only the list"
    RecordingYamcsClient.reads = []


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


class _ManyParameterMdb(FakeMdbClient):
    """A mission database with more parameters than one page, counting each one read."""

    pulled = 0

    def list_parameters(self, parameter_type=None, page_size=None):
        def parameters():
            for index in range(500):
                _ManyParameterMdb.pulled += 1
                yield FakeYamcsObject(
                    name=f"Sensor{index}", qualified_name=f"/YSS/SIMULATOR/Sensor{index}", type="float",
                    units=[], data_source="TELEMETERED", description="",
                )
        return parameters()


class _ManyParameterClient(RecordingYamcsClient):
    def get_mdb(self, instance):
        RecordingYamcsClient.reads.append(("mdb", instance))
        return _ManyParameterMdb(instance)


class _UnlistableClient(RecordingYamcsClient):
    def get_mdb(self, instance):
        RecordingYamcsClient.reads.append(("mdb", instance))
        raise RuntimeError("mission database unavailable")


def test_the_page_is_bounded_and_says_more_names_remain(plugin):
    sys.modules["yamcs.client"].YamcsClient = _ManyParameterClient
    _ManyParameterMdb.pulled = 0
    result = plugin.describe_parameter("battery voltage")
    assert result["code"] == "parameter_name_not_qualified"
    assert result["qualified_names_listed"] is True
    assert result["qualified_names"] == [f"/YSS/SIMULATOR/Sensor{index}" for index in range(50)]
    assert result["qualified_names_has_more"] is True
    assert result["qualified_names_page_size"] == 50
    assert "list_parameters searches all of them" in result["error"]
    # One name past the page is read, to know more remain; the rest of the list is not walked.
    assert _ManyParameterMdb.pulled == 51


def test_the_page_comes_from_the_read_list_parameters_makes(plugin):
    listed = plugin.list_parameters()
    assert listed["success"] is True
    RecordingYamcsClient.reads = []
    refused = plugin.describe_parameter("battery voltage")
    assert refused["qualified_names"] == [row["qualified_name"] for row in listed["rows"]]


def test_a_list_that_cannot_be_read_is_reported_typed(plugin):
    sys.modules["yamcs.client"].YamcsClient = _UnlistableClient
    result = plugin.get_parameter_values(IN_WORDS)
    # The refusal of the argument stands; the listing's failure is reported beside it, typed.
    assert result["success"] is False
    assert result["error_type"] == "invalid_argument"
    assert result["code"] == "parameter_name_not_qualified"
    assert result["names"] == [IN_WORDS]
    assert result["qualified_names_listed"] is False
    assert result["qualified_names_listing_error_type"] == "yamcs"
    assert "qualified_names" not in result and "qualified_names_has_more" not in result
    assert "could not be listed" in result["error"]
    # The named parameters are still never read.
    assert RecordingYamcsClient.reads == [("mdb", CONFIGURED_INSTANCE)]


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
    # The shared refusal shape's type (functions_argument_refusal, from 1.0.102).
    assert "FUNCTION_REFUSED_ARGUMENTS = ARGUMENT_REFUSED" in source
    from functions_argument_refusal import ARGUMENT_REFUSED, read_argument_refusal

    result = plugin.get_parameter_values(IN_WORDS)
    assert ARGUMENT_REFUSED == "invalid_argument" == result["error_type"]
    assert read_argument_refusal(result) is result


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
