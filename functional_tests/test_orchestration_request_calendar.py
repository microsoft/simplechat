# test_orchestration_request_calendar.py
"""
Functional test for the calendar facts the orchestration planner is given.
Version: 0.261.560
Implemented in: 0.261.560

This test ensures that the planner reads "this week", "Monday" or "yesterday" from data:
today's date and weekday and the dates of the previous, current and next week, computed in
the user's own time zone. Before, it was given only the UTC time and counted the week out
itself. A real Orchestrate run on Friday 4 December 2026 ("Catch me up on this week's email
and tell me what's on my calendar Monday.") then planned "this week" from "Monday, December 1,
2026", which was a Tuesday, and searched the mail from there. That week's Monday was
30 November, in the previous month.

Covered: the run's own moment, a week whose Monday is in the previous month and one whose
Monday is in the previous year, the user's zone against UTC, an unknown or missing zone,
every day of two years in four zones, the planner's context and prompt, and the real
planning route with every workflow feature off (the time zone used to be kept only while a
workflow feature was on).
"""

import importlib
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from test_orchestration_harness_routes import login, modules, real_http_harness  # noqa: F401
from test_support.orchestration_harness_execution import compose_step, input_binding
from test_support.versioning import assert_app_version_at_least

APP = Path(__file__).resolve().parents[1] / "application" / "single_app"
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))

from functions_request_calendar import WEEKDAY_NAMES, request_calendar  # noqa: E402

# When the run in the report was made: 10:45 on Friday 4 December 2026 in New York.
RUN_MOMENT = datetime(2026, 12, 4, 15, 45, 52, tzinfo=timezone.utc)
RUN_REQUEST = "Catch me up on this week's email and tell me what's on my calendar Monday."


def _frozen(moment):
    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return moment if tz is not None else moment.replace(tzinfo=None)

    return Frozen


def _week(monday):
    first = date.fromisoformat(monday)
    return {name: (first + timedelta(days=index)).isoformat() for index, name in enumerate(WEEKDAY_NAMES)}


def test_version_includes_the_request_calendar():
    assert_app_version_at_least("0.261.560")


def test_friday_4_december_2026_is_in_the_week_of_monday_30_november():
    calendar = request_calendar("America/New_York", RUN_MOMENT)
    assert calendar == {
        "time_zone": "America/New_York",
        "now": "2026-12-04T10:45-05:00",
        "today": {"date": "2026-12-04", "weekday": "Friday"},
        "weeks": {
            "previous": _week("2026-11-23"),
            "current": _week("2026-11-30"),
            "next": _week("2026-12-07"),
        },
    }
    current = calendar["weeks"]["current"]
    # This week's Monday is in the previous month, and 1 December is the Tuesday.
    assert (current["Monday"], current["Tuesday"], current["Sunday"]) == ("2026-11-30", "2026-12-01", "2026-12-06")
    # "Monday" in the same request was the next one.
    assert calendar["weeks"]["next"]["Monday"] == "2026-12-07"
    assert list(current) == list(WEEKDAY_NAMES)


def test_a_week_whose_monday_is_in_the_previous_year():
    calendar = request_calendar("UTC", datetime(2027, 1, 1, 12, tzinfo=timezone.utc))
    assert calendar["today"] == {"date": "2027-01-01", "weekday": "Friday"}
    assert calendar["weeks"]["current"] == _week("2026-12-28")
    assert calendar["weeks"]["previous"]["Monday"] == "2026-12-21"
    assert calendar["weeks"]["next"]["Sunday"] == "2027-01-10"


def test_the_week_is_the_users_own_not_utcs():
    # Sunday evening in Los Angeles is already Monday in UTC.
    moment = datetime(2026, 12, 7, 3, 30, tzinfo=timezone.utc)
    local = request_calendar("America/Los_Angeles", moment)
    assert local["now"] == "2026-12-06T19:30-08:00"
    assert local["today"] == {"date": "2026-12-06", "weekday": "Sunday"}
    assert local["weeks"]["current"] == _week("2026-11-30")
    utc = request_calendar("UTC", moment)
    assert utc["today"] == {"date": "2026-12-07", "weekday": "Monday"}
    assert utc["weeks"]["current"] == _week("2026-12-07")


@pytest.mark.parametrize("zone", [
    None, "", "Mars/Olympus_Mons", "../../etc/passwd", 42,
    # A folder of zones, and a name too long for a file: both raise an OSError on Windows.
    "America", "Etc/" + "A" * 300,
])
def test_a_missing_or_unknown_zone_is_stated_as_the_utc_it_was_computed_in(zone):
    calendar = request_calendar(zone, RUN_MOMENT)
    assert calendar["time_zone"] == "UTC"
    assert calendar["now"] == "2026-12-04T15:45+00:00"
    assert calendar["today"] == {"date": "2026-12-04", "weekday": "Friday"}
    assert calendar["weeks"]["current"] == _week("2026-11-30")


