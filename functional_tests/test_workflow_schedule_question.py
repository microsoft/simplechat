#!/usr/bin/env python3
# test_workflow_schedule_question.py
"""
Functional test for the typed workflow schedule question.
Version: 1.0.173
Implemented in: 1.0.173

This test ensures that a workflow proposal's schedule is asked with fields the server writes from
the trigger schema, so every answer maps to a real trigger:

- the planner states only the reason ``workflow_schedule`` and what the user already gave; the
  server writes the missing fields, with only values the schema accepts, and fields that apply to
  one frequency carry ``applies_when`` (run 22, TRIB-10 and OIG-10 asked "first business day");
- the answer is validated (time format, bounds, conditional fields) and turned into a trigger that
  ``check_workflow_blueprint`` accepts, including the administrator's minimum interval; a refused
  answer names the field at fault;
- the question is asked once a turn, and a plan that proposes a different trigger than the
  answered one is refused with ``schedule_answer_mismatch``.

Real modules are imported offline.
"""

import importlib

import pytest

from test_orchestration_harness_routes import modules  # noqa: F401
from test_support.versioning import assert_app_version_at_least


SETTINGS = {"enable_chat_orchestration": True}
PLANNING = {"time_zone": "America/New_York", "limits": {"min_interval_seconds": 3600}}


def test_version_includes_the_schedule_question():
    assert_app_version_at_least("1.0.173")


@pytest.fixture
def schedule(modules):
    return importlib.import_module("functions_orchestration_workflow_schedule")


@pytest.fixture
def schema(modules):
    return importlib.import_module("functions_orchestration_schema")


def _question(known=None, **extra):
    return {
        "kind": "elicitation", "message": "When should it run?",
        "clarification_context": {"reason": "workflow_schedule", "document_ids": [], "known": known or {}},
        **extra,
    }


def _asked(schedule, schema, known=None, planning=PLANNING, answered=()):
    question, spec = schedule.workflow_schedule_question(
        _question(known), workflow_planning=planning, answered_questions=answered,
    )
    elicitation = schema.normalize_elicitation(question, run_id=None)
    elicitation["workflow_schedule"] = spec
    return elicitation, spec


def _answer(schedule, schema, elicitation, spec, content):
    validated, errors = schema.validate_elicitation_response(elicitation, {"action": "accept", "content": content})
    assert not errors, errors
    return schedule.workflow_schedule_answer(spec, validated["content"], settings=SETTINGS)


# ------------------------------------------------------------------------------------------
# The question
# ------------------------------------------------------------------------------------------

def test_monthly_known_asks_only_day_and_time(schedule, schema):
    """TRIB-10 / OIG-10: the user said monthly; only the day of the month and the time are asked."""
    elicitation, _spec = _asked(schedule, schema, {"type": "calendar", "frequency": "monthly"})
    properties = elicitation["requested_schema"]["properties"]
    assert list(properties) == ["day_of_month", "time_of_day"]
    assert properties["day_of_month"]["type"] == "integer"
    assert (properties["day_of_month"]["minimum"], properties["day_of_month"]["maximum"]) == (1, 31)
    assert properties["time_of_day"] == {"type": "string", "format": "time", "title": "At what time should it run?"}
    assert elicitation["requested_schema"]["required"] == ["day_of_month", "time_of_day"]
    assert elicitation["ui_hints"]["pages"] == [["day_of_month", "time_of_day"]]


def test_planner_written_fields_are_replaced(schedule, schema):
    """A free-text choice no trigger can express never reaches the card."""
    question, _spec = schedule.workflow_schedule_question(
        _question({"frequency": "monthly"}, requested_schema={
            "type": "object", "properties": {"when": {"type": "string", "enum": ["First business day"]}},
            "required": ["when"],
        }),
        workflow_planning=PLANNING,
    )
    assert "when" not in question["requested_schema"]["properties"]


def test_unknown_schedule_offers_every_kind_with_conditional_fields(schedule, schema):
    elicitation, _spec = _asked(schedule, schema, {})
    properties = elicitation["requested_schema"]["properties"]
    assert properties["frequency"]["enum"] == ["daily", "weekdays", "weekly", "monthly", "interval", "manual"]
    assert elicitation["requested_schema"]["required"] == ["frequency"]
    hints = elicitation["ui_hints"]["fields"]
    assert hints["frequency"]["input"] == "choices" and hints["frequency"]["allow_custom"] is False
    assert hints["days_of_week"]["applies_when"] == {"field": "frequency", "in": ["weekly"]}
    assert hints["day_of_month"]["applies_when"] == {"field": "frequency", "in": ["monthly"]}
    assert hints["time_of_day"]["applies_when"] == {
        "field": "frequency", "in": ["daily", "weekdays", "weekly", "monthly"],
    }
    assert hints["unit"]["applies_when"] == {"field": "frequency", "in": ["interval"]}
    # The administrator's one-hour minimum leaves only hours.
    assert properties["unit"]["enum"] == ["hours"]


