# test_m365_mail_calendar_user_time_zone.py
#!/usr/bin/env python3
"""
Functional test for Microsoft 365 mail and calendar time ranges read in the user's own time zone.
Version: 0.261.562
Implemented in: 0.261.562

This test ensures that the Graph mail and calendar tools read a date or time given without a
UTC offset in the user's time zone, the one their results show times in, and say which zone
that is. Before, they read it in UTC whatever the user's zone: on Friday 4 December 2026 a
request for "what's on my calendar Monday" from America/Los_Angeles would have been read from
4 PM on Sunday to 4 PM on Monday, leaving out Monday evening, and an email received on Friday
evening would have been outside "this week". With no zone the tools read and show UTC, and say
so.

Covered: a Monday evening event and a Friday evening email west of UTC, both already the next
day in UTC; the same requests without a zone; bounds written with an offset or a Z; a clock
time without an offset; the 23- and 25-hour days of a clock change; a continuation that reads
the same instants back; what the model is told about the parameters; and the real orchestration
action adapter, which gives the tool the run context's zone with no workflow feature involved.
"""

import importlib
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

# The shared Microsoft 365 provider fixtures live in the provider core suite, and the scripted
# Graph plugin in the mail and calendar search suite.
from test_m365_provider_core import execution, graph_plugins  # noqa: E402,F401
from test_m365_mail_calendar_search import event, ids, message, scripted_plugin  # noqa: E402
from test_support.app_stubs import stubbed_config  # noqa: E402
from test_support.versioning import assert_app_version_at_least  # noqa: E402

import functions_m365_citations as citations  # noqa: E402

LOS_ANGELES = "America/Los_Angeles"
NEW_YORK = "America/New_York"
MONDAY = "2026-12-07"
# 7:30 PM on Monday 7 December in Los Angeles, already Tuesday in UTC.
MONDAY_EVENING_EVENT = ("monday-evening", "2026-12-08T03:30:00", "2026-12-08T04:00:00")
MONDAY_EVENING_WHEN = "Mon, Dec 7, 2026, 7:30 PM – 8:00 PM PST"
# 7:00 PM on Friday 4 December in Los Angeles, already Saturday in UTC.
FRIDAY_EVENING_EMAIL = ("friday-evening", "2026-12-05T03:00:00Z")
# 11:30 PM on Sunday 29 November in Los Angeles, already Monday in UTC.
SUNDAY_NIGHT_EMAIL = ("sunday-night", "2026-11-30T07:30:00Z")


def _zone(name):
    """The zone the orchestration adapter gives the tools; None leaves the execution without one."""
    return citations.m365_display_time_zone(name)


def _calendar(modules, events):
    return scripted_plugin(modules, "calendar", [{"value": [event(*item) for item in events]}])


def _mail(modules, *pages):
    return scripted_plugin(modules, "email", [{"value": [message(*item) for item in page]} for page in pages])


def test_version_includes_the_user_time_zone_for_microsoft_365():
    assert_app_version_at_least("0.261.562")


def test_monday_west_of_utc_is_read_whole_and_its_evening_shown_local(graph_plugins):
    modules, _ = graph_plugins
    plugin, calls = _calendar(modules, [MONDAY_EVENING_EVENT])

    with _zone(LOS_ANGELES):
        result = plugin.get_my_events(start_datetime=MONDAY, end_datetime=MONDAY)

    # Graph is asked for the user's Monday, midnight to midnight in Los Angeles, in UTC.
    assert calls[0]["params"]["startDateTime"] == "2026-12-07T08:00:00Z"
    assert calls[0]["params"]["endDateTime"] == "2026-12-08T08:00:00Z"
    # The result states the range it read in the user's zone, with the offset, and names the zone.
    coverage = result["coverage"]
    assert coverage["start_datetime"] == "2026-12-07T00:00:00-08:00"
    assert coverage["end_datetime"] == "2026-12-08T00:00:00-08:00"
    assert coverage["time_zone"] == LOS_ANGELES
    assert coverage["earliest_start"] == coverage["latest_start"] == "2026-12-07T19:30:00-08:00"
    assert coverage["complete"] is True
    # The event is on the user's Monday, though it is already Tuesday in UTC.
    assert ids(result) == ["monday-evening"]
    assert result["value"][0]["when_display"] == MONDAY_EVENING_WHEN
    assert result["display_time_zone"] == LOS_ANGELES