@pytest.mark.parametrize("zone", ["UTC", "America/New_York", "Pacific/Kiritimati", "Pacific/Pago_Pago"])
def test_every_day_of_two_years_is_in_its_own_current_week(zone):
    # Month ends, year ends, leap days and clock changes: the weeks always run Monday to
    # Sunday on consecutive dates, and today is the current week's day of today's weekday.
    start = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)
    for offset in range(731):
        calendar = request_calendar(zone, start + timedelta(days=offset))
        today = calendar["today"]
        assert date.fromisoformat(today["date"]).weekday() == WEEKDAY_NAMES.index(today["weekday"])
        assert calendar["weeks"]["current"][today["weekday"]] == today["date"]
        assert [list(week) for week in calendar["weeks"].values()] == [list(WEEKDAY_NAMES)] * 3
        days = [date.fromisoformat(value) for week in calendar["weeks"].values() for value in week.values()]
        assert days[0].weekday() == 0 and len(days) == 21
        assert all(later - earlier == timedelta(days=1) for earlier, later in zip(days, days[1:]))


def test_the_planner_is_given_the_calendar_in_the_turns_zone(modules, monkeypatch):
    context_module = importlib.import_module("functions_orchestration_context")
    planner = importlib.import_module("functions_orchestration_planner")
    monkeypatch.setattr(context_module, "datetime", _frozen(RUN_MOMENT))

    context = context_module.build_planner_context(RUN_REQUEST, time_zone="America/New_York")
    assert context["request_calendar"] == request_calendar("America/New_York", RUN_MOMENT)
    # The calendar replaces the bare UTC time, so there is one statement of when "now" is.
    assert "request_time_utc" not in context
    # A turn without a zone is told the UTC it was computed in.
    assert context_module.build_planner_context(RUN_REQUEST)["request_calendar"]["time_zone"] == "UTC"

    prompt = planner.PLANNER_SYSTEM_PROMPT
    assert 'Use "request_calendar" when interpreting relative dates' in prompt
    assert "request_time_utc" not in prompt


def _frames(response):
    return [
        json.loads(frame.partition("data:")[2].strip())
        for frame in response.get_data(as_text=True).split("\n\n")
        if frame.startswith("data:") and frame.partition("data:")[2].strip() != "[DONE]"
    ]


def _planner_contexts(model_calls):
    """The planner contexts the model was sent: the user messages that carry request_calendar."""
    contexts = []
    for call in model_calls:
        for message in call.get("messages") or ():
            content = message.get("content")
            if message.get("role") == "user" and isinstance(content, str) and '"request_calendar"' in content:
                contexts.append(json.loads(content))
    return contexts


def test_the_planning_route_gives_the_planner_the_users_week_with_workflows_off(real_http_harness, monkeypatch):
    runtime = real_http_harness
    runtime.harness.settings.update(enable_user_workspace=False)
    context_module = importlib.import_module("functions_orchestration_context")
    monkeypatch.setattr(context_module, "datetime", _frozen(RUN_MOMENT))
    runtime.harness.replies = [
        json.dumps({
            "relationship": "new_topic", "resolved_message": RUN_REQUEST,
            "message_ids": [], "requires_retrieval": False, "clarification": "",
        }),
        json.dumps({"kind": "plan", "steps": [compose_step()], "final_response": input_binding("prepare")}),
        "The complete note.",
    ]
    response = runtime.client.post("/api/v2/orchestration/plan", json={
        "conversation_id": "conversation-1", "turn_id": "calendar-turn", "message": RUN_REQUEST,
        "approval_mode": "manual", "planner_contract_version": 1, "time_zone": "America/New_York",
    }, buffered=True)
    frames = _frames(response)
    assert response.status_code == 200 and "plan" in frames[-1], frames

    contexts = _planner_contexts(runtime.harness.model_calls)
    assert len(contexts) == 1
    calendar = contexts[0]["request_calendar"]
    assert calendar == request_calendar("America/New_York", RUN_MOMENT)
    assert calendar["today"]["weekday"] == "Friday" and calendar["weeks"]["current"]["Monday"] == "2026-11-30"

    # Kept with the turn, so a revision or a retry of this turn reads the same week.
    record = runtime.harness.runs.read_item(frames[-1]["plan"]["run_id"], "conversation-1")
    assert record["time_zone"] == "America/New_York"
    assert "workflow_planning" not in record
    # The zone and the calendar are planning data only; the browser never receives them back.
    assert "request_calendar" not in response.get_data(as_text=True)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