def test_interval_below_minimum_is_asked_again(schedule, schema):
    elicitation, spec = _asked(schedule, schema, {"type": "interval", "unit": "minutes", "value": 5})
    assert list(elicitation["requested_schema"]["properties"]) == ["unit", "value"]
    assert spec["known"] == {"type": "interval"}


def test_file_sync_schedule_has_no_manual_choice(schedule, schema):
    elicitation, spec = _asked(schedule, schema, {"type": "file_sync"})
    assert "manual" not in elicitation["requested_schema"]["properties"]["frequency"]["enum"]
    assert spec["target"] == "file_sync_schedule"


@pytest.mark.parametrize("known, reason", [
    ({"frequency": "first business day"}, "workflow_schedule_known_invalid"),
    ({"day_of_month": 0}, "workflow_schedule_known_invalid"),
    ({"time_of_day": "9am"}, "workflow_schedule_known_invalid"),
    ({"frequency": "weekly", "unit": "hours"}, "workflow_schedule_known_invalid"),
    ({"type": "manual"}, "workflow_schedule_complete"),
    ({"frequency": "daily", "time_of_day": "09:00"}, "workflow_schedule_complete"),
])
def test_refusals_go_back_to_the_planner(schedule, known, reason):
    with pytest.raises(schedule.WorkflowScheduleQuestionError) as caught:
        schedule.workflow_schedule_question(_question(known), workflow_planning=PLANNING)
    assert caught.value.reason == reason
    assert caught.value.guidance


def test_asked_once_a_turn_and_only_with_proposals(schedule):
    with pytest.raises(schedule.WorkflowScheduleQuestionError) as caught:
        schedule.workflow_schedule_question(
            _question({}), workflow_planning=PLANNING,
            answered_questions=[{"workflow_schedule_question": True, "action": "decline"}],
        )
    assert caught.value.reason == "workflow_schedule_already_asked"
    with pytest.raises(schedule.WorkflowScheduleQuestionError) as caught:
        schedule.workflow_schedule_question(_question({}), workflow_planning=None)
    assert caught.value.reason == "workflow_schedule_unavailable"


def test_applies_when_must_name_a_choice_field(schema):
    with pytest.raises(schema.PlanValidationError) as caught:
        schema.normalize_elicitation({
            "kind": "elicitation", "message": "When?",
            "requested_schema": {"type": "object", "properties": {
                "frequency": {"type": "string"}, "time_of_day": {"type": "string", "format": "time"},
            }, "required": ["frequency"]},
            "ui_hints": {"fields": {"time_of_day": {"applies_when": {"field": "frequency", "in": ["daily"]}}}},
        }, run_id=None)
    assert caught.value.rule == "applies_when_invalid"


# ------------------------------------------------------------------------------------------
# The answer
# ------------------------------------------------------------------------------------------

def test_monthly_answer_makes_a_calendar_trigger(schedule, schema):
    elicitation, spec = _asked(schedule, schema, {"type": "calendar", "frequency": "monthly"})
    trigger = _answer(schedule, schema, elicitation, spec, {"day_of_month": 1, "time_of_day": "09:00"})
    assert trigger == {
        "type": "calendar", "frequency": "monthly", "day_of_month": 1, "time_of_day": "09:00",
        "timezone": "America/New_York",
    }


def test_conditional_fields_apply_only_to_their_choice(schedule, schema):
    elicitation, spec = _asked(schedule, schema, {})
    validated, errors = schema.validate_elicitation_response(elicitation, {"action": "accept", "content": {
        "frequency": "weekly", "days_of_week": ["friday", "monday"], "time_of_day": "08:30", "day_of_month": 4,
    }})
    assert not errors
    assert "day_of_month" not in validated["content"]
    trigger = schedule.workflow_schedule_answer(spec, validated["content"], settings=SETTINGS)
    assert trigger["days_of_week"] == ["monday", "friday"]
    # A field that applies is required.
    _validated, errors = schema.validate_elicitation_response(
        elicitation, {"action": "accept", "content": {"frequency": "weekly", "time_of_day": "08:30"}},
    )
    assert errors == ["'days_of_week' is required."]
    assert _answer(schedule, schema, elicitation, spec, {"frequency": "manual"}) == {"type": "manual"}