def test_this_weeks_mail_west_of_utc_keeps_friday_evening_and_leaves_out_sunday_night(graph_plugins):
    modules, _ = graph_plugins
    plugin, calls = _mail(modules, [FRIDAY_EVENING_EMAIL, SUNDAY_NIGHT_EMAIL])

    with _zone(LOS_ANGELES):
        result = plugin.get_my_messages(received_from="2026-11-30", received_to="2026-12-04", folder="all")

    # Monday 30 November through Friday 4 December in Los Angeles.
    assert calls[0]["params"]["$filter"] == (
        "receivedDateTime ge 2026-11-30T08:00:00Z and receivedDateTime lt 2026-12-05T08:00:00Z"
    )
    # Friday evening is in the user's week; Sunday night before it is not, though it is Monday in UTC.
    assert ids(result) == ["friday-evening"]
    assert result["value"][0]["received_display"] == "Dec 4, 2026, 7:00 PM PST"
    coverage = result["coverage"]
    assert coverage["received_from"] == "2026-11-30T00:00:00-08:00"
    assert coverage["received_to"] == "2026-12-05T00:00:00-08:00"
    assert coverage["newest_received"] == coverage["oldest_received"] == "2026-12-04T19:00:00-08:00"
    assert coverage["time_zone"] == LOS_ANGELES
    assert result["display_time_zone"] == LOS_ANGELES


def test_without_a_zone_the_same_requests_are_read_and_shown_in_utc_named_as_such(graph_plugins):
    modules, _ = graph_plugins
    calendar, calendar_calls = _calendar(modules, [("monday-utc", "2026-12-07T17:00:00", "2026-12-07T17:30:00")])
    mail, mail_calls = _mail(modules, [FRIDAY_EVENING_EMAIL, SUNDAY_NIGHT_EMAIL])

    with _zone(None):
        events = calendar.get_my_events(start_datetime=MONDAY, end_datetime=MONDAY)
        messages = mail.get_my_messages(received_from="2026-11-30", received_to="2026-12-04", folder="all")

    assert calendar_calls[0]["params"]["startDateTime"] == "2026-12-07T00:00:00Z"
    assert calendar_calls[0]["params"]["endDateTime"] == "2026-12-08T00:00:00Z"
    assert events["coverage"]["start_datetime"] == "2026-12-07T00:00:00Z"
    assert events["coverage"]["time_zone"] == "UTC"
    assert events["value"][0]["when_display"] == "Mon, Dec 7, 2026, 5:00 PM – 5:30 PM UTC"
    assert events["display_time_zone"] == "UTC"

    assert mail_calls[0]["params"]["$filter"] == (
        "receivedDateTime ge 2026-11-30T00:00:00Z and receivedDateTime lt 2026-12-05T00:00:00Z"
    )
    # Read in UTC, the UTC days decide: Sunday night in Los Angeles is Monday here.
    assert ids(messages) == ["sunday-night"]
    assert messages["value"][0]["received_display"] == "Nov 30, 2026, 7:30 AM UTC"
    assert messages["coverage"]["received_to"] == "2026-12-05T00:00:00Z"
    assert messages["coverage"]["time_zone"] == "UTC"
    assert messages["display_time_zone"] == "UTC"


@pytest.mark.parametrize(("start", "end", "expected_start", "expected_end"), [
    ("2026-12-07T00:00:00Z", "2026-12-08T00:00:00Z", "2026-12-07T00:00:00Z", "2026-12-08T00:00:00Z"),
    ("2026-12-07T09:00:00-05:00", "2026-12-07T17:00:00+00:00", "2026-12-07T14:00:00Z", "2026-12-07T17:00:00Z"),
    # A time without an offset is the user's clock time.
    ("2026-12-07T09:00:00", "2026-12-07T17:30:00", "2026-12-07T17:00:00Z", "2026-12-08T01:30:00Z"),
])
def test_a_bound_with_an_offset_is_read_as_written_and_one_without_is_local(
    graph_plugins, start, end, expected_start, expected_end,
):
    modules, _ = graph_plugins
    plugin, calls = _calendar(modules, [])

    with _zone(LOS_ANGELES):
        result = plugin.get_my_events(start_datetime=start, end_datetime=end)

    assert calls[0]["params"]["startDateTime"] == expected_start
    assert calls[0]["params"]["endDateTime"] == expected_end
    assert result["coverage"]["time_zone"] == LOS_ANGELES