@pytest.mark.parametrize("content, error", [
    ({"frequency": "daily", "time_of_day": "9am"}, "'time_of_day' must be a time of day as HH:MM."),
    ({"frequency": "monthly", "day_of_month": 40, "time_of_day": "09:00"}, "'day_of_month' must be between 1 and 31."),
])
def test_bad_answers_are_refused(schedule, schema, content, error):
    elicitation, _spec = _asked(schedule, schema, {})
    _validated, errors = schema.validate_elicitation_response(elicitation, {"action": "accept", "content": content})
    assert errors[0] == error


def test_interval_answer_meets_the_administrator_minimum(schedule, schema):
    elicitation, spec = _asked(schedule, schema, {}, planning={"time_zone": "UTC", "limits": {}})
    assert _answer(schedule, schema, elicitation, spec, {"frequency": "interval", "unit": "minutes", "value": 15}) == {
        "type": "interval", "unit": "minutes", "value": 15,
    }
    with pytest.raises(schedule.WorkflowScheduleAnswerError) as caught:
        _answer(schedule, schema, elicitation, spec, {"frequency": "interval", "unit": "hours", "value": 30})
    assert caught.value.field == "value"


def test_file_sync_answer_is_a_schedule(schedule, schema):
    elicitation, spec = _asked(schedule, schema, {"type": "file_sync"})
    value = _answer(schedule, schema, elicitation, spec, {"frequency": "daily", "time_of_day": "07:00"})
    assert value == {"kind": "calendar", "frequency": "daily", "time_of_day": "07:00", "timezone": "America/New_York"}


# ------------------------------------------------------------------------------------------
# The plan is held to the answer
# ------------------------------------------------------------------------------------------

def test_schedule_answer_mismatch(schedule):
    answer = {"target": "trigger", "value": {
        "type": "calendar", "frequency": "weekly", "days_of_week": ["monday", "friday"],
        "time_of_day": "08:30", "timezone": "UTC",
    }}
    assert schedule.schedule_answer_from([{"action": "accept"}, {"workflow_schedule": answer}]) == answer
    same = {**answer["value"], "days_of_week": ["friday", "monday"]}
    assert schedule.schedule_answer_mismatch(same, answer) is None
    assert schedule.schedule_answer_mismatch({**same, "time_of_day": "09:00"}, answer) == answer["value"]
    file_sync = {"target": "file_sync_schedule", "value": {"kind": "interval", "unit": "hours", "value": 2}}
    trigger = {"type": "file_sync", "source_ids": ["source-a"], "schedule": {"kind": "interval", "unit": "hours", "value": 2}}
    assert schedule.schedule_answer_mismatch(trigger, file_sync) is None
    assert schedule.schedule_answer_mismatch({**trigger, "schedule": {"kind": "interval", "unit": "hours", "value": 3}},
                                             file_sync)["schedule"] == file_sync["value"]


def test_prepared_proposal_refuses_another_trigger(modules):
    workflows = importlib.import_module("functions_orchestration_workflows")
    schema = importlib.import_module("functions_orchestration_schema")
    expected = {"type": "calendar", "frequency": "daily", "time_of_day": "09:00", "timezone": "UTC"}
    with pytest.raises(schema.PlanValidationError) as caught:
        workflows._check_schedule_answer(
            {"trigger": {**expected, "time_of_day": "10:00"}},
            {"schedule_answer": {"target": "trigger", "value": expected}},
        )
    assert caught.value.rule == "schedule_answer_mismatch"
    assert caught.value.code == schema.WORKFLOW_BLUEPRINT_INVALID_CODE
    workflows._check_schedule_answer({"trigger": dict(expected)}, {"schedule_answer": {"target": "trigger", "value": expected}})


def test_answer_route_records_the_trigger_or_a_field_error(modules, schedule, schema):
    context = importlib.import_module("functions_orchestration_context")
    elicitation, spec = _asked(schedule, schema, {}, planning={"time_zone": "UTC", "limits": {}})
    accepted = {"action": "accept", "content": {"frequency": "daily", "time_of_day": "07:30"}}
    fields = modules.route._workflow_schedule_answer_fields(spec, accepted, SETTINGS)
    assert fields == {
        "workflow_schedule_question": True,
        "workflow_schedule": {"target": "trigger", "value": {
            "type": "calendar", "frequency": "daily", "time_of_day": "07:30", "timezone": "UTC",
        }},
    }
    declined = modules.route._workflow_schedule_answer_fields(spec, {"action": "decline", "content": {}}, SETTINGS)
    assert declined == {"workflow_schedule_question": True}
    with pytest.raises(context.ElicitationContextError) as caught:
        modules.route._workflow_schedule_answer_fields(
            spec, {"action": "accept", "content": {"frequency": "interval", "unit": "hours", "value": 30}}, SETTINGS,
        )
    assert caught.value.field == "value"
    assert caught.value.reason == "workflow_schedule_invalid"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