@pytest.mark.parametrize(("zone", "day", "start", "hours"), [
    # Clocks go back on Sunday 1 November 2026 and forward on Sunday 8 March 2026.
    (LOS_ANGELES, "2026-11-01", datetime(2026, 11, 1, 7, tzinfo=timezone.utc), 25),
    (LOS_ANGELES, "2026-03-08", datetime(2026, 3, 8, 8, tzinfo=timezone.utc), 23),
    (NEW_YORK, "2026-11-01", datetime(2026, 11, 1, 4, tzinfo=timezone.utc), 25),
    (None, "2026-11-01", datetime(2026, 11, 1, tzinfo=timezone.utc), 24),
])
def test_a_day_a_clock_change_shortens_or_lengthens_is_read_whole(graph_plugins, zone, day, start, hours):
    modules, _ = graph_plugins
    plugin = modules["msgraph_plugin"].MSGraphPlugin({"id": "legacy"})

    with _zone(zone):
        lower, lower_error = plugin._parse_time_bound(day, "start_datetime", "get_my_events")
        upper, upper_error = plugin._parse_time_bound(day, "end_datetime", "get_my_events", end_of_day=True)

    assert lower_error is None and upper_error is None
    assert lower == start
    assert upper - lower == timedelta(hours=hours)
    assert lower.tzinfo == upper.tzinfo == timezone.utc


def test_a_continuation_carries_the_offset_and_reads_the_same_instants(graph_plugins):
    modules, _ = graph_plugins
    plugin, calls = _mail(
        modules,
        [("m1", "2026-12-04T20:00:00Z"), ("m2", "2026-12-02T18:00:00Z")],
        [("m2", "2026-12-02T18:00:00Z")],
    )

    with _zone(LOS_ANGELES):
        first = plugin.get_my_messages(top=1, received_from="2026-12-01", received_to="2026-12-04")
        continue_with = first["coverage"]["continue_with"]
        second = plugin.get_my_messages(**continue_with)

    assert ids(first) == ["m1"] and first["coverage"]["complete"] is False
    assert first["coverage"]["newest_received"] == "2026-12-04T12:00:00-08:00"
    assert continue_with == {
        "folder": "inbox", "top": 1,
        "received_from": "2026-12-01T00:00:00-08:00", "received_to": "2026-12-02T10:00:01-08:00",
    }
    # The continuation's bounds carry their offset, so they are read exactly, not as local times again.
    assert calls[1]["params"]["$filter"] == (
        "receivedDateTime ge 2026-12-01T08:00:00Z and receivedDateTime lt 2026-12-02T18:00:01Z"
    )
    assert ids(second) == ["m2"] and second["coverage"]["complete"] is True


def test_the_model_is_told_a_bound_without_an_offset_is_in_the_users_time_zone(graph_plugins):
    from semantic_kernel.functions.kernel_plugin import KernelPlugin

    modules, _ = graph_plugins
    plugin = modules["msgraph_plugin"].MSGraphPlugin({"id": "legacy"})
    kernel_plugin = KernelPlugin.from_object(
        "msgraph", {"get_my_messages": plugin.get_my_messages, "get_my_events": plugin.get_my_events},
    )
    # The action's own description of its functions says the same as the kernel functions.
    specs = {spec["name"]: spec for spec in plugin.metadata["methods"]}
    for function_name, parameter_names in (
        ("get_my_events", ("start_datetime", "end_datetime")),
        ("get_my_messages", ("received_from", "received_to")),
    ):
        described = {parameter.name: parameter.description for parameter in kernel_plugin[function_name].parameters}
        listed = {parameter["name"]: parameter["description"] for parameter in specs[function_name]["parameters"]}
        for name in parameter_names:
            for text in (described[name], listed[name]):
                assert "Without a UTC offset it is in the user's time zone" in text, (function_name, name)
                assert "UTC day" not in text, (function_name, name)
        end = parameter_names[1]
        for text in (described[end], listed[end]):
            assert "a date alone includes that whole day" in text, (function_name, end)


# ---------------------------------------------------------------------------
# The orchestration action adapter gives the tool the run context's zone
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def orchestration():
    with stubbed_config(cognitive_services_scope="https://cognitiveservices.azure.com/.default"):
        return SimpleNamespace(
            adapters=importlib.import_module("functions_orchestration_adapters"),
            executor=importlib.import_module("functions_orchestration_executor"),
        )


def _fake_module(name, **values):
    module = type(sys)(name)
    module.__dict__.update(values)
    return module


class _Capture:
    def __call__(self, *args, **kwargs):
        return None

    def require_valid(self, *, captured=False):
        return None


def _run_calendar_step(orchestration, plugin, time_zone):
    """Run one "Use an action" step through the real adapter; the action's model asks for Monday."""
    from agent_execution_context import DelegationBudget, ExecutionIdentity

    action = {"action_ref": "personal:user1:calendar", "id": "calendar", "name": "calendar", "display_name": "Calendar"}
    seen = {}

    async def invoke_action(action_ref, task, context, **kwargs):
        # What the action's model would call; the zone in force is the adapter's, from the context.
        seen["zone"] = citations.get_m365_display_time_zone()
        seen["result"] = plugin.get_my_events(start_datetime=MONDAY, end_datetime=MONDAY)
        return {
            "findings": json.dumps(seen["result"]["coverage"]), "artifacts": [], "invocations": [],
            "root_id": "root", "calls": 1, "charts": 0,
        }

    stubs = {
        "functions_orchestration_actions": _fake_module("functions_orchestration_actions", invoke_action=invoke_action),
        "semantic_kernel_plugins.plugin_invocation_logger": _fake_module(
            "semantic_kernel_plugins.plugin_invocation_logger",
            sanitize_plugin_invocation_value=lambda value, max_string_length=20000: value,
        ),
        "functions_message_artifacts": _fake_module(
            "functions_message_artifacts",
            build_agent_citation_tool_label=lambda plugin_name, function, *args: f"{plugin_name}.{function}",
            make_json_serializable=lambda value: value,
        ),
    }
    context = orchestration.executor.RunContext(
        run_id="run-1", attempt_index=1, user_id="user1", conversation_id="conv1",
        user_message="Tell me what's on my calendar Monday.", action_catalog=[action],
        agent_execution_identity=ExecutionIdentity(user_id="user1", conversation_id="conv1"),
        delegation_budget=DelegationBudget(), capture_external_source_configuration=lambda *a, **k: None,
        external_source_preflight=lambda **kwargs: None,
        # No workflow planning: the zone is the turn's own, as execution now always passes it.
        time_zone=time_zone,
    )
    assert context.workflow_planning is None
    step = {
        "step_id": "calendar", "capability_id": "action_invoke",
        "arguments": {"action_ref": action["action_ref"], "task": "Read the calendar for Monday 2026-12-07."},
    }
    with patch.dict(sys.modules, stubs), patch.object(
        orchestration.adapters, "_external_invocation_capture", lambda *args, **kwargs: _Capture(),
    ):
        outcome = orchestration.adapters.run_action_invoke(
            step, context, settings={}, user_id="user1", emit=None, cancel_requested=lambda: False,
        )
    assert outcome["status"] == "completed", outcome
    # The zone applies only inside the step.
    assert citations.get_m365_display_time_zone() is None
    return seen


def test_an_action_step_reads_the_users_monday_in_the_run_contexts_zone(orchestration, graph_plugins):
    modules, _ = graph_plugins
    plugin, calls = _calendar(modules, [MONDAY_EVENING_EVENT])

    seen = _run_calendar_step(orchestration, plugin, LOS_ANGELES)

    assert seen["zone"] == LOS_ANGELES
    assert calls[0]["params"]["startDateTime"] == "2026-12-07T08:00:00Z"
    assert calls[0]["params"]["endDateTime"] == "2026-12-08T08:00:00Z"
    assert seen["result"]["value"][0]["when_display"] == MONDAY_EVENING_WHEN
    assert seen["result"]["coverage"]["time_zone"] == LOS_ANGELES


def test_an_action_step_without_a_zone_reads_utc_and_names_it(orchestration, graph_plugins):
    modules, _ = graph_plugins
    plugin, calls = _calendar(modules, [("monday-utc", "2026-12-07T17:00:00", "2026-12-07T17:30:00")])

    seen = _run_calendar_step(orchestration, plugin, None)

    assert seen["zone"] is None
    assert calls[0]["params"]["startDateTime"] == "2026-12-07T00:00:00Z"
    assert calls[0]["params"]["endDateTime"] == "2026-12-08T00:00:00Z"
    assert seen["result"]["coverage"]["time_zone"] == "UTC"
    assert seen["result"]["display_time_zone"] == "UTC"
    assert seen["result"]["value"][0]["when_display"].endswith(" UTC")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
